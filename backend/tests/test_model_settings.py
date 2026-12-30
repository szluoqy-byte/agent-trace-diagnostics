import asyncio
import json
import sqlite3
import stat

import httpx
import pytest
from fastapi.testclient import TestClient

from tracelens.config import Settings
from tracelens.log_query import read_events
from tracelens.model_runtime.execution import job_settings, run_settings
from tracelens.main import create_app
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.trajectories.ingest import normalize
from tracelens.workflows.queue import JobQueue
from tracelens.storage.sqlite import Store


PATH = '/api/model-configurations'


def test_model_slots_retries_extended_sqlite_busy_code(tmp_path, monkeypatch):
    slots = ModelSlots(tmp_path, 1)

    def recovering():
        exc = sqlite3.OperationalError('database is locked')
        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY_RECOVERY
        raise exc

    with monkeypatch.context() as patch:
        patch.setattr(slots, 'limit', recovering)
        assert slots.try_acquire() is None
    with slots.request():
        assert slots.try_acquire() is None


def test_default_switch_freezes_each_run_and_keeps_credentials_private(tmp_path):
    settings = Settings(data_dir=tmp_path, base_url='https://environment.example/v1',
                        model='environment-model', api_key='environment-secret')
    app = create_app(settings)
    store = app.state.store
    client = TestClient(app)
    assert client.get(PATH).json()['items'][0]['is_default']

    def create_model(name, *, default):
        response = client.post(PATH, json={'name': name, 'model': name + '-model',
                                           'base_url': f'https://{name}.example/v1/chat/completions',
                                           'api_key': name + '-private-key', 'make_default': default})
        assert response.status_code == 201
        return response.json()['id']

    first = create_model('first', default=True)
    second = create_model('second', default=False)
    assert client.get('/api/config').json()['model'] == 'first-model'
    listed = client.get(PATH)
    assert all(secret not in listed.text for secret in ('first-private-key', 'second-private-key', 'environment-secret'))
    assert next(item for item in listed.json()['items'] if item['id'] == first)['base_url'] == 'https://first.example/v1'
    assert stat.S_IMODE(store.model_connections.path.stat().st_mode) == 0o600

    trace_id = store.add_trace(normalize({'outcome': 'failed', 'messages': [{'role': 'assistant', 'content': 'done'}]}))['id']

    def start(name):
        response = client.post('/api/tasks', json={'name': name, 'trace_ids': [trace_id], 'start': True})
        assert response.status_code == 200, response.text
        task = response.json()
        job_id = store.run_rows(task['run_id'])[0]['job_id']
        return task, job_id

    task, first_job = start('Original analysis')
    assert client.post(PATH + '/unknown/default').status_code == 404
    assert client.get('/api/config').json()['model'] == 'first-model'
    assert client.post(f'{PATH}/{second}/default').status_code == 200
    _, second_job = start('New analysis')
    assert job_settings(store, settings, first_job).api_key == 'first-private-key'
    assert job_settings(store, settings, second_job).base_url == 'https://second.example/v1'
    assert store.job_config(first_job)['model_connection_id'] == first
    assert 'api_key' not in store.job_config(first_job)
    detail_path = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}"
    assert 'first-private-key' not in client.get(detail_path + '/export').text
    store.update(first_job, status='failed')
    retry = client.post(detail_path + '/actions', json={'action': 'retry_failed'})
    assert retry.status_code == 200
    retry_job, = retry.json()['job_ids']
    assert job_settings(store, settings, retry_job).api_key == 'first-private-key'

    restored = TestClient(create_app(settings))
    assert restored.get('/api/config').json()['model'] == 'second-model'
    assert restored.post(PATH + '/environment/default').status_code == 200
    assert restored.get('/api/config').json()['model'] == 'environment-model'


