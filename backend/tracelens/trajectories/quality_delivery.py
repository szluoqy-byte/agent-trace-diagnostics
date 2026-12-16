"""Shared completion and turn checks for the process evidence sources."""

from dataclasses import dataclass, replace
import json

from .diagnostic_content import failed_finish, obj, payload
from .adapters.gdeclaw import blob_count


AGENT_KINDS = {"AGENT", "INVOKE_AGENT", "AGENT_TASK"}
TOOL_REQUESTS = {"tool_call", "tool_calls", "tool_use", "function_call"}
TOOL_RESULTS = {"tool_result", "tool_results", "tool_call_response", "tool_output", "function_result", "function_call_output"}
TOOL_BOUNDARIES = TOOL_REQUESTS | TOOL_RESULTS
STOP_REASONS = TOOL_REQUESTS | {"length", "timeout", "cancelled", "incomplete", "max_tokens", "refusal"}
MODEL_TERMINALS = {"stop", "end_turn", "stop_sequence", "complete", "completed", "success", "finished"}
UNAVAILABLE_DELIVERY = {"external_reference", "missing_reference", "ambiguous_reference", "empty"}
ARTIFACT_FIELDS = ("name", "filename", "path", "file_id", "artifact_id", "id", "media_type")


@dataclass
class Delivery:
    reason: str = "no_candidate"
    source: dict | None = None
    text: str = ""
    step: int | None = None


def end_time(call):
    return call["end_offset_us"] if call["end_offset_us"] is not None else -1


def tool_kind(call):
    kind = str(call["kind"]).upper()
    return kind == "EXECUTE_TOOL" or kind.startswith("TOOL")


def model_kind(call):
    return str(call["kind"]).lower() in {"llm", "chat", "text_completion", "generate_content"}


def root_agent(calls, scopes, *, ordered=False):
    roots = [call for call in calls if str(call["kind"]).upper() in AGENT_KINDS
             and scopes[call["span_id"]] is None and not call.get("subagent")]
    # A newer Agent turn can start before background activity from a prior turn ends.
    use_order = ordered or any(call["start_offset_us"] is None for call in roots)
    return max(roots, key=lambda c: (c.get("start_order") if use_order and c.get("start_order") is not None
                                     else c["start_offset_us"] if c["start_offset_us"] is not None
                                     else end_time(c), end_time(c)), default=None)


def is_descendant(call, root_id, by_span):
    if root_id is None:
        return True
    seen = set()
    parent = call["parent_id"]
    while parent and parent not in seen:
        if parent == root_id:
            return True
        seen.add(parent)
        parent = by_span.get(parent, {}).get("parent_id")
    return False


def structured(value):
    return json.dumps(payload(value), ensure_ascii=False, separators=(",", ":"))


def content_text(content):
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        return structured(content) if content else ""
    if isinstance(content, list):
        chunks = []
        for part in content:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if not (kind is None or isinstance(kind, str)):
                continue
            if kind in {"text", "output_text", None}:
                text = part.get("text", part.get("content"))
                if isinstance(text, str):
                    chunks.append(text)
            if kind in {"file", "artifact", "output_file"}:
                metadata = obj(part.get("file") or part.get("artifact") or part)
                fields = {key: metadata[key] for key in ARTIFACT_FIELDS
                          if isinstance(metadata.get(key), str) and metadata[key].strip()}
                if any(key != "media_type" for key in fields):
                    chunks.append(structured({"type": part["type"], **fields}))
        return "\n".join(chunks).strip()
    return ""


def finish_reasons(call, message, finish_reason=None):
    finish = str(finish_reason or message.get("finished_reason") or message.get("finish_reason")
                 or call.get("finish_reason") or "")
    return {reason.strip().lower().replace("-", "_") for reason in finish.split(",") if reason.strip()}


def candidate(call, message, method, *, step=None, explicit=False, finish_reason=None):
    if isinstance(message, str):
        message = {"content": message}
    message = obj(message)
    result = Delivery(source=call, step=step)
    reasons = finish_reasons(call, message, finish_reason)
    if (call.get("source_error") or any(failed_finish(reason) for reason in reasons)
            or str(call.get("status_code")).lower() in {"error", "failed", "status_code_error", "2"}
            or message.get("error") or message.get("refusal")):
        return replace(result, reason="failed_output")
    if (reasons & STOP_REASONS or message.get("role", "assistant") != "assistant" or message.get("is_last") is False
            or any(message.get(key) for key in ("tool_calls", "function_call"))):
        return replace(result, reason="intermediate")
    content = message.get("parts", message.get("content"))
    structured_output = message.get("structured_output")
    pending_tool = False
    if explicit and content is None and structured_output is None:
        structured_output = message.get("output", message.get("result"))
    if isinstance(content, list):
        boundaries = TOOL_BOUNDARIES if method == "completion_reference" else TOOL_REQUESTS
        last_tool = next((index for index in reversed(range(len(content))) if isinstance(part := content[index], dict)
                          and isinstance(kind := part.get("type"), str) and kind in boundaries), None)
        if last_tool is not None:
            if not explicit:
                return replace(result, reason="intermediate")
            pending_tool = obj(content[last_tool])["type"] in TOOL_REQUESTS
            content = content[last_tool + 1:]
    if blob_count(content) or blob_count(structured_output) or "_trajectory_blob_ref" in message:
        return replace(result, reason="external_reference")
    text = content_text(content)
    if pending_tool and method == "completion_reference" and not text and not structured_output:
        return replace(result, reason="intermediate")
    if not text:
        if isinstance(structured_output, (dict, list)) and structured_output:
            text = structured(structured_output)
        elif isinstance(structured_output, str):
            text = structured_output.strip()
    return Delivery(method, call, text, step) if text else replace(result, reason="empty")
