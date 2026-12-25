"""The same execution can support different diagnosis, replay and display projections."""

import json
from dataclasses import fields

import pytest
from pydantic import ValidationError

from tracelens.config import ROOT
from tracelens.trajectories.execution_model import SourceRef, execution_trace
from tracelens.trajectories.ingest import fingerprint, parse_upload
from tracelens.trajectories.models import AdapterSource, CapturedCall, Message, Trajectory
from tracelens.trajectories.registry import diagnosis_sources


def sample(filename):
    path = ROOT / "frontend/public/templates" / filename
    trace, = parse_upload(path.read_bytes(), filename, workbench=True)
    return trace


@pytest.mark.parametrize("filename", ["otel-genai-template.json", "deepagent-template.json", "gdeclaw-template.zip"])
def test_execution_contract_does_not_change_persistence_or_make_verdict_part_of_capture(filename):
    trace = sample(filename)
    original = trace.model_dump_json()
    facts = execution_trace(trace)
    assert facts.source.format == trace.format_id
    assert facts.source.ref == "artifact://sha256/" + fingerprint(trace)
    assert all(s.source_refs for s in facts.spans)
    assert sorted(e.step for e in facts.step_sources if e.primary) == list(range(len(trace.messages)))
    assert not {"messages", "judgable", "compress_role", "annotation", "critical_step"} & {
        f.name for item in (facts, *facts.spans, *facts.events) for f in fields(item)}
    assert trace.model_dump_json() == original
    trace.outcome = "failed"
    trace.outcome_deviation = "post-run only"
    later = execution_trace(trace.model_dump())
    assert later.source.ref == facts.source.ref and later.outcome_deviation == "post-run only"
    assert "post-run only" not in json.dumps(later.as_view())


def test_otel_preserves_nanoseconds_operation_and_many_to_many_evidence():
    trace = sample("otel-genai-template.json")
    raw = trace.otel.spans[1]["span"]
    raw["kind"] = 3
    facts = execution_trace(trace)
    agent, first, tool, last = facts.spans
    assert agent.operation == "invoke_agent" and agent.parent_span_id is None
    assert all(span.parent_span_id == agent.span_id for span in (first, tool, last))
    assert first.kind == 3 and first.operation == "chat"
    assert first.start_time_unix_nano == int(raw["startTimeUnixNano"])
    assert first.end_time_unix_nano == int(raw["endTimeUnixNano"])
    assert tool.operation == "execute_tool" and tool.input == {"order_id": 42}
    assert isinstance(first.input, list)
    edges = [edge for edge in facts.step_sources if edge.step == 2]
    assert {e.span_id for e in edges} == {tool.span_id, last.span_id}
    assert [e.span_id for e in edges if e.primary] == [tool.span_id]


def test_gdeclaw_index_only_and_distinct_point_event(monkeypatch):
    trace = sample("gdeclaw-template.zip")
    def refuse(*args, **kwargs):
        pytest.fail("The execution index must not open the ZIP")
    monkeypatch.setattr("tracelens.trajectories.gdeclaw_reader.open_archive", refuse)
    facts = execution_trace(trace)
    root, model = facts.spans
    assert model.parent_span_id == root.span_id
    assert root.source_refs == (SourceRef(2), SourceRef(5))
    assert model.source_refs == (SourceRef(3), SourceRef(4))
    header = facts.events[0]
    assert header.name == "session.header" and header.span_id is None
    assert [event.sequence for event in facts.events] == [0, 1, 2, 3, 4]
    assert len(facts.as_view()["calls"]) == 3  # The header retains its historical UI address.
    assert [edge.source_ref for edge in facts.step_sources] == [e.source_refs[0] for e in facts.events]


def test_deepagent_relative_clock_and_native_name_are_preserved():
    trace = sample("deepagent-template.json")
    trace.deepagent.spans[0]["span_name"] = "native"
    trace.deepagent.spans[0]["span_display_name"] = "display"
    facts = execution_trace(trace)
    native = next(s for s in facts.spans if s.name == "native")
    assert native.as_call()["title"] == "display"
    assert native.start_time_unix_nano is None and native.end_time_unix_nano is None
    assert native.as_call()["duration_us"] is not None
    assert not facts.events


def test_portable_multiple_sources_have_one_primary_per_step():
    source = AdapterSource(calls=[
        CapturedCall(span_id="agent", kind="AGENT", title="Run", steps=[0, 1]),
        CapturedCall(span_id="chat", parent_id="agent", kind="LLM", title="Respond", steps=[1]),
    ])
    trace = Trajectory(task_id="example", title="sample", adapter_source=source,
                       messages=[Message(step=0, role="user", content="question"),
                                 Message(step=1, role="assistant", content="reply")])
    facts = execution_trace(trace)
    assert [e.primary for e in facts.step_sources if e.step == 1] == [True, False]
    assert diagnosis_sources(trace)[1].span_id == "agent"
    source.calls[1].steps = [1, 1]
    with pytest.raises(ValidationError, match="重复或越界"):
        Trajectory.model_validate(trace.model_dump())