def test_task_can_select_a_diagnosis_model_and_keep_it_in_a_draft(tmp_path):
    settings = Settings(data_dir=tmp_path, base_url='https://environment.example/v1',
                        model='environment-model', api_key='environment-secret')
    app = create_app(settings)
    store = app.state.store
    client = TestClient(app)
    default = store.model_connections.add(name='Default', model='default-model',
                                          base_url='https://default.example/v1', api_key='', make_default=True,
                                          runtime={'concurrency': 3, 'llm_concurrency': 4})
    alternate = store.model_connections.add(name='Alternate', model='alternate-model',
                                            base_url='https://alternate.example/v1', api_key='alternate-secret',
                                            headers={'X-Tenant': 'alternate'}, runtime={'timeout': 42, 'max_tokens': 6000},
                                            request_parameters={'temperature': 0.2}, stream=True)
    playground = store.model_connections.add(name='Playground', model='playground-model',
                                             base_url='https://playground.example/v1', api_key='', purpose='playground')
    trace_id = store.add_trace(normalize({'outcome': 'failed', 'messages': [{'role': 'assistant', 'content': 'done'}]}))['id']
    task_fields = {'name': 'Task with a selected model', 'trace_ids': [trace_id]}
    assert client.post('/api/tasks', json={**task_fields, 'model_connection_id': playground}).status_code == 409

    started = client.post('/api/tasks', json={**task_fields, 'model_connection_id': alternate, 'start': True})
    assert started.status_code == 200, started.text
    draft = client.post('/api/tasks', json={**task_fields, 'model_connection_id': alternate})
    assert draft.status_code == 200, draft.text
    task_path = '/api/tasks/' + draft.json()['task_id']
    assert client.get(task_path).json()['model_connection_id'] == alternate

    launched = client.post(task_path + '/runs', json={})
    assert launched.status_code == 200, launched.text
    for response in (started, launched):
        job_id = store.run_rows(response.json()['run_id'])[0]['job_id']
        actual = job_settings(store, settings, job_id)
        assert actual.model == 'alternate-model' and actual.api_key == 'alternate-secret'
        assert actual.headers == {'X-Tenant': 'alternate'}
        assert actual.timeout == 42 and actual.max_tokens == 6000
        assert actual.request_parameters == {'temperature': 0.2}
        assert actual.stream is True
        assert (actual.concurrency, actual.llm_concurrency) == (3, 4)
        assert store.job_config(job_id)['model_connection_id'] == alternate

    store.model_connections.update(alternate, name='Alternate', model='alternate-model',
                                   base_url='https://alternate.example/v1', request_parameters={'temperature': 0.8}, stream=False)
    assert job_settings(store, settings, job_id).request_parameters == {'temperature': 0.2}
    assert job_settings(store, settings, job_id).stream is True
    store.update(job_id, status='completed')
    rerun = client.post(task_path + '/runs', json={'model_connection_id': 'environment'})
    assert rerun.status_code == 200, rerun.text
    env_job = store.run_rows(rerun.json()['run_id'])[0]['job_id']
    assert job_settings(store, settings, env_job).api_key == 'environment-secret'
    assert client.get(task_path).json()['model_connection_id'] == 'environment'
    assert store.model_connections.default()['id'] == default
    assert client.get('/api/config').json()['model'] == 'default-model'


def test_playground_model_parameters_can_be_cleared_and_reserved_keys_are_rejected(tmp_path):
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    body = {'name': 'Playground model', 'model': 'fixture', 'base_url': 'https://fixture.example/v1'}
    scope = {'purpose': 'playground'}
    for parameters in (['temperature'], {'messages': []}, {'max_tokens': 2}, {'base_url': 'https://other.example'},
                       {'stream': True}, {'stream_options': {'include_usage': True}}):
        assert client.post(PATH, params=scope, json={**body, 'request_parameters': parameters}).status_code == 422
    parameters = {'temperature': 0.7, 'top_p': 0.95}
    saved = client.post(PATH, params=scope, json={**body, 'request_parameters': parameters})
    assert saved.status_code == 201
    item, = client.get(PATH, params=scope).json()['items']
    assert item['request_parameters'] == parameters
    path = f"{PATH}/{saved.json()['id']}"
    assert client.put(path, params=scope, json={**body, 'request_parameters': {}}).status_code == 200
    assert client.get(path, params=scope).json()['request_parameters'] == {}


