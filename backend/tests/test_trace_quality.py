import json
from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from tracelens.config import Settings
from tracelens.diagnosis.caching import cacheable
from tracelens.diagnosis.engines.trace.assessment import Assessment, MAX_SUBJECTS, assessment_batches, validate_answer
from tracelens.diagnosis.engines.trace.evidence import MAX_EVIDENCE_BYTES, build_evidence, evidence_bytes, tool_call_budget
from tracelens.diagnosis.engines.trace.runner import assess_process_quality
from tracelens.diagnosis.orchestrator import diagnose_trace
from tracelens.main import create_app
from tracelens.trajectories.ingest import parse_upload
from tracelens.trajectories.protocols.otlp import INPUT, OUTPUT, read_attributes

from test_diagnosis_engines import agentdebugx_answer
from test_trajdebug import pipeline_trace, provider


TEMPLATES = Path("frontend/public/templates")


@pytest.mark.parametrize("total, budget", [(0, 32), (52, 32), (63, 32), (64, 64), (114, 64),
                                         (128, 128), (255, 128), (256, 256), (1021, 512)])
def test_tool_call_budget_rounds_up_to_the_first_tier_above_half(total, budget):
    assert tool_call_budget(total) == budget


@pytest.mark.parametrize("tool_step, timed, expected", [(2, False, "model_output"), (4, False, "later_tool"),
                                                       (4, True, "model_output")])
def test_portable_quality_uses_step_order_only_without_clock(tool_step, timed, expected, monkeypatch):
    from tracelens.trajectories.models import AdapterSource, CapturedCall, Message, Trajectory
    from tracelens.trajectories.registry import TrajectoryAdapter

    adapter = TrajectoryAdapter(id="portable", label="Portable")
    monkeypatch.setattr("tracelens.trajectories.registry.adapter_for", lambda trace: adapter)
    calls = [
        CapturedCall(span_id="root", kind="AGENT", title="root", steps=[5]),
        CapturedCall(span_id="early", parent_id="root", kind="LLM", title="draft", steps=[1], output="draft"),
        CapturedCall(span_id="final", parent_id="root", kind="LLM", title="answer", steps=[3], output="answer"),
        CapturedCall(span_id="tool", parent_id="root", kind="TOOL", title="lookup", steps=[tool_step],
                     input={"id": 1}, output={"error": "timeout"}),
    ]
    if timed:
        for call, end in zip(calls, (10, 2, 8, 5)):
            call.start_offset_us, call.end_offset_us = end - 1, end
    trace = Trajectory(title="Case", task_id="1", input_format="portable", outcome="succeeded",
                       messages=[Message(step=i, role="assistant", content=str(i)) for i in range(6)],
                       adapter_source=AdapterSource(calls=calls))
    evidence, refs, stats = build_evidence(trace)
    assert stats["delivery"]["reason"] == expected
    if expected == "later_tool":
        assert evidence["final_delivery"] is None and "delivery" not in refs
    else:
        assert evidence["final_delivery"]["text"] == "answer"
        assert refs["delivery"]["span_id"] == "final"
        assert evidence["recovery_candidates"] == {"T1": ["delivery"]}


def deepagent_pass():
    data = json.loads((TEMPLATES / "deepagent-template.json").read_text(encoding="utf-8"))
    agent, model = data["result"]["spans"]
    agent["span_output"] = json.dumps({"parts": [{"type": "text", "text": "商品 A 库存为 6"}]}, ensure_ascii=False)
    for index, (start, end, result) in enumerate([
        (1010000, 1020000, {"stock": 6}),
        (1020000, 1030000, {"stock": 6}),
        (1030000, 1060000, {"error": {"message": "timeout"}}),
        (1040000, 1070000, {"stock": 6}),
        (1080000, 1090000, {"stock": 6}),
    ], 1):
        data["result"]["spans"].append({
            "span_id": f"tool{index}", "parent_id": agent["span_id"], "trace_id": agent["trace_id"],
            "span_name": "inventory", "ai_span_kind": "TOOL", "start_time": start, "end_time": end,
            "span_input": {"sku": "A", "headers": {"authorization": "DO_NOT_SEND"}},
            "span_output": result,
        })
    data["result"]["totalSpans"] = len(data["result"]["spans"])
    data["outcome"] = "succeeded"
    return json.dumps(data, ensure_ascii=False).encode()


