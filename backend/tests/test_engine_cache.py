import pytest
from fastapi.testclient import TestClient

from tracelens.config import Settings
from tracelens.diagnosis.orchestrator import diagnose_trace
from tracelens.main import create_app
from tracelens.model_runtime.errors import ModelError
from tracelens.trajectories.ingest import parse_upload

from test_chief import chief_answer
from test_trace_quality import deepagent_pass
from test_trajdebug import pipeline_trace, provider


def model_reply(system, user):
    if "TRACE-S" in system:
        return {"efficiency": [], "recovery": [{
            "failure_id": "T3", "related_ids": ["T5"], "verdict": "appropriate",
            "reason": "The retry finished.", "suggestion": "",
        }]}
    return chief_answer(system, user)


async def progress(*_):
    pass


@pytest.mark.parametrize(("engine", "mode"), [("agentdebugx", "fast"), ("chief", "chief"), ("trace", "deep")])
async def test_repeat_diagnosis_always_calls_engine(tmp_path, provider, engine, mode):
    url, calls, state = provider
    state["extra_request_reply"] = model_reply
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture", api_key="test-secret", max_retries=0)
    trace = pipeline_trace()
    if engine == "trace":
        trace, = parse_upload(deepagent_pass(), "DeepAgent.json", workbench=True)
    original = await diagnose_trace(trace, settings, progress, mode=mode)
    requested = len(calls)
    assert requested > 0 and original["usage"]["requests"] == requested
    if engine == "trace":
        trace.business_analysis = "PRIVATE_BUSINESS_NOTE"
    repeated = await diagnose_trace(trace, settings, progress, mode=mode)
    assert repeated["usage"]["requests"] == requested and len(calls) == 2 * requested
    assert "PRIVATE_BUSINESS_NOTE" not in str(calls)
    assert not (tmp_path / "diagnosis/cache").exists()


async def test_unresolved_results_and_model_errors_do_not_create_entries(tmp_path, provider):
    url, calls, state = provider
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture", max_retries=0)
    trace = pipeline_trace()
    state["extra_request_reply"] = lambda system, user: chief_answer(system, user, step=999)
    unresolved = await diagnose_trace(trace, settings, progress, mode="chief")
    assert unresolved["attribution"]["critical_step"] is None and calls
    assert not (tmp_path / "diagnosis/cache").exists()

    state["fail"] = True
    with pytest.raises(ModelError):
        await diagnose_trace(trace, settings, progress, mode="chief")
    assert not (tmp_path / "diagnosis/cache").exists()


async def test_standard_reruns_both_engines(tmp_path, provider):
    url, calls, state = provider
    state["extra_request_reply"] = model_reply
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture", max_retries=0)
    trace = pipeline_trace()
    original = await diagnose_trace(trace, settings, progress, mode="standard")
    assert original["synthesis"]["status"] == "completed"
    previous = len(calls)
    repeated = await diagnose_trace(trace, settings, progress, mode="standard")
    assert repeated["usage"]["requests"] > 0
    assert repeated["engine_runs"]["chief"]["report"]["usage"]["requests"] > 0
    assert repeated["synthesis"]["status"] == "completed" and len(calls) == 2 * previous
    assert not (tmp_path / "diagnosis/cache").exists()


def test_legacy_files_ignored_and_cache_management_removed(tmp_path):
    old = tmp_path / "trajdebug/cache/old.pkl"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"legacy")
    client = TestClient(create_app(Settings(data_dir=tmp_path)))
    assert client.get("/api/cache").status_code == 404
    assert client.delete("/api/cache/trajdebug").status_code == 404
    assert old.read_bytes() == b"legacy"