def test_connection_probe_and_validation_do_not_return_secrets(tmp_path, monkeypatch):
    app = create_app(Settings(data_dir=tmp_path, base_url='', model='', api_key=''))
    client = TestClient(app, base_url='https://traces.example')
    original_client = httpx.AsyncClient
    calls = []

    def provider(request):
        calls.append(request)
        if request.headers['Authorization'] != 'Bearer probe-private-key' or request.headers.get('X-Tenant') != 'tenant-a':
            return httpx.Response(401, json={'error': 'provider returned secret text'})
        return httpx.Response(200, json={'choices': [{'message': {'content': '{"ok": true}'}}]})

    def use_mock_transport(**kwargs):
        return original_client(transport=httpx.MockTransport(provider), **kwargs)

    monkeypatch.setattr('tracelens.api.model_settings.httpx.AsyncClient', use_mock_transport)
    body = {'name': 'Provider', 'model': 'provider-model', 'base_url': 'http://127.0.0.1:9000/v1',
            'api_key': 'probe-private-key', 'request_parameters': {'temperature': 0.3, 'thinking': {'type': 'disabled'}}}
    assert client.post(PATH + '/test', json={**body, 'headers': {'X-Tenant': 'tenant-a'}}).json() == {'ok': True}
    assert str(calls[0].url) == body['base_url'] + '/chat/completions'
    assert json.loads(calls[0].content)['temperature'] == 0.3
    assert json.loads(calls[0].content)['thinking'] == {'type': 'disabled'}
    assert client.post(PATH + '/test', json={**body, 'api_key': 'wrong-secret', 'headers': {
        'X-Tenant': 'tenant-a', 'authorization': 'Bearer probe-private-key',
    }}).json() == {'ok': True}
    assert calls[-1].headers.get_list('authorization') == ['Bearer probe-private-key']
    assert client.get(PATH).json()['items'] == []
    created = client.post(PATH, json={**body, 'headers': {'X-Tenant': 'tenant-a'}, 'make_default': True},
                          headers={'Origin': 'https://traces.example'})
    assert created.status_code == 201
    config_id = created.json()['id']
    assert client.post(f'{PATH}/{config_id}/test').json() == {'ok': True}
    assert len(calls) == 3
    assert all(json.loads(call.content)['stream'] is False for call in calls)
    assert app.state.store.model_connections.get(config_id)['headers'] == {'X-Tenant': 'tenant-a'}
    assert 'tenant-a' not in client.get(PATH).text

    detail = client.get(f'{PATH}/{config_id}')
    assert detail.status_code == 200 and detail.json()['model'] == 'provider-model'
    assert detail.json()['request_parameters'] == body['request_parameters']
    updated = client.put(f'{PATH}/{config_id}', json={
        'name': 'Provider updated', 'model': 'provider-model-v2',
        'base_url': 'http://127.0.0.1:9001/v1', 'headers': {'X-Tenant': 'tenant-b'},
        'make_default': True,
    })
    assert client.get(f'{PATH}/{config_id}').json()['request_parameters'] == body['request_parameters']
    assert updated.status_code == 200
    saved = app.state.store.model_connections.get(config_id)
    assert saved['model'] == 'provider-model-v2' and saved['api_key'] == 'probe-private-key'
    assert saved['headers'] == {'X-Tenant': 'tenant-b'}
    assert client.delete(f'{PATH}/{config_id}').json() == {'ok': True}
    assert client.get(f'{PATH}/{config_id}').status_code == 404

    failed = client.post(PATH + '/test', json={**body, 'api_key': 'wrong-secret'})
    assert failed.status_code == 502
    assert '认证失败' in failed.json()['detail']
    assert 'secret' not in failed.text
    invalid = client.post(PATH, json={**body, 'base_url': 'https://user:password@example.test/v1?key=secret'})
    assert invalid.status_code == 422
    assert 'password' not in invalid.text and 'secret' not in invalid.text
    missing_name = client.post(PATH, json={k: v for k, v in body.items() if k != 'name'})
    assert missing_name.status_code == 422
    assert body['api_key'] not in missing_name.text


