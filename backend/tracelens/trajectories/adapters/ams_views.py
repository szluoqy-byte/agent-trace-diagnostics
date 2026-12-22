"""Read the same AMS capture for timeline, conversations and diagnosis evidence."""

from contextlib import nullcontext
from dataclasses import replace

from .ams import mapping, tool_result
from ..conversation_view import excerpt, output_excerpt, turn, turn_page
from ..diagnosis_sources import DiagnosisSource
from ..execution_model import SourceRef, StepSource, captured_span, execution, portable_view
from ..quality_delivery import Delivery
from ..quality_evidence import QualitySource


def resolve(source, span_id):
    number, path = source["locations"][span_id]
    value = source["records"][number - 1]
    for key in path.split("/")[1:]:
        value = value[int(key)] if isinstance(value, list) else value[key]
    return SourceRef(number, path), value


def normalize(data, hydrate):
    view = portable_view(data)
    source = data["adapter_source"]["payload"]
    spans, refs = [], {}
    for call in view["calls"]:
        key = call["span_id"]
        ref, raw = resolve(source, key)
        refs[key] = ref
        if hydrate:
            call["raw"] = raw if isinstance(raw, dict) else {"text": raw}
        attrs = {}
        if call["kind"] == "LLM":
            info = raw["info"]
            tokens = mapping(info.get("tokens"))
            attrs = {"gen_ai.response.model": info.get("model_id"), "gen_ai.provider.name": info.get("provider_id"),
                     "gen_ai.usage.input_tokens": tokens.get("input"), "gen_ai.usage.output_tokens": tokens.get("output")}
        elif call["kind"] == "TOOL":
            attrs = {"gen_ai.tool.name": call["title"], "gen_ai.tool.call.id": raw.get("call_id")}
        spans.append(captured_span(call, (ref,), view["time_origin_unix_us"],
                                   attributes={k: v for k, v in attrs.items() if v is not None}))
    edges = [StepSource(**row, source_ref=refs[row["span_id"]]) for row in view["message_sources"]]
    return execution(data, data["task_id"], view, spans, edges=edges)


def conversation(data, offset):
    rows = []
    for call in data["adapter_source"]["calls"]:
        step, key = call["steps"][0], call["span_id"]
        if call["kind"] == "USER":
            rows.append(turn(excerpt(call["input"], span_id=key, step=step)))
        elif rows and call["kind"] == "LLM":
            rows[-1]["output"] = output_excerpt(call["output"], "model", span_id=key, step=step,
                                                finish=call["finish_reason"], failed=call["status_code"] == "error")
    return turn_page(data, rows, offset)


def diagnosis_sources(trace):
    facts, steps = {}, {}
    for call in trace.adapter_source.calls:
        step = steps[call.span_id] = call.steps[0]
        event = {"LLM": "model_output", "TOOL": "tool_response", "USER": "human_feedback"}.get(call.kind)
        facts[step] = DiagnosisSource(
            span_id=call.span_id, span_kind=call.kind, parent_step=steps.get(call.parent_id),
            agent_name=trace.agent_identity.name if call.kind == "LLM" and trace.agent_identity else None,
            event_type="error" if call.status_code == "error" else event,
        )
    return facts


class AMSQuality(QualitySource):
    def delivery(self):
        # A reply to an earlier question cannot satisfy a later unanswered turn.
        last = next((call for call in reversed(self.calls) if call["kind"] in ("USER", "LLM")), None)
        if last and last["kind"] == "USER":
            return Delivery(reason="intermediate", source=last)
        return super().delivery()

    def read_tool(self, call):
        observed = super().read_tool(call)
        _, raw = resolve(self.trace.adapter_source.payload, call["span_id"])
        state = raw["state"]
        _, _, code = tool_result(state)
        return replace(observed, execution={"exit_code": code} if code is not None else None,
                       unavailable=mapping(state.get("metadata")).get("truncated") is True)


def quality(trace):
    return nullcontext(AMSQuality(trace, portable_view(trace.model_dump())))
