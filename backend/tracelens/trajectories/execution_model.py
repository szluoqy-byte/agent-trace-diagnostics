"""OTel-shaped execution facts. Built by reference over one stored capture, never re-persisted."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import Literal

from .diagnostic_content import decoded
from .identity import source_ref
from .models import Trajectory, trajectory_format
from .registry import reader_for


@dataclass(frozen=True, eq=False)
class Source:
    format: str
    _capture: dict = field(repr=False, compare=False)

    @cached_property
    def ref(self) -> str:
        # Reading a timeline must not serialize a large capture just to compute an unused id.
        return source_ref(self._capture)


@dataclass(frozen=True, slots=True)
class SourceRef:
    """Native span id or one-based archive record, with an optional JSON Pointer."""
    record: str | int
    path: str = ""


@dataclass(frozen=True, slots=True)
class StepSource:
    """A projection edge, not a span parent or an OTel Link."""
    step: int
    span_id: str  # Display target, including point-event rows in older reports.
    field: str
    primary: bool
    source_ref: SourceRef
    message_index: int | None = None

    def as_mapping(self):
        return {"step": self.step, "span_id": self.span_id, "field": self.field, "primary": self.primary}


@dataclass(frozen=True, slots=True, kw_only=True)
class Event:
    name: str
    span_id: str | None
    source_refs: tuple[SourceRef, ...]
    attributes: dict = field(default_factory=dict)
    time_unix_nano: int | None = None
    sequence: int | None = None
    evidence_kind: Literal["recorded", "observed"] = "recorded"


@dataclass(frozen=True, slots=True, kw_only=True)
class Span:
    span_id: str
    parent_span_id: str | None
    name: str
    source_refs: tuple[SourceRef, ...]
    kind: str | int | None = None
    start_time_unix_nano: int | None = None
    end_time_unix_nano: int | None = None
    status: dict = field(default_factory=dict)
    attributes: dict = field(default_factory=dict)
    links: tuple[dict, ...] = ()
    resource: dict = field(default_factory=dict)
    scope: dict = field(default_factory=dict)
    # Captured bodies are read by reference, distinct from text rendered for a diagnosis.
    _packet: dict = field(repr=False, compare=False)

    @property
    def operation(self):
        return self.attributes.get("gen_ai.operation.name")

    @property
    def input(self):
        return decoded(self._packet.get("input"))

    @property
    def output(self):
        return decoded(self._packet.get("output"))

    def as_call(self):
        return {**self._packet, "span_id": self.span_id, "parent_id": self.parent_span_id,
                "title": self._packet.get("title") or self.name}


@dataclass(slots=True)
class ExecutionTrace:
    trace_id: str
    source: Source
    spans: tuple[Span, ...]
    events: tuple[Event, ...]
    step_sources: tuple[StepSource, ...]
    outcome: str
    outcome_deviation: str
    # Display order is independent of event sequence and of the linear diagnosis.
    _rows: tuple[Span | dict, ...] = field(repr=False)
    _clock: dict = field(repr=False)

    def as_view(self):
        return {"calls": [row.as_call() if isinstance(row, Span) else row.copy() for row in self._rows],
                "message_sources": [edge.as_mapping() for edge in self.step_sources], **self._clock}

    def observed_tools(self, calls):
        index = {call["span_id"]: call for call in calls}
        for event in self.events:
            if event.evidence_kind == "observed" and event.name == "gen_ai.tool.message":
                attrs = event.attributes
                yield {"owner": event.span_id, "request": index[event.source_refs[0].record],
                       "observation": index[event.source_refs[1].record], "name": attrs["gen_ai.tool.name"],
                       "arguments": attrs["gen_ai.tool.call.arguments"], "result": attrs["gen_ai.tool.call.result"]}


def execution(data, trace_id, view, spans, events=(), *, edges=None):
    """Point events keep their historical UI addresses without becoming fictitious spans."""
    index = {span.span_id: span for span in spans}
    if edges is None:
        edges = (StepSource(**row, source_ref=SourceRef(row["span_id"])) for row in view["message_sources"])
    return ExecutionTrace(
        trace_id=trace_id, source=Source(trajectory_format(data), data), spans=tuple(index.values()),
        events=tuple(events), step_sources=tuple(edges), outcome=data.get("outcome", "unknown"),
        outcome_deviation=data.get("outcome_deviation", ""),
        _rows=tuple(index.get(row["span_id"], row) for row in view["calls"]),
        _clock={key: view[key] for key in ("time_origin_unix_us",) if key in view},
    )


def captured_span(call, refs, origin_us, *, attributes=None, name=None, resource=None):
    """Never turn a relative clock into a Unix timestamp or a semantic operation into SpanKind."""
    def instant(offset):
        return (origin_us + offset) * 1000 if origin_us is not None and offset is not None else None
    attrs = dict(attributes or {})
    kind = str(call["kind"]).upper()
    operation = {"AGENT": "invoke_agent", "LLM": "chat", "TOOL": "execute_tool"}.get(kind)
    if kind.startswith("TOOL") or kind == "EXECUTE_TOOL":
        operation = "execute_tool"
    if operation:
        attrs.setdefault("gen_ai.operation.name", operation)
    if call.get("finish_reason"):
        attrs.setdefault("gen_ai.response.finish_reasons", [call["finish_reason"]])
    return Span(span_id=call["span_id"], parent_span_id=call.get("parent_id"), name=name or call["title"],
                source_refs=refs, attributes=attrs, resource=resource or {}, start_time_unix_nano=instant(call.get("start_offset_us")),
                end_time_unix_nano=instant(call.get("end_offset_us")),
                status={"code": call["status_code"]} if call.get("status_code") is not None else {},
                _packet=call)


def portable_view(data):
    source = data.get("adapter_source") or {}
    calls, mappings, depths, seen = [], [], {}, set()
    for item in source.get("calls", []):
        call = item.copy()
        steps = call.pop("steps")
        span = call["span_id"]
        start, end = call["start_offset_us"], call["end_offset_us"]
        depth = depths[span] = depths.get(call["parent_id"], -1) + 1
        calls.append({"raw": {}, **call, "depth": depth, "start_order": min(steps, default=None),
                      "end_order": max(steps, default=None),
                      "duration_us": end - start if end is not None and start is not None else None})
        for step in steps:
            mappings.append({"step": step, "span_id": span, "field": "content", "primary": step not in seen})
            seen.add(step)
    view = {"calls": calls, "message_sources": mappings}
    if source:
        view["time_origin_unix_us"] = source.get("time_origin_unix_us")
    return view


def execution_trace(trace: Trajectory | dict, *, hydrate=False) -> ExecutionTrace:
    data = trace.model_dump() if isinstance(trace, Trajectory) else trace
    adapter = reader_for(data)
    if adapter and adapter.normalize:
        return adapter.normalize(data, hydrate)
    view = adapter.execution(data) if adapter and adapter.execution else portable_view(data)
    spans = (captured_span(call, (SourceRef(call["span_id"]),), view.get("time_origin_unix_us"))
             for call in view["calls"])
    return execution(data, data.get("task_id", ""), view, spans)


def execution_view(data, *, hydrate=True):
    """Compatibility projection for existing clients and reports."""
    return execution_trace(data, hydrate=hydrate).as_view()
