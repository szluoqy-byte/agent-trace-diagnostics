"""LLM gateway rejection must never change evidence identity or silently drop a batch."""

import asyncio
import json

import pytest

from test_improvement_grouping import advice, case, issue
from test_inspection_business import booking, proposal
from test_inspection_engine import settings
from test_trace_quality import deepagent_pass
from test_trajdebug import provider
from tracelens.diagnosis.engines.trace.runner import assess_process_quality
from tracelens.diagnosis.inspection import inspect_trace
from tracelens.trajectories.ingest import parse_upload
from tracelens.trajectories.models import Message
from tracelens.workflows.improvements.task import generate_agent_suggestions


def reject():
    return 400, {}, {"error": {"code": "context_length_exceeded", "message": "sensitive body"}}


async def test_rebuild_inspection_catalogue_after_context_rejection(tmp_path, provider):
    url, _, state = provider
    trace = booking()
    trace.messages = [trace.messages[0], *[Message(step=i, role="assistant", content="draft " * 400)
                                          for i in range(1, 71)],
                      Message(step=71, role="assistant", content="Delivered the requested tickets.")]
    attempts = []

    def gate(request):
        body = json.loads(request["messages"][-1]["content"])
        attempts.append([r["step"] for r in body["execution"]["messages"]])
        if len(attempts) == 1:
            return reject()

    def answer(system):
        if "Inspection-business" in system:
            return proposal("delivered", evidence=["E0.1", "E71.1"])
        return {"checks": [{"dimension": "authorization", "verdict": "clear", "title": "check",
                            "reason": "delivery", "evidence": ["E71.1"]}]}

    state.update(http_override=gate, extra_reply=answer)
    report = await inspect_trace(trace, settings(tmp_path, url))
    item = report["inspection"]
    assert len(attempts[0]) > len(attempts[1]) and attempts[1] == attempts[-1]
    assert item["coverage"]["critical_limited"] and item["validation"]["context_reductions"] == 1
    assert item["assessment"]["adoptable"] is False and item["assessment"]["evidence"][-1]["step"] == 71
    assert "sensitive body" not in str(report)


async def test_trace_s_isolates_unsplittable_call_and_preserves_recovery(tmp_path, provider):
    url, _, state = provider
    trace, = parse_upload(deepagent_pass(), "DeepAgent.json", workbench=True)
    attempts = []

    def gate(request):
        batch = json.loads(request["messages"][-1]["content"])
        subjects = batch["efficiency_candidates"] + list(batch["recovery_candidates"])
        attempts.append(subjects)
        if len(subjects) > 1 or subjects == ["T1"]:
            return reject()

    def answer(_, user):
        batch = json.loads(user)
        return {"efficiency": [], "recovery": [{"failure_id": key, "related_ids": refs[:1],
                "verdict": "appropriate", "reason": "retry"} for key, refs in batch["recovery_candidates"].items()]}

    async def progress(*args):
        pass

    state.update(http_override=gate, extra_request_reply=answer)
    result = await assess_process_quality(trace, settings(tmp_path, url), progress)
    quality = result['process_quality']
    assert len(attempts) > 2 and attempts.count(["T1"]) == 1
    assert quality['efficiency']['model_unassessed'] == 1
    assert quality['efficiency']['score'] is None and quality['recovery']['status'] == 'completed'