def test_evidence_keeps_span_locations_and_excludes_overlapping_actions():
    trace, = parse_upload(deepagent_pass(), "DeepAgent.json", workbench=True)
    evidence, refs, stats = build_evidence(trace)
    assert stats["tools"] == 5 and stats["errors"] == 1
    assert refs["T3"]["span_id"] == "tool3"
    assert refs["T3"]["step"] is not None
    assert evidence["recovery_candidates"]["T3"] == ["T5", "delivery"]
    assert evidence["final_delivery"]["text"] == "商品 A 库存为 6"
    assert "DO_NOT_SEND" not in str(evidence)


def test_otel_evidence_uses_captured_tool_name_and_delivery():
    raw = (TEMPLATES / "otel-genai-template.json").read_bytes()
    trace, = parse_upload(raw, "OTel.json", workbench=True)
    evidence, refs, stats = build_evidence(trace)
    assert stats["tools"] == 1 and stats["errors"] == 0
    assert list(evidence["tool_calls"]) == ["T1"]
    assert evidence["tool_calls"]["T1"]["tool"] != "execute_tool"
    assert refs["T1"]["step"] is not None
    assert evidence["final_delivery"]["text"]
    assert evidence["efficiency_candidates"] == ["T1"]
    assert stats["delivery"]["reason"] == "model_output" and stats["delivery"]["evidence"]["step"] == 3


def test_otel_does_not_reuse_previous_answer_after_new_user_message():
    envelope = json.loads((TEMPLATES / "otel-genai-template.json").read_bytes())
    spans = envelope["resourceSpans"][0]["scopeSpans"][0]["spans"]
    model = json.loads(json.dumps(spans[-1]))
    end = int(model["endTimeUnixNano"])
    model.update(spanId="0000000000000004", startTimeUnixNano=str(end + 100), endTimeUnixNano=str(end + 200))
    attrs = read_attributes(model["attributes"])
    messages = [*attrs[INPUT], *attrs[OUTPUT], {"role": "user", "content": "Another order"}]
    model["attributes"] = [attr for attr in model["attributes"] if attr["key"] not in {INPUT, OUTPUT}]
    model["attributes"].append({"key": INPUT, "value": {"stringValue": json.dumps(messages)}})
    spans.append(model)
    trace, = parse_upload(json.dumps(envelope).encode(), "OTel.json", workbench=True)
    evidence, _, stats = build_evidence(trace)
    assert evidence["final_delivery"] is None and stats["delivery"]["reason"] == "empty"
    assert stats["delivery"]["evidence"]["span_id"] == model["spanId"]


def long_deepagent_trace(*, errors, include_delivery=True, tool_count=52):
    raw = json.loads(deepagent_pass())
    agent, model, example, *_ = raw["result"]["spans"]
    agent["end_time"] = 1200000 + tool_count * 10000
    agent["span_output"] = "商品 A 库存为 6" if include_delivery else None
    raw["result"]["spans"] = [agent, model]
    for number in range(1, tool_count + 1):
        start = 1100000 + number * 10000
        raw["result"]["spans"].append({
            **example, "span_id": f"tool{number}", "start_time": start, "end_time": start + 3000,
            "span_input": None if number <= 32 else {"sku": "A"},
            "span_output": {"error": "timeout"} if number in errors else {"stock": 6},
        })
    raw["result"]["totalSpans"] = len(raw["result"]["spans"])
    trace, = parse_upload(json.dumps(raw).encode(), "long.json", workbench=True)
    return trace