@pytest.mark.parametrize("purpose", ["diagnosis", "playground"])
def test_edit_headers_after_restart_keeps_credentials_and_only_changes_selected_fields(tmp_path, purpose):
    params = {"purpose": purpose}
    settings = Settings(data_dir=tmp_path, base_url="", model="")
    body = {"name": "Private gateway", "model": "fixture", "base_url": "https://example.org/v1"}
    headers = {"X-Tenant": "tenant-a", "X-Route": "old", "authorization": "Bearer hidden-value",
               "X-API-KEY": "secret-value", "X-Custom": "private-api-key", "X-Other": "Basic encoded",
               "X-Access-Token": "access-value", "Cookie": "session=value"}
    created = TestClient(create_app(settings)).post(PATH, params=params,
        json={**body, "api_key": "private-api-key", "headers": headers})
    assert created.status_code == 201
    key = created.json()["id"]
    path = f"{PATH}/{key}"
    app = create_app(settings)
    client = TestClient(app)
    listed = client.get(PATH, params=params)
    assert listed.json()["items"][0]["has_headers"] and "tenant-a" not in listed.text
    other = "playground" if purpose == "diagnosis" else "diagnosis"
    assert client.get(path, params={"purpose": other}).status_code == 404
    detail = client.get(path, params=params)
    assert detail.headers["cache-control"] == "no-store"
    fields = detail.json()["headers"]
    assert fields == {name: value if name in {"X-Tenant", "X-Route"} else None for name, value in headers.items()}
    for name, value in headers.items():
        if fields[name] is None:
            assert value not in detail.text + listed.text

    def stored():
        return app.state.store.model_connections.get(key, purpose)["headers"]

    # Unedited and omitted headers preserve the stored values.
    assert client.put(path, params=params, json={**body, "name": "Renamed"}).is_success
    assert stored() == headers
    # Preserved fields refer to the current value, even if another edit rotated it.
    rotated = {**headers, "X-API-KEY": "rotated"}
    assert client.put(path, params=params, json={**body, "headers": rotated}).is_success
    fields.pop("X-Route")
    fields["Authorization"] = fields.pop("authorization")
    fields.update({"X-Tenant": "tenant-b", "X-Access-Token": "new-value"})
    assert client.put(path, params=params, json={**body, "headers": fields}).is_success
    assert stored() == {"X-Tenant": "tenant-b", "Authorization": "Bearer hidden-value",
                        "X-API-KEY": "rotated", "X-Custom": "private-api-key", "X-Other": "Basic encoded",
                        "X-Access-Token": "new-value", "Cookie": "session=value"}
    assert client.put(path, params=params, json={**body, "headers": {}}).is_success
    assert stored() == {}
    assert client.get(path, params=params).json()["has_headers"] is False
    # A stale edit cannot recreate credentials or write the placeholder itself.
    assert client.put(path, params=params, json={**body, "headers": fields}).status_code == 422
    assert stored() == {}


@pytest.mark.parametrize("suffix", ["", "/test"])
def test_new_connections_cannot_refer_to_stored_headers(tmp_path, suffix):
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    body = {"name": "Gateway", "model": "fixture", "base_url": "https://example.org/v1",
            "headers": {"X-Api-Key": None}}
    assert client.post(PATH + suffix, json=body).status_code == 422


def probe_reply(content, finish='stop'):
    return {'object': 'chat.completion', 'choices': [{'finish_reason': finish, 'message': {
        'role': 'assistant', 'content': content, 'reasoning_content': 'null', 'tool_calls': [],
    }}]}


