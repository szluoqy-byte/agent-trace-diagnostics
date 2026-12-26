"""Manage and test OpenAI-compatible model connections."""

import json
import re
from typing import Never
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Response
from tracelens.observability import log_event, log_scope
from pydantic import Field, JsonValue, SecretStr, field_validator

from tracelens.model_runtime.execution import runtime_snapshot
from tracelens.model_runtime.connections import ENVIRONMENT_ID, ModelPurpose
from tracelens.model_runtime.headers import MissingSavedHeader, editable_headers, merge_headers
from tracelens.model_runtime.http import async_model_http_client
from tracelens.model_runtime.request_parameters import chat_parameters, validate_request_parameters
from tracelens.model_runtime.streaming import StreamError, attach_async_streaming
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.contracts import Contract
from tracelens.api.runtime_settings import RuntimeSettingsInput

MODEL_SETTINGS_PATH = '/api/model-configurations'


class ModelConnectionInput(Contract):
    name: str = Field(min_length=1, max_length=100)
    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=200)
    api_key: SecretStr = Field(default=SecretStr(''), max_length=4096)
    headers: dict[str, str] | None = Field(default=None, max_length=40)
    request_parameters: dict[str, JsonValue] | None = None
    stream: bool = Field(default=False, strict=True)

    @field_validator('name', 'model', mode='before')
    @classmethod
    def strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator('base_url')
    @classmethod
    def validate_url(cls, value):
        url = value.strip().rstrip('/')
        try:
            parts = urlsplit(url)
            _ = parts.port
            if (parts.scheme not in {'http', 'https'} or not parts.hostname or
                    parts.username is not None or '?' in url or '#' in url or
                    any(ch.isspace() or ch == '\\' or ord(ch) < 32 for ch in url)):
                raise ValueError
        except ValueError:
            raise HTTPException(422, '请输入有效的 HTTP 或 HTTPS 接口地址，地址中请勿包含凭据、查询参数或片段') from None
        return url.removesuffix('/chat/completions').rstrip('/')

    @field_validator('api_key')
    @classmethod
    def validate_key(cls, value):
        key = value.get_secret_value().strip()
        if any(not 33 <= ord(ch) <= 126 for ch in key):
            raise HTTPException(422, 'API 密钥不能包含空格或控制字符')
        return SecretStr(key)

    @field_validator('headers')
    @classmethod
    def validate_headers(cls, value):
        if value is None:
            return None
        normalized = {}
        names = set()
        name_pattern = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
        for raw_name, raw_value in value.items():
            name = raw_name.strip()
            header_value = raw_value.strip() if raw_value is not None else None
            if not name or not name_pattern.fullmatch(name) or len(name) > 200 or name.lower() in names:
                raise ValueError('自定义 Header 名称无效或重复')
            if header_value is not None and (len(header_value) > 4096 or
                                             any(ord(char) < 32 or ord(char) == 127 for char in header_value)):
                raise ValueError('自定义 Header 值不能包含控制字符或超过 4096 个字符')
            names.add(name.lower())
            normalized[name] = header_value
        return normalized

    @field_validator('request_parameters')
    @classmethod
    def validate_parameters(cls, value):
        try:
            return validate_request_parameters(value)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None


class ModelConnectionWrite(ModelConnectionInput):
    make_default: bool = False
    runtime: RuntimeSettingsInput | None = None


class ModelConnectionUpdate(ModelConnectionWrite):
    # Only an update can refer to the current value of an existing header.
    headers: dict[str, str | None] | None = Field(default=None, max_length=40)


class SavedConnectionProbe(Contract):
    # Test another mode without sending saved credentials to a different endpoint.
    stream: bool | None = Field(default=None, strict=True)


def _reject_probe(code: str, detail: str) -> Never:
    log_event("model.response_rejected", level="WARNING", operation="model_connection_test", error_code=code)
    raise HTTPException(502, detail) from None


