from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from tracelens.config import Settings
from tracelens.diagnosis.caching import cache_path
from tracelens.diagnosis.orchestrator import diagnose_trace
from tracelens.main import create_app
from tracelens.model_runtime.errors import ModelError
from tracelens.storage.engine_cache import cache_directory
from tracelens.trajectories.ingest import parse_upload

from test_chief import chief_answer
from test_trace_quality import TEMPLATES, deepagent_pass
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
async def test_reuse_valid_engine_result_and_regenerate_without_a_cache_hit(tmp_path, provider, engine, mode):
    url, calls, state = provider
    state["extra_request_reply"] = model_reply
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture", api_key="test-secret", max_retries=0)
    trace = pipeline_trace()
    if engine == "trace":
        trace, = parse_upload(deepagent_pass(), "DeepAgent.json", workbench=True)
    original = await diagnose_trace(trace, settings, progress, mode=mode)
    requested = len(calls)
    assert requested > 0 and original["usage"]["requests"] == requested
    entry = cache_path(engine, trace, settings)
    assert entry.is_file() and "test-secret" not in entry.read_text()

    if engine == "trace":
        assert "business_analysis" not in trace.model_dump()
        trace.business_analysis = "PRIVATE_BUSINESS_NOTE"
        assert cache_path(engine, trace, settings) == entry
    else:
        changed = trace.model_copy(update={"outcome_deviation": "Different acceptance criteria"})
        assert cache_path(engine, changed, settings) != entry

    cached = await diagnose_trace(trace, settings, progress, mode=mode)
    assert len(calls) == requested
    assert {key: cached["usage"][key] for key in ("requests", "prompt_tokens", "completion_tokens", "cache_hits")} == {
        "requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "cache_hits": 1,
    }
    assert {key: value for key, value in cached.items() if key not in {"usage", "duration_seconds"}} == {
        key: value for key, value in original.items() if key not in {"usage", "duration_seconds"}
    }

    fresh = await diagnose_trace(trace, settings, progress, mode=mode, fresh_cache=True)
    assert fresh["usage"]["requests"] > 0 and len(calls) == 2 * requested
    if engine == "trace":
        assert "PRIVATE_BUSINESS_NOTE" not in str(calls) and "PRIVATE_BUSINESS_NOTE" not in entry.read_text()
    client = TestClient(create_app(settings))
    assert client.delete(f"/api/cache/{engine}").json()["files"] == 1
    assert client.get("/api/cache").json()[engine] == {"files": 0, "size_bytes": 0}
    assert (await diagnose_trace(trace, settings, progress, mode=mode))["usage"]["requests"] > 0


def test_cache_key_isolates_configuration_and_original_span_sources(tmp_path):
    trace, = parse_upload((TEMPLATES / "otel-genai-template.json").read_bytes(), "OTel.json", workbench=True)
    settings = Settings(data_dir=tmp_path, base_url="http://localhost/v1", model="fixture", prompt_language="en")
    original = cache_path("trace", trace, settings)
    for overrides in ({"base_url": "http://other/v1"}, {"model": "other"}, {"prompt_language": "zh"},
                      {"headers": {"x-tenant": "other"}}, {"api_key": "other"}, {"stream": True},
                      {"request_parameters": {"temperature": 0.25}}, {"max_tokens": 1024}):
        assert cache_path("trace", trace, replace(settings, **overrides)) != original
    trace.otel.spans[0]["span"]["spanId"] = "0011223344556677"
    assert cache_path("trace", trace, settings) != original


async def test_unresolved_results_and_model_errors_do_not_create_entries(tmp_path, provider):
    url, calls, state = provider
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture", max_retries=0)
    trace = pipeline_trace()
    state["extra_request_reply"] = lambda system, user: chief_answer(system, user, step=999)
    unresolved = await diagnose_trace(trace, settings, progress, mode="chief")
    assert unresolved["attribution"]["critical_step"] is None and calls
    assert not cache_path("chief", trace, settings).exists()

    state["fail"] = True
    with pytest.raises(ModelError):
        await diagnose_trace(trace, settings, progress, mode="chief")
    assert not cache_path("chief", trace, settings).exists()


async def test_standard_cache_hits_reuse_same_step_explanation_without_another_request(tmp_path, provider):
    url, calls, state = provider
    state["extra_request_reply"] = model_reply
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture", max_retries=0)
    trace = pipeline_trace()
    original = await diagnose_trace(trace, settings, progress, mode="standard")
    assert original["synthesis"]["status"] == "completed"
    previous = len(calls)
    cached = await diagnose_trace(trace, settings, progress, mode="standard")
    assert cached["usage"]["cache_hits"] == 1
    assert cached["engine_runs"]["chief"]["report"]["usage"]["cache_hits"] == 1
    assert cached["synthesis"]["status"] == "completed" and len(calls) == previous
    assert cached["synthesis"]["explanation_status"] == "reused"
    for key in ("critical_step", "diagnosis", "evidence", "explanation_source"):
        assert cached["synthesis"][key] == original["synthesis"][key]


def test_clearing_one_engine_only_removes_its_files(tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    for engine in ("agentdebugx", "chief", "trace", "trajdebug"):
        path = cache_directory(tmp_path, engine)
        path.mkdir(parents=True)
        (path / "fixture").write_text(engine)
    client = TestClient(app)
    assert client.delete("/api/cache/chief").json() == {"files": 1, "size_bytes": 5}
    summary = client.get("/api/cache").json()
    assert summary["chief"]["files"] == 0
    assert {summary[engine]["files"] for engine in ("agentdebugx", "trace", "trajdebug")} == {1}
