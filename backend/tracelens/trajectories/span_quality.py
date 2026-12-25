"""Read span-specific execution and reply envelopes for process evidence."""

from contextlib import nullcontext

from .adapters.deepagent import call_scope
from .adapters.otel_genai import INPUT, OUTPUT, projected_reply, wrapper_ids
from .diagnostic_content import decoded, model_choice, obj
from .execution_model import execution_trace
from .quality_delivery import AGENT_KINDS, Delivery, candidate, end_time, model_kind, tool_kind
from .quality_evidence import QualitySource


def deepagent_quality(trace):
    return nullcontext(DeepAgentQuality(trace, execution_trace(trace)))


def otel_quality(trace):
    return nullcontext(OTelQuality(trace, execution_trace(trace)))


class DeepAgentQuality(QualitySource):
    def __init__(self, trace, facts):
        super().__init__(trace, facts.as_view())
        for call in self.calls:
            call["source_error"] = call.get("deepagent_error")
        # These bounds describe the evidence interval, not an inferred tool runtime.
        for index, row in enumerate(facts.observed_tools(self.calls)):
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


def branch_delivery(calls, owners, attrs):
    """Shared by the conversation view and quality evidence for non-linear OTLP."""
    def is_model(call):
        fields = attrs[call["span_id"]]
        return (not tool_kind(call) and str(call["kind"]).upper() not in AGENT_KINDS
                and (INPUT in fields or OUTPUT in fields))

    # Completion time cannot select an answer across concurrent branches.
    # Require a single, explicit Agent result covering the observed calls.
    roots = [c for c in calls if str(c["kind"]).upper() in AGENT_KINDS and owners[c["span_id"]] is None]
    if not roots:
        models = [call for call in calls if is_model(call)]
        for call in models:
            output = decoded(call["output"])
            if isinstance(output, list) and len(output) > 1:
                return Delivery("ambiguous_output", call)
        return Delivery("ambiguous_scope") if len(models) > 1 else Delivery()
    if len(roots) > 1:
        return Delivery("ambiguous_scope")
    root = roots[0]
    output = decoded(root["output"])
    if not isinstance(output, list) or not output:
        return Delivery("empty", root)
    if len(output) != 1:
        return Delivery("ambiguous_output", root)
    # The execution view orders parents before their children.
    members = {root["span_id"]}
    for call in calls:
        if call["parent_id"] in members:
            members.add(call["span_id"])
        if (call["span_id"] not in members or end_time(call) > end_time(root)) and (
                tool_kind(call) or model_kind(call) or is_model(call)):
            return Delivery("ambiguous_scope", root)
    return candidate(root, output[0], "agent_output")


class OTelQuality(QualitySource):
    def __init__(self, trace, facts):
        super().__init__(trace, facts.as_view())
        self.attrs = {span.span_id: span.attributes for span in facts.spans}
        self.wrappers = wrapper_ids(facts.step_sources)
        self.last_user = next((message for message in reversed(trace.messages) if message.role == "user"), None)
        if trace.linear_error:
            # Two unrelated branches can share an Agent or lack Agent spans entirely.
            # Restrict possible retries to siblings under a recorded direct parent.
            for call in self.tools:
                parent = call["parent_id"]
                self.scopes[call["span_id"]] = (("parent", parent) if parent in self.by_span
                                                 else ("isolated", call["span_id"]))

    def attributes(self, call):
        return self.attrs[call["span_id"]]

    def delivery(self):
        if not self.trace.linear_error:
            return super().delivery()
        return branch_delivery(self.calls, self.scopes, self.attrs)

    def root(self):
        root = super().root()
        if root and self.wrappers and self._unscoped_reply(root):
            return None
        if root and self.last_user:
            origins = [self.by_span[ref.span_id.lower()] for ref in self.last_user.source_refs if ref.attribute == INPUT
                       and ref.span_id.lower() in self.by_span]
            if origins and all(call["start_offset_us"] > end_time(root) for call in origins):
                return None
        return root

    def _unscoped_reply(self, root):
        # A parentless, empty Agent marker must not hide the sole independently
        # confirmed model reply. Do not move tools or models between scopes.
        if (root["input"] or root["output"] or root["parent_id"]
                or candidate(root, None, "agent_output", explicit=True).reason != "empty"
                or sum(str(c["kind"]).upper() in AGENT_KINDS for c in self.calls) != 1):
            return False
        models = [call for call in self.calls if self.is_model(call)]
        return (len(models) == 1 and not models[0]["parent_id"]
                and root["start_offset_us"] <= models[0]["start_offset_us"]
                and end_time(models[0]) <= end_time(root))

    def root_output(self, root):
        output = decoded(root["output"])
        return next(iter(reversed(output)), None) if isinstance(output, list) else output

    def is_model(self, call):
        if call["span_id"] in self.wrappers or tool_kind(call) or str(call["kind"]).upper() in AGENT_KINDS:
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
        return candidate(model, projected_reply(message), "model_output", step=step if refs else None)
