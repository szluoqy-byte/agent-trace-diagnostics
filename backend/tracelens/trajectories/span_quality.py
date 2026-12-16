"""Read span-specific execution and reply envelopes for process evidence."""

from contextlib import nullcontext

from .adapters.deepagent import call_scope
from .adapters.otel_genai import INPUT, OUTPUT, _attributes
from .deepagent_observations import observed_tools
from .diagnostic_content import decoded, model_choice, obj
from .execution_view import execution_view
from .quality_delivery import AGENT_KINDS, Delivery, candidate, end_time, model_kind, tool_kind
from .quality_evidence import QualitySource


def deepagent_quality(trace):
    return nullcontext(DeepAgentQuality(trace, execution_view(trace.model_dump())))


def otel_quality(trace):
    return nullcontext(OTelQuality(trace, execution_view(trace.model_dump())))


class DeepAgentQuality(QualitySource):
    def __init__(self, trace, view):
        super().__init__(trace, view)
        for call in self.calls:
            call["source_error"] = call.get("deepagent_error")
        # These bounds describe the evidence interval, not an inferred tool runtime.
        for index, row in enumerate(observed_tools(self.calls)):
            source = row["observation"]
            key = ("observed", index)
            self.scopes[key] = row["owner"]
            self.locations[key] = {**self.locations[source["span_id"]], "title": row["name"]}
            self.tools.append({"span_id": key, "title": row["name"], "kind": "TOOL", "raw": {},
                               "input": row["arguments"], "output": row["result"], "status_code": None,
                               "finish_reason": None, "start_offset_us": row["request"]["end_offset_us"],
                               "end_offset_us": source["start_offset_us"]})
        self.tools.sort(key=lambda call: call["start_offset_us"] if call["start_offset_us"] is not None else float("inf"))

    def attributes(self, call):
        return obj(call["raw"].get("attributes"))

    def root_output(self, root):
        output = decoded(root["output"])
        if isinstance(output, dict) and "parts" in output:
            # Some exporters encode parts as a JSON string, including the literal "[]".
            parts = decoded(output["parts"])
            output = {**output, "parts": parts if isinstance(parts, list) else []}
            if not output["parts"]:
                output.pop("parts")
        return output

    def model_delivery(self, owner):
        if owner is None and any(call.get("subagent") for call in self.calls):
            return Delivery()
        scoped = [call for call in self.calls if self.scopes[call["span_id"]] == owner]
        models = [call for call in scoped if model_kind(call)]
        steps = [call for call in scoped if call["kind"] == "STEP"]
        if steps:
            last = max(steps, key=end_time)
            if last.get("source_error"):
                return Delivery("failed_output", last)
            kinds = {call["span_id"]: str(call["kind"]).upper() for call in self.calls}
            models = [call for call in models if call_scope(call, self.by_span, kinds)[1]]
        if not models:
            return Delivery()
        model = max(models, key=end_time)
        output = obj(model["output"])
        choice = model_choice(output)
        return candidate(model, choice.get("message") or output, "model_output", finish_reason=choice.get("finish_reason"))


class OTelQuality(QualitySource):
    def __init__(self, trace, view):
        super().__init__(trace, view)
        self.last_user = next((message for message in reversed(trace.messages) if message.role == "user"), None)

    def attributes(self, call):
        return _attributes(call["raw"].get("attributes") or [])

    def root(self):
        root = super().root()
        if root and self.last_user:
            origins = [self.by_span[ref.span_id.lower()] for ref in self.last_user.source_refs if ref.attribute == INPUT
                       and ref.span_id.lower() in self.by_span]
            if origins and all(call["start_offset_us"] > end_time(root) for call in origins):
                return None
        return root

    def root_output(self, root):
        output = decoded(root["output"])
        return next(iter(reversed(output)), None) if isinstance(output, list) else output

    def is_model(self, call):
        if tool_kind(call) or str(call["kind"]).upper() in AGENT_KINDS:
            return False
        attrs = self.attributes(call)
        return INPUT in attrs or OUTPUT in attrs

    def model_delivery(self, owner):
        models = (call for call in self.calls if self.scopes[call["span_id"]] == owner and self.is_model(call))
        model = max(models, key=end_time, default=None)
        if model is None:
            return Delivery()
        user_step = self.last_user.step if self.last_user else -1
        refs = [(message.step, ref.message_index) for message in self.trace.messages if message.role == "assistant"
                for ref in message.source_refs if ref.attribute == OUTPUT and ref.span_id.lower() == model["span_id"]]
        step, index = max(refs, key=lambda ref: ref[0], default=(-1, None))
        if step < user_step:
            reason = "prior_turn" if refs else "empty"
            return Delivery(reason, model, step=step if refs else None)
        output = decoded(model["output"])
        message = output[index] if isinstance(output, list) and index is not None and 0 <= index < len(output) else None
        return candidate(model, message, "model_output", step=step if refs else None)
