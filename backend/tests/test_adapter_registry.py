"""A real, discoverable fourth format. No edits to the model, router or engine dispatch."""

from dataclasses import replace
import json
import sys

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tracelens.config import Settings
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trace.evidence import build_evidence
from tracelens.diagnosis.engines.trajdebug.input import to_unified
from tracelens.main import create_app
from tracelens.trajectories import adapters, registry
from tracelens.trajectories.ingest import fingerprint, parse_upload
from tracelens.trajectories.models import Trajectory


MODULE = """
from tracelens.trajectories.registry import TrajectoryAdapter
from tracelens.trajectories.models import AdapterSource, CapturedCall, Message, Trajectory


def convert(row, filename):
    task = row["case_id"]
    prompt = row["prompt"]
    answer = row["answer"]
    calls = [
        CapturedCall(span_id="root", title="Support", kind="AGENT", steps=[3], input=prompt, output=answer,
                     start_offset_us=0, end_offset_us=8),
        CapturedCall(span_id="lookup", title="lookup", parent_id="root", kind="TOOL", steps=[1],
                     input={"order": 1}, output={"state": "done"}, start_offset_us=1, end_offset_us=2),
        CapturedCall(span_id="chat", title="Reply", parent_id="root", kind="LLM", steps=[2],
                     input={"messages": [{"role": "user", "content": prompt}]},
                     output={"content": answer}, start_offset_us=3, end_offset_us=7),
    ]
    return [Trajectory(
        title=task, task_id=task, source=filename, task_description=prompt, outcome="failed",
        messages=[Message(step=i, role=role, content=text, source_step=str(i)) for i, (role, text) in enumerate(
            [("user", prompt), ("tool", "done"), ("assistant", answer), ("assistant", answer)])],
        adapter_source=AdapterSource(version="v1", calls=calls, payload={"note": row["capture_only"]}),
    )]


ADAPTER = TrajectoryAdapter(id="order_log", label="Order Log", matches=lambda row: "case_id" in row, convert=convert)
"""

RECORD = {"case_id": "order-1", "prompt": "订单如何？", "answer": "已完成。", "capture_only": "PRIVATE_SOURCE_ONLY"}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    # Simulate one file installed in the trusted package before service startup.
    directory = tmp_path / "adapters"
    directory.mkdir()
    (directory / "order_adapter.py").write_text(MODULE, encoding="utf8")
    monkeypatch.setattr(adapters, "__path__", [*adapters.__path__, str(directory)])
    discover = registry.registered_adapters
    discover.cache_clear()
    yield directory
    discover.cache_clear()
    for module in ("order_adapter", "other_adapter"):
        sys.modules.pop(f"{adapters.__name__}.{module}", None)