def _check_probe_response(response: httpx.Response) -> None:
    """Validate the HTTP envelope and the assistant's JSON separately, without echoing either."""
    media_type = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    body = response.content.removeprefix(b'\xef\xbb\xbf').lstrip()
    stream_hint = '请求已指定 stream=false，接口仍返回流式响应。请选择「流式」或检查网关配置。'
    if media_type == 'text/event-stream' or body.startswith((b'data:', b'event:')):
        _reject_probe('streaming_response', stream_hint)
    if not body:
        _reject_probe('empty_response', '模型服务返回空响应。请检查接口地址和网关转发。')
    try:
        result = response.json()
    except (ValueError, RecursionError):
        _reject_probe('invalid_response_json', '接口响应体无法解析为 JSON。请检查 Chat Completions 地址和网关返回格式。')

    if not isinstance(result, dict):
        _reject_probe('invalid_response_shape', '接口响应缺少 Chat Completions 对象。请检查接口兼容性。')
    if result.get('error'):
        _reject_probe('provider_error', '接口返回了错误信息（error）。请查看模型服务日志。')
    choices = result.get('choices')
    choice = choices[0] if isinstance(choices, list) and choices else None
    if result.get('object') == 'chat.completion.chunk' or (
            isinstance(choice, dict) and 'delta' in choice and 'message' not in choice):
        _reject_probe('streaming_response', stream_hint)
    if not isinstance(choice, dict):
        _reject_probe('invalid_response_shape', '接口响应缺少有效的 choices[0]。请检查 Chat Completions 返回格式。')
    message = choice.get('message')
    if choice.get('finish_reason') == 'content_filter' or (isinstance(message, dict) and message.get('refusal')):
        _reject_probe('filtered', '连接测试被模型拒答或内容过滤。请检查模型服务策略。')
    if choice.get('finish_reason') == 'length':
        _reject_probe('length', '模型回复达到输出长度上限，无法验证完整的 JSON 对象。请检查模型的推理和输出配置。')
    if not isinstance(message, dict) or 'content' not in message:
        _reject_probe('invalid_response_shape', '接口响应缺少 choices[0].message.content。请检查 Chat Completions 返回格式。')
    content = message['content']
    if content is None or (isinstance(content, str) and not content.strip()):
        _reject_probe('empty_content', '模型回复正文为空。请检查模型是否将最终回答写入 message.content。')
    if not isinstance(content, str):
        _reject_probe('invalid_content_type', 'message.content 类型异常。连接测试要求该字段为包含 JSON 对象的字符串。')
    try:
        value = json.loads(content)
    except (ValueError, RecursionError):
        _reject_probe('invalid_content_json',
                      '模型回复正文（message.content）无法解析为 JSON。请确认接口支持 response_format 的 json_object 模式。')
    if not isinstance(value, dict):
        _reject_probe('content_not_object', '模型回复的 JSON 类型不符合要求。请返回 JSON 对象，例如 {"ok":true}。')


async def test_connection(base_url, model, api_key, headers, settings, *, request_parameters=None, stream=False):
    url = base_url.rstrip('/')
    if not url.endswith('/chat/completions'):
        url += '/chat/completions'
    try:
        async with async_model_http_client(timeout=25, trust_env=False, follow_redirects=False) as client:
            if stream:
                attach_async_streaming(client)
            ModelSlots.for_settings(settings).attach_async(client, operation="model_connection_test", model=model,
                                                          wait_on_rate_limit=False)
            request_headers = merge_headers({'Authorization': 'Bearer ' + (api_key or 'EMPTY'),
                                             'Content-Type': 'application/json'}, headers, stream=stream)
            payload = chat_parameters({
                **(request_parameters or {}),
                'model': model,
                'messages': [{'role': 'user', 'content': 'Return only the JSON object {"ok": true}.'}],
                'response_format': {'type': 'json_object'},
                'max_tokens': 1024,
            }, stream=stream)
            response = await client.post(url, headers=request_headers, json=payload)
    except StreamError as exc:
        _reject_probe(exc.code, str(exc))
    except httpx.TimeoutException:
        raise HTTPException(504, '模型服务响应超时，请稍后重试') from None
    except (httpx.RequestError, httpx.InvalidURL, ValueError):
        raise HTTPException(502, '无法连接模型服务，请检查接口地址和网络连接') from None
    if not response.is_success:
        detail = {
            400: '模型服务拒绝了请求，请确认模型支持 Chat Completions 和 JSON 输出',
            401: '模型服务认证失败，请检查 API 密钥',
            403: '模型服务拒绝访问，请检查 API 密钥权限或模型访问权限',
            404: '模型或接口不存在，请核对接口地址与模型标识',
            422: '模型服务无法处理请求，请确认模型支持 Chat Completions 和 JSON 输出',
            429: '模型服务已限流或额度不足，请检查账户状态后重试',
        }.get(response.status_code, f'模型服务返回 HTTP {response.status_code}，请检查服务状态与接口地址')
        raise HTTPException(502, detail)
    _check_probe_response(response)
    return {'ok': True}


