"""Shared normalization for replaying recorded model requests."""


def system_text(content):
    if isinstance(content, list) and len(content) == 1:
        part = content[0]
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            return part["text"]
    return content


def system_already_recorded(messages, content):
    content = system_text(content)
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {"system", "developer"}:
            break
        if message["role"] == "system" and system_text(message.get("content")) == content:
            return True
    return False
