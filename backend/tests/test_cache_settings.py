import shutil
import pytest
from fastapi.testclient import TestClient

from tracelens.config import Settings
from tracelens.diagnosis.engines.trajdebug.runner import diagnose
from tracelens.main import create_app
from tracelens.trajectories.models import Message, Trajectory

from test_trajdebug import pipeline_trace, provider


CACHE_API = "/api/cache/trajdebug"


def seed_cache(data_dir, content=b"cached model output"):
    path = data_dir / "trajdebug" / "cache" / "example" / "stage_a.pkl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def trace_job(store, *, outcome="failed", mode="deep"):
    trace = Trajectory(title="轨迹", task_id="case", outcome=outcome,
                       messages=[Message(step=0, role="user", content="任务")])
    trace_id = store.add_trace(trace)["id"]
    return store.enqueue(trace_id, "live", config={"diagnosis_mode": mode})


@pytest.mark.parametrize(("outcome", "mode", "blocks_clear"), [
    ("failed", "deep", True), ("failed", "fast", False), ("succeeded", "deep", False),
])
def test_clear_only_blocks_running_diagnoses_using_trajdebug(tmp_path, outcome, mode, blocks_clear):
    cache = seed_cache(tmp_path)
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    trace_job(app.state.store, outcome=outcome, mode=mode)
    assert app.state.store.claim() is not None

    response = client.delete(CACHE_API)
    assert response.status_code == (409 if blocks_clear else 200)
    assert cache.exists() == blocks_clear


def test_running_official_feedback_blocks_clear_until_finished(tmp_path):
    cache = seed_cache(tmp_path)
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    store = app.state.store
    job = trace_job(store, mode="trajdebug")
    store.update(job["id"], status="completed", result={"algorithm": "TrajDebug"})
    feedback = store.enqueue_feedback(job["id"])
    store.claim_feedback()

    assert client.delete(CACHE_API).status_code == 409
    assert cache.is_file()
    store.update_feedback(feedback["id"], status="completed", result={"official_report": {}})
    assert client.delete(CACHE_API).status_code == 200
    assert store.latest_feedback(job["id"])["status"] == "completed"


def test_clear_can_retry_detached_cache_after_filesystem_error(tmp_path, monkeypatch):
    seed_cache(tmp_path, b"before")
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    original = shutil.rmtree

    def fail_once(path):
        monkeypatch.setattr(shutil, "rmtree", original)
        raise PermissionError("fixture")

    monkeypatch.setattr(shutil, "rmtree", fail_once)
    assert client.delete(CACHE_API).status_code == 500
    assert not (tmp_path / "trajdebug" / "cache").exists()
    assert client.get(CACHE_API).json() == {"files": 1, "size_bytes": 6}
    seed_cache(tmp_path, b"new")
    assert client.delete(CACHE_API).json() == {"files": 2, "size_bytes": 9}
    assert client.get(CACHE_API).json() == client.delete(CACHE_API).json() == {"files": 0, "size_bytes": 0}


async def test_clear_preserves_stage_artifacts_and_next_run_calls_model(tmp_path, provider):
    url, calls, state = provider
    state["critical_step"] = 1
    settings = Settings(data_dir=tmp_path, base_url=url, model="fixture", max_retries=0)
    client = TestClient(create_app(settings))

    async def progress(*_):
        pass

    trace = pipeline_trace()
    report = await diagnose(trace, settings, progress)
    before = len(calls)
    warm = await diagnose(trace, settings, progress)
    assert warm["usage"]["cache_hits"] > 0 and len(calls) == before
    usage = client.get(CACHE_API).json()
    assert usage["files"] > 0 and usage["size_bytes"] > 0
    output = tmp_path / "trajdebug" / "runs" / report["provenance"]["run_id"] / "input_final.json"
    preserved = output.read_bytes()
    assert client.delete(CACHE_API).json() == usage
    assert client.get(CACHE_API).json() == {"files": 0, "size_bytes": 0}
    assert output.read_bytes() == preserved

    cold = await diagnose(trace, settings, progress)
    assert cold["usage"]["requests"] > 0 and len(calls) > before