def attach_model_settings_routes(app, connections, settings, queue):
    router = APIRouter(prefix=MODEL_SETTINGS_PATH)

    def runtime_patch(body, purpose):
        if body.runtime is None:
            return None
        if purpose != 'diagnosis':
            raise HTTPException(422, '运行参数适用于诊断分析模型')
        defaults = runtime_snapshot(settings)
        return {key: defaults[key] if value is None else value
                for key, value in body.runtime.model_dump(exclude_unset=True).items()}

    def with_runtime(item, purpose):
        runtime = item.pop('runtime', {})
        if purpose == 'diagnosis':
            item['runtime'] = {**runtime_snapshot(settings), **runtime}
        return item

    @router.get('')
    def list_configurations(purpose: ModelPurpose = 'diagnosis'):
        items = connections.list(purpose)
        default_id = next((item['id'] for item in items if item['is_default']), None)
        items = [with_runtime({**item, 'has_key': bool(item['has_key']), 'has_headers': bool(item['has_headers']),
                               'is_default': bool(item['is_default'])}, purpose) for item in items]
        if purpose == 'diagnosis' and settings.ready:
            items.insert(0, {'id': ENVIRONMENT_ID, 'name': '环境配置', 'base_url': settings.base_url,
                             'model': settings.model, 'has_key': bool(settings.api_key),
                             'has_headers': bool(settings.headers), 'stream': settings.stream,
                             'request_parameters': settings.request_parameters,
                             'is_default': default_id is None, 'runtime': runtime_snapshot(settings)})
        return ({'items': items, 'runtime_defaults': runtime_snapshot(settings)}
                if purpose == 'diagnosis' else {'items': items})

    @router.post('', status_code=201)
    async def add_configuration(body: ModelConnectionWrite, purpose: ModelPurpose = 'diagnosis'):
        patch = runtime_patch(body, purpose)
        runtime = {**runtime_snapshot(settings), **(patch or {})} if purpose == 'diagnosis' else None
        connection_id = connections.add(name=body.name, base_url=body.base_url, model=body.model,
                                        api_key=body.api_key.get_secret_value(), headers=body.headers,
                                        make_default=body.make_default, purpose=purpose, runtime=runtime,
                                        request_parameters=body.request_parameters, stream=body.stream)
        if purpose == 'diagnosis':
            await queue.apply_settings()
        log_event("model.connection_created", connection_id=connection_id, operation=purpose)
        return {'id': connection_id}

    @router.get('/{connection_id}')
    def get_configuration(connection_id: str, response: Response, purpose: ModelPurpose = 'diagnosis'):
        connection = connections.get(connection_id, purpose)
        if connection is None:
            raise HTTPException(404, '模型配置不存在')
        response.headers['Cache-Control'] = 'no-store'
        fields = {key: connection[key] for key in ('id', 'name', 'base_url', 'model', 'runtime', 'request_parameters', 'stream')}
        fields['headers'] = editable_headers(connection['headers'], connection['api_key'])
        return with_runtime({**fields, 'has_key': bool(connection['api_key']), 'has_headers': bool(connection['headers']),
                             'is_default': bool(connection['is_default'])}, purpose)

    @router.put('/{connection_id}')
    async def update_configuration(connection_id: str, body: ModelConnectionUpdate, purpose: ModelPurpose = 'diagnosis'):
        try:
            updated = connections.update(
                connection_id, name=body.name, base_url=body.base_url, model=body.model,
                api_key=body.api_key.get_secret_value(), headers=body.headers,
                make_default=body.make_default, purpose=purpose, runtime=runtime_patch(body, purpose),
                request_parameters=body.request_parameters,
                stream=body.stream if 'stream' in body.model_fields_set else None)
        except MissingSavedHeader as exc:
            raise HTTPException(422, str(exc)) from None
        if not updated:
            raise HTTPException(404, '模型配置不存在')
        if purpose == 'diagnosis':
            await queue.apply_settings()
        return {'ok': True}

    @router.delete('/{connection_id}')
    async def delete_configuration(connection_id: str, purpose: ModelPurpose = 'diagnosis'):
        if not connections.delete(connection_id, purpose):
            raise HTTPException(404, '模型配置不存在')
        if purpose == 'diagnosis':
            await queue.apply_settings()
        return {'ok': True}

    @router.post('/test')
    async def test_new_configuration(body: ModelConnectionInput):
        return await test_connection(body.base_url, body.model, body.api_key.get_secret_value(), body.headers, settings,
                                     request_parameters=body.request_parameters, stream=body.stream)

    @router.post('/{connection_id}/test')
    async def test_saved_configuration(connection_id: str, purpose: ModelPurpose = 'diagnosis',
                                       body: SavedConnectionProbe | None = None):
        with log_scope(connection_id=connection_id):
            stream = body.stream if body else None
            if connection_id == ENVIRONMENT_ID and purpose == 'diagnosis' and settings.ready:
                return await test_connection(settings.base_url, settings.model, settings.api_key, settings.headers, settings,
                                             request_parameters=settings.request_parameters,
                                             stream=settings.stream if stream is None else stream)
            connection = connections.get(connection_id, purpose)
            if connection is None:
                raise HTTPException(404, '模型配置不存在')
            return await test_connection(connection['base_url'], connection['model'], connection['api_key'], connection['headers'], settings,
                                         request_parameters=connection['request_parameters'],
                                         stream=connection['stream'] if stream is None else stream)

    @router.post('/{connection_id}/default')
    async def set_default_configuration(connection_id: str, purpose: ModelPurpose = 'diagnosis'):
        if connection_id == ENVIRONMENT_ID and purpose == 'diagnosis':
            if not settings.ready:
                raise HTTPException(404, '环境配置不可用')
            connection_id = None
        if not connections.set_default(connection_id, purpose):
            raise HTTPException(404, '模型配置不存在')
        if purpose == 'diagnosis':
            await queue.apply_settings()
        return {'ok': True}

    app.include_router(router)