def test_long_trace_uses_complete_calls_after_the_first_32_and_finds_late_errors():
    errors = {34, 38, 41, 44, 49, 52}
    evidence, refs, stats = build_evidence(long_deepagent_trace(errors=errors))
    assert stats["tools"] == 52 and stats["errors"] == 6
    assert len(evidence["tool_calls"]) == 32 and len(evidence["efficiency_candidates"]) == 20
    assert evidence["final_delivery"]["text"] == "商品 A 库存为 6"
    assert set(evidence["recovery_candidates"]) == {f"T{number}" for number in errors}
    assert evidence["recovery_candidates"]["T52"] == ["delivery"]
    assert refs["T52"]["span_id"] == "tool52"
    assert stats["efficiency_coverage"] == {
        "missing_arguments": 32, "missing_result": 0, "partial_payload": 0,
        "inspected_calls": 52, "truncated_payload": 0, "unavailable_payload": 0,
        "delivery": "available", "complete_calls": 20, "outside_budget": 0,
    }


def test_full_long_payloads_get_separate_batches_instead_of_becoming_excerpts():
    trace = long_deepagent_trace(errors=set(), tool_count=2)
    for span in trace.deepagent.spans[2:]:
        span["span_input"] = {"sku": "a" * 1700}
        span["span_output"] = {"result": "b" * 11000 + "完整正文末尾"}
    evidence, _, _ = build_evidence(trace)
    batches = list(assessment_batches(evidence))
    assert [batch["efficiency_candidates"] for batch in batches] == [["T1"], ["T2"]]
    for batch in batches:
        key, = batch["efficiency_candidates"]
        row = batch["tool_calls"][key]
        assert not row["content_truncated"] and "完整正文末尾" in row["result"]
        assert evidence_bytes(batch) <= MAX_EVIDENCE_BYTES


async def test_missing_final_delivery_explains_zero_efficiency_despite_available_tool_evidence(tmp_path):
    trace = long_deepagent_trace(errors=set(), include_delivery=False)

    async def progress(*_):
        pass

    report = await assess_process_quality(trace, Settings(data_dir=tmp_path), progress)
    efficiency = report["process_quality"]["efficiency"]
    assert report["usage"] == {"requests": 0}
    assert efficiency["assessed_calls"] == 0 and efficiency["tool_calls"] == 52
    assert efficiency["coverage"]["delivery"] == "missing"
    assert efficiency["coverage"]["complete_calls"] == 20


async def test_file_delivery_makes_19_complete_calls_eligible(tmp_path, provider):
    url, calls, state = provider
    state["extra_reply"] = lambda prompt: {"efficiency": [], "recovery": []} if "TRACE-S" in prompt else None
    trace = long_deepagent_trace(errors=set(), include_delivery=False)
    trace.deepagent.spans[0]["span_output"] = {"content": {"_trajectory_blob_ref": {"key": "deliverable"}}}
    for index, span in enumerate(trace.deepagent.spans[2:]):
        span["span_input"] = {"sku": "A"}
        if index < 33:
            span["span_output"] = {"payload": "x" * MAX_EVIDENCE_BYTES}

    async def progress(*_):
        pass

    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture")
    before = await assess_process_quality(trace, settings, progress)
    efficiency_before = before["process_quality"]["efficiency"]
    assert efficiency_before["assessed_calls"] == 0 and not calls
    assert efficiency_before["delivery"]["reason"] == "external_reference"
    trace.deepagent.spans[0]["span_output"] = {"parts": [
        {"type": "text", "text": "Preparing the report"},
        {"type": "tool_call", "name": "create_report", "arguments": {"_trajectory_blob_ref": {"key": "old-input"}}},
        {"type": "file", "file": {"name": "report.csv", "file_id": "file-1", "headers": {"authorization": "SECRET"}}},
    ]}
    after = await assess_process_quality(trace, settings, progress)
    efficiency = after["process_quality"]["efficiency"]
    assert efficiency["status"] == "partial" and efficiency["assessed_calls"] == 19 and efficiency["tool_calls"] == 52
    assert efficiency["delivery"]["reason"] == "agent_output" and efficiency["delivery"]["evidence"]["call_number"] == 1
    assert len(calls) == 4
    for request in calls:
        text = request["request"]["messages"][-1]["content"]
        captured = json.loads(text)["final_delivery"]["text"]
        assert "report.csv" in captured and "Preparing" not in captured and "old-input" not in captured and "SECRET" not in text