@pytest.mark.parametrize('response,code,hint', [
    (httpx.Response(200, headers={'content-type': 'text/event-stream; charset=utf-8'}, text=': private-ping'),
     'streaming_response', 'stream=false'),
    (httpx.Response(200, text='  data: {"private-token":1}\n\n'), 'streaming_response', '流式响应'),
    (httpx.Response(200, json={'choices': [{'delta': {'content': 'private-text'}}]}), 'streaming_response', '流式响应'),
    (httpx.Response(200, text='  '), 'empty_response', '空响应'),
    (httpx.Response(200, text='<html>private-gateway</html>'), 'invalid_response_json', '接口响应体'),
    (httpx.Response(200, json={'error': {'message': 'private-failure'}}), 'provider_error', '错误信息'),
    (httpx.Response(200, json={'choices': []}), 'invalid_response_shape', 'choices[0]'),
    (httpx.Response(200, json={'choices': [{'message': {}}]}), 'invalid_response_shape', 'message.content'),
    (httpx.Response(200, json=probe_reply(None, 'content_filter')), 'filtered', '内容过滤'),
    (httpx.Response(200, json=probe_reply('{"private-partial":', 'length')), 'length', '长度上限'),
    (httpx.Response(200, json=probe_reply('  ')), 'empty_content', '正文为空'),
    (httpx.Response(200, json=probe_reply({'ok': True})), 'invalid_content_type', '字符串'),
    (httpx.Response(200, json=probe_reply('无法确定')), 'invalid_content_json', '回复正文'),
    (httpx.Response(200, json=probe_reply('[]')), 'content_not_object', 'JSON 对象'),
])
def test_connection_probe_distinguishes_response_errors(tmp_path, monkeypatch, response, code, hint):
    monkeypatch.delenv('TRACELENS_LOG_DIR', raising=False)
    calls = []

    async def send(self, request):
        calls.append(json.loads(request.content))
        return response

    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', send)
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    result = client.post(PATH + '/test', json={
        'name': 'Probe', 'model': 'fixture', 'base_url': 'https://fixture.invalid/v1', 'api_key': 'private-key',
    })
    request, = calls
    assert request['stream'] is False and request['response_format'] == {'type': 'json_object'}
    assert result.status_code == 502 and hint in result.json()['detail']
    events = list(read_events(tmp_path / 'logs'))
    rejected, = [event for event in events if event['event'] == 'model.response_rejected']
    assert rejected['operation'] == 'model_connection_test' and rejected['error_code'] == code
    for secret in ('private-', '无法确定'):
        assert secret not in result.text and secret not in json.dumps(events, ensure_ascii=False)


def test_runtime_settings_are_editable_and_persisted(tmp_path):
    settings = Settings(data_dir=tmp_path, base_url='https://environment.example/v1', model='environment-model')
    client = TestClient(create_app(settings))
    body = {'concurrency': 4, 'max_retries': 1, 'timeout': 30, 'llm_concurrency': 5,
            'max_tokens': 4096, 'cluster_json_mode': True}
    response = client.put('/api/runtime-settings', json=body)
    assert response.status_code == 200 and response.json() == body
    assert {key: client.get('/api/config').json()[key] for key in body} == body

    restored = TestClient(create_app(Settings(data_dir=tmp_path, base_url='https://environment.example/v1', model='environment-model')))
    assert {key: restored.get('/api/config').json()[key] for key in body} == body
    invalid = restored.put('/api/runtime-settings', json={**body, 'timeout': 3})
    assert invalid.status_code == 422


def test_runtime_settings_fill_backend_defaults_when_fields_are_omitted(tmp_path):
    settings = Settings(data_dir=tmp_path)
    client = TestClient(create_app(settings))
    response = client.put('/api/runtime-settings', json={})
    assert response.status_code == 200
    assert response.json() == {key: getattr(settings, key) for key in (
        'concurrency', 'max_retries', 'timeout', 'llm_concurrency', 'max_tokens', 'cluster_json_mode')}


