"""Process evidence access for registered sources, independent of evaluation and scoring."""

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace

from .diagnostic_content import decoded, http_status, model_choice, obj, payload
from .models import Trajectory
from .quality_delivery import (
    AGENT_KINDS, Delivery, candidate, end_time, is_descendant, model_kind, root_agent, tool_kind,
)


@dataclass(frozen=True)
class ToolPayload:
    """The observed result and execution signals are separate evidence."""
    name: str
    arguments: object
    result: object
    failed: bool
    execution: dict | None = None
    unavailable: bool = False


def tool_failed(call, output):
    response = output if isinstance(output, dict) else {}
    return (
        bool(call.get("source_error")) or str(call["status_code"]).lower() in {"2", "error", "status_code_error", "failed"}
        or str(call["finish_reason"]).lower().replace("-", "_") in {"error", "failed", "timeout", "content_filter"}
        or response.get("success") is False or response.get("isError") is True or bool(response.get("error"))
    )


def span_execution(attrs):
    """Keep execution signals separate from the result observed by the caller."""
    code = http_status(attrs)
    signals = {"http_status": code} if code is not None and code >= 400 else {}
    if isinstance(kind := attrs.get("error.type"), str) and kind:
        signals["error_type"] = kind[:120]
    return signals


class QualitySource:
    """Expose call metadata first. Resolve tool bodies only for requested calls.

    A portable execution view supplies all the defaults. Sources with an index
    can opt into preselection by setting lazy and providing has_input/has_output.
    """

    lazy = False
    recorded_order_first = False

    def __init__(self, trace: Trajectory, view: dict):
        self.trace = trace
        self.calls = view["calls"]
        self.by_span = {call["span_id"]: call for call in self.calls}
        self.scopes, self.locations = {}, {}
        steps = {}
        for source in view["message_sources"]:
            if source["primary"]:
                steps.setdefault(source["span_id"], source["step"])
        # The normalized view orders known parents before their children.
        for number, call in enumerate(self.calls, 1):
            span_id, parent = call["span_id"], call["parent_id"]
            parent_call = self.by_span.get(parent)
            self.scopes[span_id] = (parent if parent_call and str(parent_call["kind"]).upper() in AGENT_KINDS
                                    else self.scopes.get(parent))
            self.locations[span_id] = {"span_id": span_id, "step": steps.get(span_id),
                                       "call_number": number, "title": call["title"]}
        self.tools = [call for call in self.calls if tool_kind(call)]

    def attributes(self, call):
        return {}

    def read_tool(self, call) -> ToolPayload:
        attrs = self.attributes(call)
        args, output = map(decoded, (call["input"], call["output"]))
        signals = span_execution(attrs)
        failed = (tool_failed(call, output) or attrs.get("success") is False
                  or bool(attrs.get("error.type") or attrs.get("error.message")) or "http_status" in signals)
        return ToolPayload(name=attrs.get("gen_ai.tool.name") or attrs.get("tool.name") or call["title"],
                           arguments=payload(args), result=payload(output), failed=failed, execution=signals)

    def root(self):
        return root_agent(self.calls, self.scopes, ordered=self.recorded_order_first)

    def root_output(self, root):
        output = decoded(root["output"])
        # Portable calls may carry the delivered JSON itself instead of a chat envelope.
        if isinstance(output, dict) and not output.keys() & {
            "content", "parts", "role", "structured_output", "output", "result", "error", "refusal",
            "tool_calls", "function_call", "is_last", "finish_reason", "finished_reason",
        }:
            return {"structured_output": output}
        return output

    def model_delivery(self, owner):
        models = [call for call in self.calls if self.scopes[call["span_id"]] == owner and model_kind(call)]
        if any(call["end_offset_us"] is None for call in models) and all(call.get("end_order") is not None for call in models):
            model = max(models, key=lambda call: call["end_order"])
        else:
            model = max(models, key=end_time, default=None)
        if model is None:
            return Delivery()
        output = model["output"]
        choice = model_choice(obj(output))
        return candidate(model, choice.get("message") or output, "model_output", finish_reason=choice.get("finish_reason"))

    def ended_after(self, later, prior):
        # Event streams carry an authoritative order. Span sources prefer timestamps.
        has_clock = later["end_offset_us"] is not None and prior["end_offset_us"] is not None
        if self.recorded_order_first or not has_clock:
            if later.get("end_order") is not None and prior.get("end_order") is not None:
                return later["end_order"] > prior["end_order"]
        return has_clock and later["end_offset_us"] > prior["end_offset_us"]

    def delivery(self) -> Delivery:
        root = self.root()
        owner = root["span_id"] if root else None
        root_result = Delivery()
        if root:
            output = self.root_output(root)
            if not isinstance(output, dict) or output.get("role", "assistant") == "assistant":
                root_result = candidate(root, output, "agent_output", explicit=True)
                if root_result.reason not in {"empty", "no_candidate"}:
                    return root_result
        result = self.model_delivery(owner)
        if result.reason == "no_candidate":
            return root_result
        if result.text and any(tool_kind(call) and is_descendant(call, owner, self.by_span)
                               and self.ended_after(call, result.source) for call in self.calls):
            return replace(result, reason="later_tool", text="")
        return result


def open_quality_source(trace: Trajectory) -> AbstractContextManager[QualitySource]:
    from .registry import adapter_for
    from .execution_view import execution_view

    adapter = adapter_for(trace)
    if adapter and adapter.quality:
        return adapter.quality(trace)
    return nullcontext(QualitySource(trace, execution_view(trace.model_dump())))
