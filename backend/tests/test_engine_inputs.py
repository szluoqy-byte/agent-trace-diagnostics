"""Contracts between visible execution context and native failure-engine schemas."""

import json
from pathlib import Path

import pytest

from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trajdebug import input as trajdebug_input
from tracelens.diagnosis.input import diagnosis_input, to_unified
from tracelens.trajectories import registry
from tracelens.trajectories.diagnosis_sources import DiagnosisSource
from tracelens.trajectories.ingest import parse_upload
from tracelens.trajectories.models import AdapterSource, Message, RuntimeInput, Trajectory


def execution_trace():
    return Trajectory(
        title="visibility", task_id="visibility", task_description="task", outcome="failed",
        annotation={"answer": "HIDDEN GOLD"}, outcome_deviation="POST-RUN",
        messages=[
            Message(step=0, role="user", content="question"),
            Message(step=1, role="assistant", content="request", source_step="raw:7"),
            Message(step=2, role="tool", content="response", judgable=False, compress_role="preserve"),
        ],
        runtime_inputs=[
            RuntimeInput(source_id=key, kind="policy", content=key.upper(), provenance="fixture",
                         available_from=step, visibility="agent_visible")
            for key, step in [("initial", 0), ("late", 2), ("more", 2)]
        ],
    )


def test_engines_share_visible_context_without_mutating_source_or_leaking_post_run_findings():
    trace = execution_trace()
    original = trace.model_dump()
    visible = diagnosis_input(trace)
    task = "task\n\n[可见运行时输入 initial]\nINITIAL"
    messages = ["question", "request", "response\n\n[可见运行时输入 late]\nLATE\n\n[可见运行时输入 more]\nMORE"]
    assert visible.task_description == task
    assert [message.content for message in visible.messages] == messages
    native, agent, chief = to_unified(trace), to_agentdebugx(trace), to_chief(trace)
    assert native == trajdebug_input.to_unified(trace)
    assert native["metadata"]["task_description"] == agent["goal"] == chief["question"] == task
    assert [row["content"] for row in native["messages"]] == messages
    assert [row["content"] for row in chief["history"]] == messages
    assert [row.get("input", row.get("output")) for row in agent["events"]] == messages
    assert agent["events"][1]["metadata"]["source_step"] == "raw:7"
    assert "source_step" not in native["messages"][1]
    assert native["messages"][2]["compress_role"] == "preserve"
    assert native["messages"][2]["judgable"] is chief["history"][2]["judgable"] is False
    for marker in ("HIDDEN GOLD", "POST-RUN"):
        assert marker not in json.dumps([native, agent, chief])
    assert trace.model_dump() == original


def test_native_schema_validation_is_local_to_trajdebug(monkeypatch):
    path = Path(__file__).resolve().parents[2] / "frontend/public/templates/deepagent-template.json"
    trace, = parse_upload(path.read_bytes(), path.name, workbench=True)
    trace.outcome = "failed"

    def reject(_):
        raise ValueError("native schema")

    monkeypatch.setattr(trajdebug_input, "validate_unified", reject)
    assert len(to_agentdebugx(trace)["events"]) == len(to_chief(trace)["history"]) == len(trace.messages)
    with pytest.raises(ValueError, match="native schema"):
        to_unified(trace)
    assert to_unified(execution_trace())["metadata"]["reward"] == 0


def test_new_source_can_supply_event_facts_without_changing_failure_engines(monkeypatch):
    adapter = registry.TrajectoryAdapter(
        id="custom_source", label="Custom",
        diagnosis_sources=lambda _: {
            1: DiagnosisSource(agent_name="planner", event_type="model_input", parent_step=0),
            2: DiagnosisSource(span_id="check", span_kind="CHECK", actor_kind="observation",
                               event_type="observation", metadata={"ref": "r1"}),
        },
    )
    monkeypatch.setattr(registry, "registered_adapters", lambda: {adapter.id: adapter})
    trace, = adapter.bind([execution_trace()])
    trace.adapter_source = AdapterSource(payload={"private": "CAPTURE ONLY"})
    native, agent, chief = to_unified(trace), to_agentdebugx(trace), to_chief(trace)
    _, request, result = agent["events"]
    assert request["event_type"] == "llm.call"
    assert request["parent_event_id"] == "step-0"
    assert request["agent_name"] == chief["history"][1]["role"] == "planner"
    assert chief["history"][1]["parent_step"] == 0
    assert result["metadata"]["span_id"] == "check"
    assert result["metadata"]["ref"] == "r1"
    assert result["event_type"] == chief["history"][2]["role"] == "observation"
    assert "CAPTURE ONLY" not in json.dumps([native, agent, chief])


@pytest.mark.parametrize("project", [to_unified, to_agentdebugx, to_chief])
def test_missing_outcome_is_rejected_before_engine_adaptation(project):
    trace = execution_trace()
    trace.outcome_deviation = ""
    trace.outcome = "unknown"
    with pytest.raises(ValueError, match="运行结果"):
        project(trace)