def test_model_purposes_have_independent_defaults_and_diagnosis_runtime(tmp_path):
    settings = Settings(data_dir=tmp_path, base_url='https://environment.example/v1', model='environment',
                        concurrency=2, llm_concurrency=8, timeout=120, max_retries=2)
    app = create_app(settings)
    store = app.state.store
    client = TestClient(app)
    base = {'name': 'Provider', 'base_url': 'https://provider.example/v1', 'model': 'diagnosis-a',
            'api_key': 'diagnosis-key', 'headers': {'X-Tenant': 'diagnosis-tenant'}, 'make_default': True}
    a = client.post(PATH, json={**base, 'runtime': {'timeout': 45, 'concurrency': 3, 'llm_concurrency': 4}}).json()['id']
    b = client.post(PATH, json={**base, 'model': 'diagnosis-b', 'make_default': False,
                               'runtime': {'max_retries': 0, 'timeout': 95, 'llm_concurrency': 2}}).json()['id']
    play = client.post(PATH, params={'purpose': 'playground'},
                       json={**base, 'model': 'replay', 'api_key': 'playground-key'}).json()['id']
    assert client.get('/api/config').json()['model'] == 'diagnosis-a'
    assert client.get('/api/config').json()['concurrency'] == 3
    assert ModelSlots.for_settings(settings).limit() == 4
    assert {item['id'] for item in client.get(PATH).json()['items']} == {'environment', a, b}
    playground = client.get(PATH, params={'purpose': 'playground'}).json()['items']
    assert [item['id'] for item in playground] == [play]
    assert playground[0]['is_default'] is True and 'runtime' not in playground[0]
    assert client.get(f'{PATH}/{play}').status_code == 404
    assert client.delete(f'{PATH}/{a}', params={'purpose': 'playground'}).status_code == 404
    assert client.post(f'{PATH}/{play}/default').status_code == 404
    assert client.put(f'{PATH}/{play}', params={'purpose': 'playground'},
                      json={**base, 'runtime': {'timeout': 25}}).status_code == 422

    trace_id = store.add_trace(normalize({'outcome': 'failed', 'messages': [{'role': 'assistant', 'content': 'done'}]}))['id']
    task = client.post('/api/tasks', json={'name': 'Frozen', 'trace_ids': [trace_id], 'start': True}).json()
    job_id = store.run_rows(task['run_id'])[0]['job_id']
    assert store.job_config(job_id)['timeout'] == 45
    assert client.post(f'{PATH}/{b}/default').status_code == 200
    assert ModelSlots.for_settings(settings).limit() == 2
    assert client.get('/api/config').json()['timeout'] == 95
    assert client.get('/api/config').json()['max_retries'] == 0
    assert job_settings(store, settings, job_id).timeout == 45
    assert job_settings(store, settings, job_id).llm_concurrency == 2
    assert job_settings(store, settings, job_id).api_key == 'diagnosis-key'
    body = {**base, 'model': 'diagnosis-b', 'runtime': {'timeout': None}}
    assert client.put(f'{PATH}/{b}', json=body).status_code == 200
    assert client.get('/api/config').json()['timeout'] == 120
    assert client.get('/api/config').json()['max_retries'] == 0
    assert client.put('/api/runtime-settings?scope=environment', json={'llm_concurrency': 5}).status_code == 200
    assert ModelSlots.for_settings(settings).limit() == 2
    assert client.post(f'{PATH}/environment/default').status_code == 200
    assert ModelSlots.for_settings(settings).limit() == 5
    assert client.delete(f'{PATH}/{play}', params={'purpose': 'playground'}).status_code == 200