async def test_excluded_errors_keep_individual_source_links_and_stay_out_of_assessed_count(tmp_path, monkeypatch):
    from tracelens.diagnosis.engines.trace import runner
    from tracelens.diagnosis.reporting import quality_markdown

    async def assess(evidence, references, *_):
        return Assessment(assessed_calls=set(evidence["efficiency_candidates"]), recovery={
            key: {"verdict": "appropriate", "reason": "Retried successfully", "suggestion": "",
                  "evidence": [references[key], references["delivery"]]}
            for key in evidence["recovery_candidates"]
        })

    async def progress(*_):
        pass

    monkeypatch.setattr(runner, "assess", assess)
    trace = long_deepagent_trace(errors=set(range(1, 36)))
    settings = Settings(data_dir=tmp_path, base_url="http://127.0.0.1:9/v1", model="fixture")
    report = await assess_process_quality(trace, settings, progress)
    recovery = report["process_quality"]["recovery"]
    assert recovery["status"] == "partial" and recovery["assessed_errors"] == 32 and recovery["error_calls"] == 35
    excluded = [item for item in recovery["assessments"] if item["verdict"] == "not_assessed"]
    assert [item["evidence"][0]["span_id"] for item in excluded] == ["tool33", "tool34", "tool35"]
    markdown = quality_markdown({"title": trace.title}, report)
    assert "未纳入评估 3 次" in markdown and "tool35" in markdown


async def test_long_trace_repairs_only_bad_subjects_and_reports_verified_results(tmp_path, provider, monkeypatch):
    from tracelens.diagnosis.engines.trace import assessment

    url, calls, state = provider
    trace = long_deepagent_trace(errors=set(range(1, 25)), tool_count=1019)
    for span in trace.deepagent.spans[2:]:
        span["span_input"] = {"sku": "A", "context": "a" * 444}
        span["span_output"] = {"error" if "error" in span["span_output"] else "stock": "b" * 834}
    evidence, _, _ = build_evidence(trace)
    assert len(trace.messages) == 1021 and len(json.dumps(evidence).encode()) > 48000
    events = []
    monkeypatch.setattr(assessment, "log_event", lambda event, **fields: events.append((event, fields)))

    def reply(system, user):
        batch = json.loads(user)
        recovery = batch["recovery_candidates"]
        assert len(batch["efficiency_candidates"]) + len(recovery) <= MAX_SUBJECTS
        assert len(user.encode()) <= MAX_EVIDENCE_BYTES
        assert not (batch["efficiency_candidates"] and recovery)
        assessments = [{"failure_id": key, "related_ids": refs[:1], "verdict": "appropriate", "reason": "重试成功"}
                       for key, refs in recovery.items() if key != "T1"]
        for item in assessments:
            if item["failure_id"] == "T2" and "上一次输出" not in system:
                item["related_ids"] = ["T1019"]
        return {"efficiency": [], "recovery": assessments}

    async def progress(*_):
        pass

    state["extra_request_reply"] = reply
    report = await assess_process_quality(trace, Settings(data_dir=tmp_path, base_url=url, model="fixture",
                                                          prompt_language="zh"), progress)
    requests = [call["request"]["messages"] for call in calls]
    repairs = [json.loads(user["content"]) for system, user in requests if "上一次输出" in system["content"]]
    assert len(repairs) == 1 and set(repairs[0]["recovery_candidates"]) == {"T1", "T2"}
    assert {fields["error_code"] for event, fields in events if event == "model.response_rejected"} == {
        "invalid_evidence", "missing_recovery",
    }
    recovery = report["process_quality"]["recovery"]
    assert (recovery["status"], recovery["assessed_errors"], recovery["score"], recovery["model_unassessed"]) == ("partial", 23, None, 1)
    unassessed, = [row for row in recovery["assessments"] if row["verdict"] == "not_assessed"]
    assert unassessed["evidence"][0]["span_id"] == "tool1"
    assert report["process_quality"]["efficiency"]["assessed_calls"] == 512
    assert report["usage"]["requests"] == len(calls) and not cacheable(report, "trace", trace)


