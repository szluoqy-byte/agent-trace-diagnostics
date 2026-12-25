"""Text projection for captured chat fields. Never mutate the replay packet."""

import json


FAILURE_REASONS = {"content_filter", "error", "failed", "ai_security_guard_input", "ai_security_guard_output"}


def content_text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def decoded(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def obj(value):
    value = decoded(value)
    return value if isinstance(value, dict) else {}


def failed_finish(value):
    return isinstance(value, str) and value.lower().replace("-", "_") in FAILURE_REASONS


def payload(value):
    """Keep captured execution payloads separate from HTTP credentials and headers."""
    if isinstance(value, dict):
        return {key: payload(item) for key, item in value.items()
                if key.lower() not in {"headers", "authorization", "cookie", "api_key", "apikey", "access_token", "password", "secret"}}
    if isinstance(value, list):
        return [payload(item) for item in value]
    return value


def model_choice(output):
    choices = output.get("choices")
    return next((item for item in choices if isinstance(item, dict)), {}) if isinstance(choices, list) else {}


def http_status(attributes):
    status = attributes.get("http.response.status_code", attributes.get("http.status_code"))
    if isinstance(status, float) and status.is_integer():
        status = int(status)
    if str(status).isdecimal() and len(str(status)) == 3:
        return int(status)
    return None


def text(value):
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def chat_body(message, content):
    """Keep evidence outside content, including a tool-only or refused assistant turn."""
    parts = [content] if content else []
    for field in ("tool_calls", "function_call", "refusal", "structured_output"):
        value = message.get(field)
        if value is None or value in ("", [], {}):
            continue
        body = text(value)
        if field == "tool_calls":
            parts.append(body)
        else:
            parts.append(f"[{field}] {body}")
    if message.get("role") == "tool" and isinstance(key := message.get("tool_call_id"), str) and key:
        parts.insert(0, f"tool_call_id: {key}")
    return "\n".join(parts)


def tool_contracts(tools, message):
    """Only surface constraints actually recorded for the functions requested on this turn."""
    if not isinstance(tools, list) or not isinstance(message, dict):
        return []
    calls = message.get("tool_calls")
    functions = [call.get("function") for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []
    functions.append(message.get("function_call"))
    names = {f["name"] for f in functions if isinstance(f, dict) and isinstance(f.get("name"), str)}
    result = []
    for tool in tools:
        fn = tool.get("function", tool) if isinstance(tool, dict) else None
        if not isinstance(fn, dict) or not isinstance(name := fn.get("name"), str) or name not in names:
            continue
        params = fn.get("parameters")
        if not isinstance(params, dict):
            continue
        rules = {k: params[k] for k in ("required", "additionalProperties") if k in params}
        if isinstance(props := params.get("properties"), dict):
            rules["properties"] = {
                k: {field: prop[field] for field in ("type", "enum") if field in prop}
                for k, prop in props.items() if isinstance(prop, dict)
            }
        if len(text(rules)) > 2048:
            rules.pop("properties", None)
            rules["properties_omitted"] = True
        if rules:
            result.append({"name": name, **rules})
    return result