def test_legacy_connections_inherit_saved_runtime_on_upgrade(tmp_path):
    store = Store(tmp_path)
    store.save_runtime_settings({'timeout': 75, 'llm_concurrency': 3, 'concurrency': 4})
    with store.model_connections.connect() as db:
        db.execute('DROP TABLE model_connections')
        db.executescript("""
            CREATE TABLE model_connections (
                id TEXT PRIMARY KEY, name TEXT, base_url TEXT, model TEXT, api_key TEXT, is_default INTEGER
            );
            CREATE UNIQUE INDEX one_default_model_connection ON model_connections(is_default) WHERE is_default=1;
            INSERT INTO model_connections VALUES
                ('original', 'Original', 'https://old.example/v1', 'old-model', 'private-key', 1);
        """)
    settings = Settings(data_dir=tmp_path, base_url='', model='')
    assert ModelSlots.for_settings(settings).limit() == 3
    app = create_app(settings)
    client = TestClient(app)
    [saved] = client.get(PATH).json()['items']
    assert saved['id'] == 'original' and saved['is_default'] and saved['has_key']
    assert saved['stream'] is False
    assert saved['runtime']['timeout'] == 75 and saved['runtime']['concurrency'] == 4
    assert ModelSlots.for_settings(settings).limit() == 3
    assert client.get(PATH, params={'purpose': 'playground'}).json() == {'items': []}
    assert client.put('/api/runtime-settings?scope=environment', json={'timeout': 25}).status_code == 200
    restored = TestClient(create_app(Settings(data_dir=tmp_path, base_url='', model='')))
    assert restored.get('/api/config').json()['timeout'] == 75
    assert restored.get('/api/runtime-settings?scope=environment').json()['timeout'] == 25


def test_environment_stream_is_independent_of_saved_connections_and_legacy_runs(tmp_path):
    def app():
        return create_app(Settings(data_dir=tmp_path, base_url='https://environment.example/v1', model='env'))

    client = TestClient(app())
    assert client.get('/api/config').json()['stream'] is False
    assert client.put('/api/runtime-settings?scope=environment', json={'stream': True}).status_code == 200
    restored = app()
    client = TestClient(restored)
    assert client.get('/api/config').json()['stream'] is True
    legacy = {'base_url': 'https://environment.example/v1', 'model': 'env'}
    assert run_settings(restored.state.store, restored.state.settings, legacy).stream is False
    body = {'name': 'New', 'model': 'fixture', 'base_url': 'https://fixture.invalid/v1', 'make_default': True}
    assert client.post(PATH, json={**body, 'stream': 'false'}).status_code == 422
    assert client.post(PATH, json=body).status_code == 201
    environment, saved = client.get(PATH).json()['items']
    assert environment['stream'] is True and saved['stream'] is False
    assert client.get('/api/config').json()['stream'] is False


async def test_lowering_diagnosis_workers_waits_for_running_work(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.model_connections.add(name='Diagnosis', base_url='https://provider.example/v1', model='diagnosis',
                                api_key='', make_default=True, runtime={'concurrency': 3})
    queue = JobQueue(store, Settings(data_dir=tmp_path))
    jobs = {}
    for number in range(1, 5):
        trace = normalize({'outcome': 'failed', 'messages': [{'role': 'assistant', 'content': str(number)}]})
        job = store.enqueue(store.add_trace(trace)['id'], 'live')
        jobs[job['id']] = number
    started = asyncio.Queue()
    release = {job: asyncio.Event() for job in range(1, 5)}

    async def handle(item):
        number = jobs[item['id']]
        started.put_nowait(number)
        await release[number].wait()
        store.update(item['id'], status='completed')

    monkeypatch.setattr(queue, 'diagnose_job', handle)
    await queue.start()
    try:
        assert {await asyncio.wait_for(started.get(), 1) for _ in range(3)} == {1, 2, 3}
        store.model_connections.update_default_runtime({'concurrency': 1})
        await queue.apply_settings()
        release[1].set()
        release[2].set()
        await asyncio.sleep(0.35)
        assert started.empty()
        release[3].set()
        assert await asyncio.wait_for(started.get(), 1) == 4
    finally:
        await queue.stop()
