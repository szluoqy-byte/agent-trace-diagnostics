"""The effective verdict and the captured execution shape must agree before enqueueing."""

import json

import pytest

from tracelens.config import ROOT
from tracelens.storage.sqlite import Store
from tracelens.trajectories.ingest import parse_upload


def test_queue_checks_frozen_business_input_before_all_failure_runs(tmp_path):
    envelope = json.loads((ROOT / "frontend/public/templates/otel-genai-template.json").read_bytes())
    _, first, _, last = envelope["resourceSpans"][0]["scopeSpans"][0]["spans"]
    last["startTimeUnixNano"] = first["startTimeUnixNano"]
    trace, = parse_upload(json.dumps(envelope).encode(), "branches.json", workbench=True)
    assert "并发" in trace.linear_error
    trace.outcome = "failed"
    store = Store(tmp_path)
    trace_id = store.add_trace(trace)["id"]
    fields = dict(name="branches", agent="", goal="", version="", prompt_language="zh")
    with pytest.raises(ValueError, match="并发"):
        store.enqueue(trace_id, "live")
    with pytest.raises(ValueError, match="并发"):
        store.create_task(fields, trace_ids=[trace_id], config={})
    assert not store.jobs() and not store.tasks()

    # A successful run on the same capture stays valid after a library correction.
    store.fill_trace_outcome(trace_id, "succeeded")
    standalone = store.enqueue(trace_id, "live")
    store.update(standalone["id"], status="failed")
    task_id, run_id = store.create_task(fields, trace_ids=[trace_id], config={})
    job = store.run_rows(run_id)[0]["job_id"]
    store.update(job, status="completed")
    store.fill_trace_outcome(trace_id, "failed")
    repeated = store.enqueue(trace_id, "live", retry_of=standalone["id"])
    assert repeated["business_input"] == standalone["business_input"]
    with pytest.raises(ValueError, match="不同业务结果"):
        store.enqueue(trace_id, "live")
    store.update(repeated["id"], status="failed")
    regenerated = store.regenerate_attempt(job)
    assert store.job(regenerated)["business_input"]["outcome"] == "succeeded"
    store.update(regenerated, status="failed")
    retried, = store.enqueue_items(run_id, [trace_id], "retry_failed")
    assert store.job(retried)["business_input"]["outcome"] == "succeeded"
    store.update(retried, status="failed")
    rerun = store.start_run(task_id, {})
    assert store.run_business_input(rerun, trace_id)["business_input"]["outcome"] == "succeeded"


def test_prior_failed_snapshot_cannot_bypass_linear_gate_by_changing_library_verdict(tmp_path, deepagent_template):
    store = Store(tmp_path)
    trace, = parse_upload(json.dumps(dict(deepagent_template, outcome="failed")).encode(), "agent.json")
    trace_id = store.add_trace(trace)["id"]
    standalone = store.enqueue(trace_id, "live")
    store.update(standalone["id"], status="failed")
    fields = dict(name="legacy", agent="", goal="", version="", prompt_language="zh")
    task_id, run_id = store.create_task(fields, trace_ids=[trace_id], config={})
    item = store.run_rows(run_id)[0]["job_id"]
    store.update(item, status="completed")
    store.fill_trace_outcome(trace_id, "succeeded")
    # Simulate a capture whose non-linear structure was detected after the first run.
    with store.connect() as db:
        db.execute("UPDATE traces SET data=json_set(data,'$.linear_error','ambiguous') WHERE id=?", (trace_id,))
    with pytest.raises(ValueError, match="ambiguous"):
        store.enqueue(trace_id, "live", retry_of=standalone["id"])
    with pytest.raises(ValueError, match="ambiguous"):
        store.regenerate_attempt(item)
    with pytest.raises(ValueError, match="ambiguous"):
        store.start_run(task_id, {})
    store.update(item, status="failed")
    with pytest.raises(ValueError, match="ambiguous"):
        store.enqueue_items(run_id, [trace_id], "retry_failed")
    assert len(store.jobs()) == 2 and len(store.runs(task_id)) == 1
