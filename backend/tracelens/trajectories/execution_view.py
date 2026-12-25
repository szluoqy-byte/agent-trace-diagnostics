"""Dispatch workbench views while keeping the default summary free of raw packets."""

from .diagnostic_content import obj
from .execution_model import execution_trace
from .execution_model import execution_view as execution_view
from .registry import reader_for


def recorded_issue(call, *, inspect_output=True):
    """Only flag explicit execution signals, independent of the business outcome."""
    status = str(call["status_code"]).lower()
    finish = str(call["finish_reason"]).lower().replace("-", "_")
    output = obj(call.get("output")) if inspect_output else {}
    if (status in ("timeout", "timed_out") or finish == "timeout" or output.get("timed_out") is True
            or str(output.get("error")).lower() in ("timeout", "timed_out")):
        return "timeout"
    if finish == "content_filter":
        return "content_filter"
    if (status in ("error", "failed", "status_code_error") or finish in ("error", "failed")
            or output.get("success") is False or output.get("isError") is True or output.get("error")):
        return "error"
    return None


def public_view(view, summary, *extra_fields):
    if summary:
        view.pop("time_origin_unix_us", None)
        fields = ("span_id", "title", "kind", "duration_us", "recorded_issue", *extra_fields)
        view["calls"] = [{key: call[key] for key in fields} for call in view["calls"]]
    return view


def workbench_execution(data, *, summary):
    """Keep call identity and ordering without resolving archive bodies for the overview."""
    execution = execution_trace(data, hydrate=not summary)
    adapter = reader_for(data)
    if adapter and adapter.present:
        return adapter.present(data, execution, summary)
    view = execution.as_view()
    for call in view["calls"]:
        messages = obj(call.get("input")).get("messages")
        call["has_request"] = call["kind"] == "LLM" and isinstance(messages, list) and bool(messages)
        call["recorded_issue"] = recorded_issue(call)
    return public_view(view, summary, "parent_id", "has_request")