def test_new_format_import_task_views_and_engine_inputs(installed, tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    formats = client.get("/api/config").json()["trajectory_formats"]
    assert {"id": "order_log", "label": "Order Log", "extensions": [".json", ".jsonl"]} in formats
    files = {"files": ("orders.jsonl", json.dumps(RECORD) + "\n" + json.dumps(dict(RECORD, case_id="order-2")))}
    preview = client.post("/api/import/preview", files=files).json()
    assert [row["input_format"] for row in preview["rows"]] == ["order_log", "order_log"]
    task = client.post("/api/tasks", json={"name": "orders", "preview_id": preview["id"]})
    assert task.status_code == 200
    assert client.get("/api/tasks/" + task.json()["task_id"]).json()["formats"] == ["order_log"]
    trace_id, _ = client.post("/api/import", files=files).json()["trace_ids"]
    assert client.get("/api/trace-library?input_format=order_log").json()["total"] == 2
    assert client.get("/api/trace-library?input_format=invalid").status_code == 422
    path = f"/api/traces/{trace_id}"
    public = client.get(path).json()["data"]
    assert public["adapter_source"] == {"version": "v1", "has_calls": True}
    assert "PRIVATE_SOURCE_ONLY" not in str(public)
    assert client.get(path + "/original").json() == RECORD
    view = client.get(path + "/execution").json()
    assert view["calls"][2]["has_request"] and view["calls"][1]["depth"] == 1
    assert client.get(path + "/execution?summary=true").json()["calls"][2]["has_request"]
    assert client.get(path + "/conversation").json()["turns"][0]["output"]["text"] == RECORD["answer"]
    play = client.get(f"/api/playground/traces/{trace_id}?span_id=chat").json()
    assert play["parameters"]["messages"][0]["content"] == RECORD["prompt"]
    assert play["original_output"]["format"] == "order_log"
    trace = Trajectory.model_validate(app.state.store.trace(trace_id)["data"])
    assert trace.adapter_source.payload["note"] == "PRIVATE_SOURCE_ONLY"
    assert fingerprint(trace) != fingerprint(trace.model_copy(update={"input_format": "other_log"}))
    failure, snapshot = registry.prepare_failure_trace(trace)
    assert snapshot is None
    native, events, history = to_unified(failure), to_agentdebugx(failure), to_chief(failure)
    assert len(native["messages"]) == len(events["events"]) == len(history["history"]) == 4
    assert events["events"][1]["metadata"]["span_id"] == "lookup"
    assert history["history"][2]["parent_step"] == 3
    evidence, refs, stats = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert evidence["efficiency_candidates"] == ["T1"]
    assert refs["T1"]["step"] == 1 and stats["delivery"]["reason"] == "agent_output"
    assert "PRIVATE_SOURCE_ONLY" not in str([trace.input_json(), native, events, history, evidence])


@pytest.mark.parametrize("bad_id", ["deepagent", "messages", "all", "x/y"])
def test_registry_refuses_conflicting_or_reserved_ids(installed, bad_id):
    (installed / "other_adapter.py").write_text(MODULE.replace('id="order_log"', f'id="{bad_id}"'), encoding="utf8")
    with pytest.raises(ValueError, match="格式 ID"):
        registry.registered_adapters()


def test_competing_recognizers_do_not_depend_on_discovery_order(installed):
    (installed / "other_adapter.py").write_text(MODULE.replace('id="order_log"', 'id="other_log"'), encoding="utf8")
    with pytest.raises(ValueError, match="同时匹配"):
        parse_upload(json.dumps(RECORD).encode(), "order.json", workbench=True)


def test_rejects_changed_references_and_malformed_calls(installed, monkeypatch):
    trace, = parse_upload(json.dumps(RECORD).encode(), "order.json", workbench=True)
    data = trace.model_dump()
    data["adapter_source"]["calls"][1]["steps"] = [5]
    with pytest.raises(ValidationError, match="诊断步骤"):
        Trajectory.model_validate(data)
    adapter = registry.adapter_for(trace)

    def reorder(t):
        return t.model_copy(update={"messages": t.messages[::-1]}), {"messages": []}

    monkeypatch.setattr(registry, "registered_adapters", lambda: {adapter.id: replace(adapter, prepare_failure=reorder)})
    with pytest.raises(ValueError, match="步骤顺序"):
        registry.prepare_failure_trace(trace)


def test_single_file_with_only_messages_and_no_custom_source(installed, tmp_path):
    (installed / "other_adapter.py").write_text("""
from tracelens.trajectories.registry import TrajectoryAdapter
from tracelens.trajectories.models import Message, Trajectory


def convert(row, filename):
    return [Trajectory(title=filename, task_id=filename, outcome="failed", messages=[
        Message(step=0, role="user", content=row["ask"]), Message(step=1, role="assistant", content=row["reply"])
    ])]


ADAPTER = TrajectoryAdapter(id="chat", label="Chat", matches=lambda row: "ask" in row, convert=convert)
""", encoding="utf8")
    trace, = parse_upload(b'{"ask":"q","reply":"a"}', "chat.json", workbench=True)
    app = create_app(Settings(data_dir=tmp_path))
    trace_id = app.state.store.add_trace(trace)["id"]
    assert TestClient(app).get(f"/api/traces/{trace_id}/original").content == b'{"ask":"q","reply":"a"}'
    assert trace.input_format == "chat" and trace.adapter_source.calls == []
    assert registry.diagnosis_sources(trace) == {}
    assert to_chief(trace)["history"][0]["content"] == "q"
    assert to_agentdebugx(trace)["events"][1]["output"] == "a"
    assert to_unified(trace)["messages"][1]["content"] == "a"
    evidence, refs, stats = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert not refs and not stats["tools"] and not evidence["efficiency_candidates"]


def test_specific_archive_signature_takes_precedence_over_generic_zip(installed):
    from io import BytesIO
    from zipfile import ZipFile

    (installed / "other_adapter.py").write_text("""
from io import BytesIO
from zipfile import ZipFile
import json
from .order_adapter import convert
from tracelens.trajectories.registry import TrajectoryAdapter


def parse_file(content, name, limit):
    with ZipFile(BytesIO(content)) as archive:
        if archive.getinfo("order.json").file_size > limit:
            raise ValueError("oversize")
        return convert(json.loads(archive.read("order.json")), name)


ADAPTER = TrajectoryAdapter(id="order_bundle", label="Order Bundle", extensions=(".zip",),
    matches_file=lambda raw, name: raw.startswith(b"PK") and raw.endswith(b"ORDER-BUNDLE"),
    parse_file=parse_file)
""", encoding="utf8")
    content = BytesIO()
    with ZipFile(content, "w") as archive:
        archive.comment = b"ORDER-BUNDLE"
        archive.writestr("order.json", json.dumps(RECORD))
    trace, = parse_upload(content.getvalue(), "data.zip", workbench=True)
    assert trace.input_format == "order_bundle"
    assert trace.original_file.extension == "zip" and trace.original_file.content == content.getvalue()
    with pytest.raises(ValueError, match="oversize"):
        parse_upload(content.getvalue(), "data.zip", workbench=True, expanded_archive_limit=10)


def test_stale_snapshot_cannot_override_projected_text(installed, monkeypatch):
    trace, = parse_upload(json.dumps(RECORD).encode(), "order.json", workbench=True)
    adapter = registry.adapter_for(trace)

    def stale(t):
        rows = [m.model_dump() for m in t.messages]
        rows[1]["content"] = "a different run"
        return t.model_copy(), {"version": "v1", "messages": rows}

    monkeypatch.setattr(registry, "registered_adapters", lambda: {adapter.id: replace(adapter, prepare_failure=stale)})
    with pytest.raises(ValueError, match="消息快照"):
        registry.prepare_failure_trace(trace)


def test_invalid_parent_reference_fails_before_engine_input(installed, monkeypatch):
    trace, = parse_upload(json.dumps(RECORD).encode(), "order.json", workbench=True)
    adapter = replace(registry.adapter_for(trace), diagnosis_sources=lambda _: {
        1: registry.DiagnosisSource(parent_step=4)
    })
    monkeypatch.setattr(registry, "registered_adapters", lambda: {adapter.id: adapter})
    with pytest.raises(ValueError, match="父步骤越界"):
        to_agentdebugx(trace)
