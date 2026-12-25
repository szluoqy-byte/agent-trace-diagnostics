"""Read Chat Completions SSE inside the HTTP attempt and return one complete reply."""

import json

import httpx


class StreamError(httpx.RemoteProtocolError):
    """Only expose fixed diagnostics, never provider data or partial output."""

    def __init__(self, code="invalid_stream"):
        self.code = code
        super().__init__({
            "non_streaming_response": "请求已指定 stream=true，接口未返回流式响应。请选择「非流式」或检查网关配置。",
            "invalid_stream": "模型服务返回的流式分片格式异常，请检查 Chat Completions 接口。",
            "incomplete_stream": "模型服务的流式响应提前中断，未收到结束标记。请重试或检查网关配置。",
            "provider_error": "模型服务在流式响应中返回了错误，请查看模型服务日志。",
        }[code])


def _index(item):
    if not isinstance(item, dict) or type(index := item.get("index", 0)) is not int or index < 0:
        raise StreamError()
    return index


def _append_text(target, delta, fields):
    for field in fields:
        if (value := delta.get(field)) is not None:
            if not isinstance(value, str):
                raise StreamError()
            target.setdefault(field, []).append(value)


def _join_text(fields):
    return {key: "".join(parts) for key, parts in fields.items()}


class _Choice:
    def __init__(self):
        self.text = {}
        self.tools = {}
        self.function = {}
        self.finish = None

    def add(self, choice):
        delta = choice.get("delta")
        if delta is None and choice.get("finish_reason"):
            delta = {}
        if not isinstance(delta, dict):
            raise StreamError()
        _append_text(self.text, delta, ("content", "refusal", "reasoning_content", "reasoning"))
        if (function := delta.get("function_call")) is not None:
            if not isinstance(function, dict):
                raise StreamError()
            _append_text(self.function, function, ("name", "arguments"))
        tools = delta.get("tool_calls")
        if tools is not None:
            if not isinstance(tools, list):
                raise StreamError()
            for part in tools:
                tool = self.tools.setdefault(_index(part), {"type": "function", "function": {}})
                for key in ("id", "type"):
                    if part.get(key):
                        tool[key] = part[key]
                if (function := part.get("function")) is not None:
                    if not isinstance(function, dict):
                        raise StreamError()
                    _append_text(tool["function"], function, ("name", "arguments"))
        if (reason := choice.get("finish_reason")) is not None:
            if not isinstance(reason, str):
                raise StreamError()
            if reason == "error":
                raise StreamError("provider_error")
            self.finish = reason

    def result(self, index):
        message = {"role": "assistant", "content": None, **_join_text(self.text)}
        if self.function:
            message["function_call"] = _join_text(self.function)
        if self.tools:
            message["tool_calls"] = [{**tool, "function": _join_text(tool["function"])}
                                     for _, tool in sorted(self.tools.items())]
        return {"index": index, "message": message, "finish_reason": self.finish}


class ChatStream:
    def __init__(self, *, keep_raw=False):
        self.raw = bytearray() if keep_raw else None
        self.size = 0
        self.pending = bytearray()
        self.after_cr = False
        self.data = []
        self.done = False
        self.choices = {}
        self.body = {"object": "chat.completion"}

    def feed(self, block):
        """An HTTP block may split a UTF-8 character, a CRLF or an SSE event."""
        self.size += len(block)
        if self.raw is not None:
            self.raw.extend(block)
        if self.after_cr:
            block = block.removeprefix(b"\n")
        self.after_cr = block.endswith(b"\r")
        for part in block.splitlines(keepends=True):
            self.pending.extend(part)
            if part.endswith((b"\n", b"\r")):
                self._line()
                if self.done:
                    break
        return self.done

    def _line(self):
        try:
            line = self.pending.decode("utf-8-sig").strip()
        except UnicodeDecodeError:
            raise StreamError() from None
        self.pending.clear()
        if not line:
            self._dispatch()
        elif line.startswith("data:"):
            value = line[5:].lstrip()
            # Some gateways omit the blank line between complete JSON events.
            if self.data and self.data[-1].endswith("}") and value.startswith(("{", "[DONE]")):
                self._dispatch()
            self.data.append(value)
            if value == "[DONE]":
                self._dispatch()
        elif line.startswith("event:"):
            if line[6:].strip() == "error":
                raise StreamError("provider_error")
        elif line.startswith(("{", "[")):
            raise StreamError("non_streaming_response")
        elif not line.startswith((":", "id:", "retry:")):
            raise StreamError()

    def _dispatch(self):
        if not self.data:
            return
        data, self.data = "\n".join(self.data), []
        if not data.strip():
            return
        if data == "[DONE]":
            self.done = True
            return
        try:
            chunk = json.loads(data)
        except (ValueError, RecursionError):
            raise StreamError() from None
        if not isinstance(chunk, dict):
            raise StreamError()
        if chunk.get("error") is not None:
            raise StreamError("provider_error")
        if "choices" not in chunk and "usage" not in chunk:
            raise StreamError()
        for key in ("id", "model", "created", "system_fingerprint", "service_tier", "usage"):
            if chunk.get(key) is not None:
                self.body[key] = chunk[key]
        choices = chunk.get("choices", [])
        if not isinstance(choices, list) or not isinstance(self.body.get("usage", {}), dict):
            raise StreamError()
        for choice in choices:
            index = _index(choice)
            if index not in self.choices:
                self.choices[index] = _Choice()
            self.choices[index].add(choice)

    def response(self, source):
        if self.pending:
            self._line()
        self._dispatch()
        if not self.choices:
            raise StreamError()
        if not self.done and not all(choice.finish for choice in self.choices.values()):
            raise StreamError("incomplete_stream")
        self.body["choices"] = [choice.result(i) for i, choice in sorted(self.choices.items())]
        headers = source.headers.copy()
        for key in ("content-type", "content-length", "content-encoding", "transfer-encoding"):
            headers.pop(key, None)
        extensions = {**source.extensions, "sse_bytes": self.size}
        if self.raw is not None:
            extensions["sse_text"] = self.raw.decode("utf-8", errors="replace")
        return httpx.Response(source.status_code, json=self.body, headers=headers,
                              request=source.request, extensions=extensions)


def attach_streaming(client):
    """Install before ModelSlots so admission, logging and retries span the entire stream."""
    send = client.send

    def receive(request, **kwargs):
        kwargs["stream"] = True
        response = send(request, **kwargs)
        try:
            if not response.is_success:
                response.read()
                return response
            stream = ChatStream()
            for block in response.iter_bytes():
                if stream.feed(block):
                    break
            return stream.response(response)
        finally:
            response.close()

    client.send = receive


def attach_async_streaming(client, *, keep_raw=False):
    send = client.send

    async def receive(request, **kwargs):
        kwargs["stream"] = True
        response = await send(request, **kwargs)
        try:
            if not response.is_success:
                await response.aread()
                return response
            stream = ChatStream(keep_raw=keep_raw)
            async for block in response.aiter_bytes():
                if stream.feed(block):
                    break
            return stream.response(response)
        finally:
            await response.aclose()

    client.send = receive
