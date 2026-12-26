"""Apply user-supplied HTTP headers to the OpenAI-compatible client."""

import json
import re


_CREDENTIAL_NAME = re.compile(
    r"auth|key|token|secret|password|passwd|passphrase|pwd|credential|cookie|session|signature|jwt|csrf|bearer"
    r"|(?:^|[-_])(?:sign|ticket)(?:$|[-_])", re.I
)


def editable_headers(headers: dict[str, str], api_key: str) -> dict[str, str | None]:
    """Expose ordinary overrides only on edit. Null means keep a stored value."""
    result = {}
    for name, value in headers.items():
        masked = (_CREDENTIAL_NAME.search(name) or (api_key and api_key in value)
                  or value.lower().startswith(("bearer ", "basic ", "digest ", "apikey ", "sk-", "eyj")))
        result[name] = None if masked else value
    return result


class MissingSavedHeader(ValueError):
    """An edit references a saved header that is no longer present."""


def updated_headers(stored: dict[str, str], submitted: dict[str, str | None] | None) -> dict[str, str]:
    """Resolve masked entries by name inside the connection's write transaction."""
    if submitted is None:
        return stored
    by_name = {name.lower(): value for name, value in stored.items()}
    try:
        return {name: by_name[name.lower()] if value is None else value for name, value in submitted.items()}
    except KeyError:
        raise MissingSavedHeader("找不到要保留的 Header，请重新打开配置或填写新值。") from None


def parse_headers(value):
    try:
        parsed = json.loads(value or '{}')
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def merge_headers(defaults, overrides, *, stream=False):
    """Apply overrides case-insensitively while preserving default spelling."""
    result = dict(defaults)
    names = {name.lower(): name for name in result}
    if stream:
        result[names.setdefault("accept", "Accept")] = "text/event-stream"
    for name, value in (overrides or {}).items():
        result[names.setdefault(name.lower(), name)] = value
    return result


def apply_headers(model, headers):
    if not headers:
        return
    # The OpenAI SDK merges dictionaries before converting them to HTTP headers.
    names = {name.lower(): name for name in model.client.default_headers}
    names['authorization'] = 'Authorization'  # Injected separately by the SDK's auth handler.
    normalized = {names.get(name.lower(), name): value for name, value in headers.items()}
    model.client._custom_headers = merge_headers(model.client._custom_headers, normalized)