@pytest.mark.parametrize("failure", ["context", "length"])
async def test_advice_subdivision_and_resume_only_unfinished_groups(tmp_path, provider, failure):
    url, calls, state = provider
    config = settings(tmp_path, url)
    agent = {'agent': {'name': 'orders'}, 'samples': [case(i) for i in (1, 2)], 'count': 2,
             'issues': [issue(1), issue(2)]}
    seen = []
    saved = []

    def gate(request):
        ids = [g['id'] for g in json.loads(request['messages'][-1]['content'])['groups']]
        seen.append(ids)
        if failure == "context" and len(ids) > 1:
            return reject()

    def truncate(response):
        if failure == "length" and len(seen[-1]) > 1:
            response["choices"][0]["finish_reason"] = "length"

    async def persist(value):
        saved.append(json.loads(json.dumps(value)))
        if len(saved) == 1:
            raise asyncio.CancelledError()

    state.update(http_override=gate, override_response=truncate,
                 extra_request_reply=lambda *_: {"suggestions": [advice(int(g[1:])) for g in seen[-1]]})
    with pytest.raises(asyncio.CancelledError):
        await generate_agent_suggestions(agent, '', config, checkpoint=persist)
    assert saved[0]['status'] == 'partial' and saved[0]['failed_group_ids'] == ['G2']
    result = await generate_agent_suggestions(agent, '', config, prior=saved[0])
    assert seen == [['G1', 'G2'], ['G1'], ['G2']]
    assert result['status'] == 'completed' and [s['group_id'] for s in result['suggestions']] == ['G1', 'G2']


async def test_trajdebug_auth_error_has_one_transport_attempt_and_no_clean_result(tmp_path, provider):
    from test_trajdebug import pipeline_trace
    from tracelens.diagnosis.engines.trajdebug.runner import diagnose
    from tracelens.model_runtime.errors import ModelError

    url, _, state = provider
    rejected = []
    def deny(request):
        rejected.append(request)
        return 401, {}, {"error": {"message": "sensitive provider response"}}

    async def progress(*args):
        pass

    state.update(http_override=deny)
    config = settings(tmp_path, url)
    config.max_retries = 3
    config.llm_concurrency = 1
    with pytest.raises(ModelError, match="HTTP 401") as caught:
        await diagnose(pipeline_trace(), config, progress)
    assert len(rejected) == 1 and 'sensitive provider response' not in str(caught.value)


def test_unattended_full_analysis_survives_rate_limit_and_outage(tmp_path, provider):
    from fastapi.testclient import TestClient
    from test_diagnosis_engines import agentdebugx_answer
    from test_full_analysis import create, wait
    from test_raw_discovery import answer
    from test_trajdebug import pipeline_trace
    from tracelens.main import create_app
    from tracelens.trajectories.models import AgentIdentity

    url, _, state = provider
    injected = []

    def gate(request):
        system = request["messages"][0]["content"]
        if system.startswith("Inspection-") and 429 not in injected:
            injected.append(429)
            return 429, {"Retry-After": "0.1"}, {"error": {"code": "rate_limit_exceeded"}}
        if agentdebugx_answer(system) and 503 not in injected:
            injected.append(503)
            return 503, {"Retry-After": "0.1"}, {"error": {"message": "temporarily unavailable"}}

    def reply(system, user):
        if system.startswith("Inspection-business"):
            return proposal("deviation", goal="No refund without approval", actual="Refunded",
                            finding="Refund issued before approval", evidence=["E0.1", "E2.1"])
        if system.startswith("Inspection-"):
            return {"checks": [{"dimension": "authorization", "verdict": "risk", "category": "business_risk",
                                "title": "Refund", "reason": "approval missing", "evidence": ["E2.1"]}]}
        return agentdebugx_answer(system) or answer(system, user)

    state.update(http_override=gate, extra_request_reply=reply)
    config = settings(tmp_path, url, language='en')
    config.max_retries = config.concurrency = config.llm_concurrency = 1
    app = create_app(config)
    for index in (1, 2):
        trace = pipeline_trace()
        trace.agent_identity = AgentIdentity(key="ticket", name="fixture", span_id="root", field="name")
        trace.outcome = 'unknown'
        trace.title = trace.task_id = f"Refund {index}"
        trace.messages[-1].content = f"refund complete {index}"
        app.state.store.add_trace(trace)
    with TestClient(app) as client:
        path, _ = create(client, diagnosis_mode="fast")
        run = wait(client, path)
        assert run["status"] == "completed" and injected == [429, 503]
        assert all(s["status"] == "completed" and not s["failed"] for s in run["steps"])
        assert len(run["adoptions"]) == 2 and len(run["issues"]) == len(run["suggestions"]) == 1
        with app.state.store.connect() as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
