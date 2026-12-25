"""Read captured event fields and retain their original source addresses."""

import json

from ..diagnostic_content import payload
from ..models import Message
from .performance import without_performance


def object_value(value):
    return value if isinstance(value, dict) else {}


def evidence_content(blocks):
    """Strip recorder metadata only from known GDEClaw envelopes, never from tool arguments."""
    if not isinstance(blocks, list):
        return blocks
    result = []
    for part in blocks:
        kind = object_value(part).get("type")
        if kind in ("text", "output_text", "tool_call"):
            skip = {"created_at", "finished_at"}
            if kind != "tool_call":
                skip.add("id")
            elif part.get("suggested_rules") == []:
                skip.add("suggested_rules")
            part = {k: v for k, v in part.items() if k not in skip}
        result.append(part)
    return result


def tool_evidence_result(value, *, name=None, state=None, execution=None):
    """Keep tool evidence while removing capture metrics and verified repeats."""
    if not isinstance(value, dict):
        return value
    result = without_performance(value) if value.get("type") == "tool_result" else value.copy()
    if value.get("type") == "tool_result" and "output" in value:
        result.pop("created_at", None)
        result.pop("finished_at", None)
        result["output"] = evidence_content(result["output"])
        for key, recorded in (("name", name), ("state", state)):
            if isinstance(recorded, str) and result.get(key) == recorded:
                result.pop(key)
    original_metadata = object_value(value.get("metadata"))
    metadata = original_metadata
    origin = object_value(metadata.get("gdeclaw_skill_invocation_origin"))
    markdown = origin.get("markdown")
    output = value.get("output")
    duplicate = isinstance(markdown, str) and bool(markdown) and (
        output == markdown or isinstance(output, list) and any(
            object_value(part).get("type") == "text" and object_value(part).get("text") == markdown
            for part in output
        )
    )
    if duplicate:
        origin = {key: item for key, item in origin.items() if key != "markdown"}
        metadata = metadata.copy()
        if origin:
            metadata["gdeclaw_skill_invocation_origin"] = origin
        else:
            metadata.pop("gdeclaw_skill_invocation_origin")
    if value.get("type") == "tool_result":
        metadata = without_performance(metadata)
        if "shell_execution" in metadata:
            metadata["shell_execution"] = without_performance(metadata["shell_execution"])
        execution = without_performance(execution)
    if isinstance(execution, dict) and execution and metadata.get("shell_execution") == execution and (
        json.dumps(metadata["shell_execution"], sort_keys=True) == json.dumps(execution, sort_keys=True)
    ):
        metadata = {key: item for key, item in metadata.items() if key != "shell_execution"}
    if metadata != original_metadata:
        if metadata:
            result["metadata"] = metadata
        else:
            result.pop("metadata")
    return result


def ordered_records(records):
    return sorted(enumerate(records, 1), key=lambda item: (item[1]["seq"], item[0]))


def execution_failed(execution):
    return (str(execution.get("status")).lower() in {"error", "failed", "timeout", "timed_out"}
            or execution.get("timed_out") is True
            or (type(execution.get("exit_code")) is int and execution["exit_code"] != 0))


def event_failed(record):
    data = object_value(record.get("data"))
    execution = object_value(data.get("execution"))
    return (
        record["type"].endswith((".error", ".failed", ".timeout"))
        or any(str(status).lower() in {"error", "failed", "timeout", "timed_out"}
               for status in (data.get("status"), data.get("state")))
        or execution_failed(execution)
        or bool(data.get("error"))
        or object_value(data.get("response")).get("success") is False
        or object_value(data.get("response")).get("isError") is True
        or bool(object_value(data.get("response")).get("error"))
    )


def message_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(block["text"] for block in content
                         if isinstance(block, dict) and isinstance(block.get("text"), str))
    return ""


def event_message(record, record_number, step, *, content=None):
    kind = record["type"]
    data = object_value(record.get("data"))
    observed = object_value(data.get("message")) if kind == "message.observed" else {}
    role = observed.get("role")
    if role == "developer":
        role = "system"
    if role not in ("system", "user", "assistant", "tool"):
        role = "assistant" if kind in {"tool.queued", "model.call.completed"} else "tool"
    # Chat/user identifiers are retained in the source export.
    if content is None:
        data_for_diagnosis = {key: value for key, value in record.items()
                              if key not in {"chat_id", "user_id", "_source_range", "_has_input", "_has_output",
                                             "_has_request", "_has_performance", "_content_refs"}}
        if "data" in data_for_diagnosis:
            data_for_diagnosis["data"] = without_performance(data_for_diagnosis["data"])
        content = json.dumps(payload(data_for_diagnosis), ensure_ascii=False, indent=2)
    operation = data.get("tool_name") or data.get("model") or kind
    return Message(step=step, role=role, content=content, name=str(operation),
                   source_step=f"gdeclaw:{record_number}",
                   judgable=role not in {"user", "system"} and (
                       role == "assistant" or event_failed(record) or kind.startswith(("approval.", "context.input_changed"))
                   ))
