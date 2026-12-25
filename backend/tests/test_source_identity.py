"""Source-addressed imports and upgrades from verdict-dependent import hashes."""

from copy import deepcopy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_gdeclaw_archive import packed
from tracelens.config import Settings
from tracelens.main import create_app
from tracelens.storage.sqlite import Store
from tracelens.trajectories.identity import legacy_fingerprint, source_ref
from tracelens.trajectories.ingest import fingerprint, parse_upload
from tracelens.trajectories.models import AdapterSource, CapturedCall, Message, Trajectory


TEMPLATES = Path(__file__).parents[2] / "frontend" / "public" / "templates"


def parse(payload, name="sample.json"):
    trace, = parse_upload(json.dumps(payload).encode(), name, workbench=True)
    return trace


@pytest.mark.parametrize("kind", ["deepagent", "otel-genai"])
def test_source_hash_tracks_raw_parameters_and_clock_not_projection(kind, tmp_path):
    data = json.loads((TEMPLATES / f"{kind}-template.json").read_bytes())
    trace = parse(data)
    other = parse(data, "renamed.json")
    other.title = "other"
    other.outcome, other.outcome_deviation = "failed", "different acceptance"
    other.messages[0].content = "different projection"
    other.agent_framework_description = "new algorithm"
    if other.otel:
        other.otel.adapter_version = "new adapter"
        other.otel.spans[0]["location"] = "document[8]"
        other.otel.warnings.append("changed diagnostics")
    else:
        other.deepagent.spans.reverse()
        other.deepagent.export_metadata["outcome"] = "failed"
    assert fingerprint(trace) == fingerprint(other)
    assert source_ref(trace) == source_ref(other.model_dump()) == "artifact://sha256/" + fingerprint(trace)

    if kind == "deepagent":
        raw = data["result"]["spans"][1]
        raw["span_input"] = json.dumps({**json.loads(raw["span_input"]), "seed": 42})
        parameter = parse(data)
        raw["end_time"] += 1
    else:
        raw = data["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        raw["attributes"].append({"key": "gen_ai.request.temperature", "value": {"doubleValue": 0.12}})
        parameter = parse(data)
        raw["endTimeUnixNano"] = str(int(raw["endTimeUnixNano"]) + 1)
    clock = parse(data)
    assert trace.messages == parameter.messages == clock.messages
    assert len({fingerprint(t) for t in [trace, parameter, clock]}) == 3
    store = Store(tmp_path)
    ids = store.import_traces([trace, other, parameter, clock])["trace_ids"]
    assert ids[0] == ids[1] and len(set(ids)) == 3
    assert store.trace(ids[0])["data"]["outcome"] == "failed"


def test_member_and_session_address_share_one_archive(tmp_path):
    events = b'{"type":"session.header","seq":0,"root_session_id":"same"}\n{"type":"trace.started","seq":1}\n'
    raw = packed([("a/events.jsonl", events * 2), ("b/events.jsonl", events)])
    traces = parse_upload(raw, "run.zip", workbench=True)
    assert len({source_ref(trace) for trace in traces}) == 3
    store = Store(tmp_path)
    ids = store.import_traces(traces)["trace_ids"]
    assert len(set(ids)) == 3
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM gdeclaw_archives").fetchone()[0] == 1
    for trace, trace_id in zip(traces, ids, strict=True):
        assert source_ref(trace) == source_ref(store.trace(trace_id)["data"])
    assert Store(tmp_path).import_traces(parse_upload(raw, "renamed.zip"))["trace_ids"] == ids
    store.delete_trace(ids[0])
    assert store.add_trace(traces[0])["id"] not in ids


def test_portable_metadata_alone_cannot_collapse_unrelated_runs():
    trace = Trajectory(title="Example", task_id="run", input_format="custom_agent",
                       messages=[Message(step=0, role="user", content="question")],
                       adapter_source=AdapterSource(payload={"exporter": "constant"}))
    other = trace.model_copy(deep=True)
    other.messages[0].content = "different"
    assert fingerprint(trace) != fingerprint(other)
    assert fingerprint(trace) != fingerprint(trace.model_copy(update={"task_id": "another"}))
    trace.adapter_source.calls = [CapturedCall(span_id="a", title="agent", kind="AGENT", steps=[0], input="question")]
    assert source_ref(trace) == source_ref(trace.model_dump())
    digest = fingerprint(trace)
    trace.messages[0].content = "new projection"
    assert fingerprint(trace) == digest
    trace.adapter_source.calls[0].input = "different"
    assert fingerprint(trace) != digest


@pytest.mark.parametrize("kind", ["deepagent", "otel-genai"])
def test_old_alias_cannot_restore_unrelated_capture_or_rewrite_a_job(kind, tmp_path):
    payload = json.loads((TEMPLATES / f"{kind}-template.json").read_bytes())
    trace = parse(payload)
    if kind == "deepagent":
        payload["result"]["spans"][1]["start_time"] += 1
    else:
        raw = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        raw["startTimeUnixNano"] = str(int(raw["startTimeUnixNano"]) + 1)
    different = parse(payload)
    alias = legacy_fingerprint(trace)
    assert alias == legacy_fingerprint(different) and fingerprint(trace) != fingerprint(different)
    corrected = trace.model_copy(update={"outcome": "failed", "outcome_deviation": "original review"})
    saved_hash = legacy_fingerprint(corrected)
    store = Store(tmp_path)
    with store.connect() as db:
        db.execute("DROP TABLE trace_sources")
        db.execute("INSERT INTO traces VALUES (?,?,?,?,?)",
                   ("old", saved_hash, trace.title, corrected.model_dump_json(), "2025-01-01"))
        db.execute("INSERT INTO trace_import_aliases VALUES (?,?)", (alias, "old"))
    job = store.enqueue("old", "live")
    store.update(job["id"], status="completed", result={"input_snapshot": {"messages": [{"content": "original"}]}})
    frozen = store.job(job["id"])

    upgraded = Store(tmp_path)
    assert upgraded.add_trace(trace)["id"] == "old"
    new_id = upgraded.add_trace(different)["id"]
    assert new_id != "old"
    upgraded.fill_trace_outcome("old", "succeeded")
    reloaded = Store(tmp_path)
    assert reloaded.trace("old")["hash"] == saved_hash
    assert reloaded.trace("old")["data"]["outcome"] == "succeeded"
    assert reloaded.job(job["id"]) == frozen
    assert reloaded.import_traces([corrected, different]) == {
        "trace_ids": ["old", new_id], "outcome_conflicts": ["old"],
    }


def test_old_identical_sources_with_distinct_histories_are_preserved(tmp_path, deepagent_template):
    trace = parse(deepagent_template)
    store = Store(tmp_path)
    with store.connect() as db:
        for verdict in ("failed", "succeeded"):
            item = trace.model_copy(update={"outcome": verdict})
            db.execute("INSERT INTO traces VALUES (?,?,?,?,?)",
                       (verdict, legacy_fingerprint(item), item.title, item.model_dump_json(), "2025-01-01"))
    upgraded = Store(tmp_path)
    for verdict in ("failed", "succeeded"):
        assert upgraded.add_trace(trace.model_copy(update={"outcome": verdict}))["id"] == verdict
    assert len(upgraded.traces()) == 2


def test_import_and_task_creation_respect_existing_verdict(tmp_path, deepagent_template):
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    store = app.state.store
    files = {"files": ("upload.json", json.dumps(deepagent_template))}
    first_id, = client.post("/api/import", files=files).json()["trace_ids"]
    original_hash = store.trace(first_id)["hash"]
    assert client.post("/api/import", files=files, data={"outcome": "failed"}).json() == {"trace_ids": [first_id]}
    assert store.trace(first_id)["data"]["outcome"] == "failed"
    conflicting = client.post("/api/import", files=files, data={"outcome": "succeeded"})
    assert conflicting.json() == {"trace_ids": [first_id], "outcome_conflicts": [first_id]}
    assert store.trace(first_id)["hash"] == original_hash

    different = deepcopy(deepagent_template)
    different["result"]["spans"][0]["start_time"] -= 1
    files = [("files", ("new.json", json.dumps(different))), ("files", files["files"])]
    preview = client.post("/api/import/preview", files=files).json()
    assert preview["duplicates"] == 0
    task = client.post("/api/tasks", json={"name": "Conflict", "preview_id": preview["id"], "unknown_outcome": "succeeded"})
    assert task.status_code == 409 and "业务结果" in task.json()["detail"]
    assert len(store.traces()) == 1 and store.trace(first_id)["data"]["outcome"] == "failed"
    assert not store.tasks()


def test_preview_rejects_opposite_labels_without_silently_picking_first(tmp_path, deepagent_template):
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    files = [("files", (outcome + ".json", json.dumps(dict(deepagent_template, outcome=outcome))))
             for outcome in ("failed", "succeeded")]
    preview = client.post("/api/import/preview", files=files).json()
    assert preview["duplicates"] == 1
    task = client.post("/api/tasks", json={"name": "Conflict", "preview_id": preview["id"]})
    assert task.status_code == 409 and "业务结果" in task.json()["detail"]
    assert not app.state.store.traces()


def test_missing_deepagent_source_can_be_restored_after_a_verdict_edit(tmp_path, deepagent_template):
    store = Store(tmp_path)
    trace = parse(deepagent_template)
    legacy = store.add_trace(trace.model_copy(update={"deepagent": None}))
    store.fill_trace_outcome(legacy["id"], "succeeded")
    assert Store(tmp_path).import_traces([trace]) == {"trace_ids": [legacy["id"]]}
    saved = store.trace(legacy["id"])["data"]
    assert saved["outcome"] == "succeeded" and saved["business_revision"] == 1
    assert saved["deepagent"]["spans"] == trace.deepagent.spans
    # Once the capture is restored, the old alias must not consume a different raw import.
    deepagent_template["result"]["spans"][0]["end_time"] += 1
    assert store.add_trace(parse(deepagent_template))["id"] != legacy["id"]


@pytest.mark.parametrize(("template", "format_id"), [
    ("deepagent-template.json", "deepagent"),
    ("gdeclaw-template.zip", "gdeclaw"),
    ("otel-genai-template.json", "otel_genai"),
])
def test_legacy_format_is_consistent_in_library_and_task_queries(tmp_path, template, format_id):
    store = Store(tmp_path)
    trace, = parse_upload((TEMPLATES / template).read_bytes(), template, workbench=True)
    trace.outcome = "failed"
    trace_id = store.add_trace(trace)["id"]
    with store.connect() as db:
        db.execute("UPDATE traces SET data=json_remove(data, '$.input_format') WHERE id=?", (trace_id,))
    saved = Trajectory.model_validate(store.trace(trace_id)["data"])
    assert saved.format_id == format_id and fingerprint(saved) == fingerprint(trace)
    assert store.trace_library(1, 10, "", "all", "all", format_id)["total"] == 1
    assert store.trace_library(1, 10, "", "all", "all", "messages")["total"] == 0
    fields = dict(name="legacy", agent="", version="", goal="", prompt_language="en")
    _, run_id = store.create_task(fields, trace_ids=[trace_id], config={})
    assert store.run_rows(run_id)[0]["input_format"] == format_id