async def test_malformed_output_after_retry_preserves_no_unsupported_result(tmp_path, provider):
    from tracelens.model_runtime.errors import ModelError

    url, calls, state = provider
    state["extra_reply"] = lambda _: '{"efficiency": ['
    trace, = parse_upload(deepagent_pass(), "pass.json", workbench=True)

    async def progress(*_):
        pass

    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture")
    with pytest.raises(ModelError, match="证据引用") as failed:
        await assess_process_quality(trace, settings, progress)
    assert failed.value.usage["requests"] == len(calls) == 3
    batches = [json.loads(call["request"]["messages"][1]["content"]) for call in calls]
    assert [len(batch["efficiency_candidates"]) + len(batch["recovery_candidates"]) for batch in batches] == [6, 3, 3]


@pytest.mark.parametrize("content,code", [
    ('说明\n```json\n{"efficiency":[],"recovery":[]}\n```', "invalid_json"),
    ('```json\n{}\n```\n```json\n{}\n```', "invalid_json"),
    ('```json\n{"efficiency":[{"invocation_id":"T1","related_ids":["T2"],"reason":"重复","suggestion":"合并"}]}\n```',
     "invalid_evidence"),
])
def test_fenced_trace_output_requires_one_complete_object_and_grounded_references(content, code):
    batch = {"tool_calls": {"T1": {}}, "final_delivery": None,
             "efficiency_candidates": ["T1"], "recovery_candidates": {}}
    result, issues = validate_answer(content, batch, {"T1": {}})
    assert issues == {code: 1} and not result.assessed_calls


async def test_otel_pass_reports_no_recorded_exception_without_scoring_recovery(tmp_path, provider):
    url, calls, state = provider
    state["extra_reply"] = lambda prompt: {"efficiency": [], "recovery": []} if "TRACE-S" in prompt else None
    trace, = parse_upload((TEMPLATES / "otel-genai-template.json").read_bytes(), "OTel.json", workbench=True)
    trace.outcome = "succeeded"

    async def progress(*_):
        pass

    report = await diagnose_trace(trace, Settings(data_dir=tmp_path, base_url=url, model="fixture"), progress, mode="standard")
    assert len(calls) == report["usage"]["requests"] == 1
    assert calls[0]["request"]["stream"] is False
    assert report["process_quality"]["efficiency"]["score"] == 1.0
    assert report["process_quality"]["recovery"] == {
        "status": "not_applicable", "error_calls": 0, "assessed_errors": 0, "score": None, "assessments": [],
    }


async def test_pass_with_missing_spans_does_not_invent_quality_findings(tmp_path):
    trace = pipeline_trace()
    trace.outcome = "succeeded"

    async def progress(*_):
        pass

    report = await diagnose_trace(trace, Settings(data_dir=tmp_path), progress, mode="deep")
    assert report["algorithm"] == "TRACE-S" and report["usage"] == {"requests": 0}
    assert report["process_quality"]["efficiency"]["status"] == "insufficient"
    assert report["process_quality"]["recovery"]["status"] == "insufficient"
    trace.outcome = "failed"
    with pytest.raises(ValueError, match="仅适用于业务成功"):
        await assess_process_quality(trace, Settings(data_dir=tmp_path), progress)


@pytest.mark.parametrize("language", ["zh", "en"])
def test_mixed_task_runs_trace_only_for_pass_and_exports_grounded_result(tmp_path, provider, language):
    url, calls, state = provider
    response_attempts = []

    def reply(system, user):
        if "TRACE-S" not in system:
            return agentdebugx_answer(system)
        evidence = json.loads(user)
        assert evidence["recovery_candidates"]["T3"] == ["T5", "delivery"]
        assert "DO_NOT_SEND" not in user
        response_attempts.append(system)
        if len(response_attempts) == 2:
            assert not evidence["efficiency_candidates"]
        return {
            "efficiency": ([{"invocation_id": "T2", "related_ids": ["T1"], "reason": "Repeated lookup",
                             "suggestion": "Reuse the result"}] if "T2" in evidence["efficiency_candidates"] else []),
            "recovery": [{"failure_id": "T3", "related_ids": ["T4" if len(response_attempts) == 1 else "T5"],
                          "verdict": "appropriate", "reason": "Retried the timed out request", "suggestion": ""}],
        }

    state.update(extra_request_reply=reply, critical_step=1)
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture", max_retries=0)
    app = create_app(settings)
    store = app.state.store
    connection_id = store.model_connections.add(
        name="TRACE-S test", base_url=url, model="fixture", api_key="test",
        headers={"X-Trace-Tenant": "qa"}, request_parameters={"temperature": 0.2},
    )
    failed_id = store.add_trace(pipeline_trace())["id"]
    with TestClient(app) as client:
        imported = client.post("/api/import", files={"files": ("DeepAgent.json", deepagent_pass(), "application/json")})
        assert imported.status_code == 200, imported.text
        passed_id, = imported.json()["trace_ids"]
        response = client.post("/api/tasks", json={
            "name": "Mixed outcomes", "trace_ids": [failed_id, passed_id], "start": True,
            "diagnosis_mode": "fast", "prompt_language": language, "model_connection_id": connection_id,
        })
        assert response.status_code == 200, response.text
        task = response.json()
        deadline = monotonic() + 18
        while monotonic() < deadline:
            rows = {row["id"]: row for row in store.run_rows(task["run_id"])}
            if len(rows) == 2 and all(row["diagnosis"] in {"completed", "failed"} for row in rows.values()):
                break
            sleep(0.05)
        assert rows[passed_id]["diagnosis"] == "completed", rows[passed_id]["error"]
        assert rows[failed_id]["diagnosis"] == "completed", rows[failed_id]["error"]
        assert rows[failed_id]["algorithm"] == "AgentDebugX"
        passed = rows[passed_id]
        assert passed["algorithm"] == "TRACE-S" and passed["review_status"] == "not_applicable"
        job_path = f"/api/jobs/{passed['job_id']}"
        job = client.get(job_path).json()
        assert job["review_status"] == "not_applicable" and job["feedback"] is None
        report = job["result"]
        assert report["provenance"]["prompt_profile"] == f"trace-s-{language}-v3"
        assert "attribution" not in report
        assert report["usage"] == {"requests": 2, "prompt_tokens": 20, "completion_tokens": 10}
        quality = report["process_quality"]
        assert quality["efficiency"]["score"] == 0.8
        assert quality["recovery"]["score"] == 1.0
        assert quality["efficiency"]["findings"][0]["evidence"][0]["span_id"] == "tool2"
        assert [ref["span_id"] for ref in quality["recovery"]["assessments"][0]["evidence"]] == ["tool3", "tool5"]
        markdown = client.get(job_path + "/export?format=md")
        assert markdown.status_code == 200 and all(label in markdown.text for label in ("TRACE-S", "执行效率", "异常恢复", "tool5"))
        assert client.get(job_path + "/export").json()["job"]["result"]["algorithm"] == "TRACE-S"
        assert client.post(job_path + "/reviews", json={
            "decision": "confirmed", "category": "", "summary": "checked", "critical_step": None,
        }).status_code == 409
        scope = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}"
        excluded = client.get(scope + "/traces?review=not_applicable").json()["items"]
        assert [row["id"] for row in excluded] == [passed_id]

    assert len(response_attempts) == 2
    assert all(("你负责" in text) == (language == "zh") for text in response_attempts)
    assert "上一次输出" in response_attempts[1] or "previous response failed" in response_attempts[1]
    quality_calls = [call for call in calls if "TRACE-S" in call["request"]["messages"][0]["content"]]
    assert all(call["headers"]["x-trace-tenant"] == "qa" for call in quality_calls)
    assert all(call["request"]["temperature"] == 0.2 for call in quality_calls)
