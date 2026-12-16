"""Execution facts, failure projections and result cache keys have distinct contracts."""

from pathlib import Path

import pytest

from tracelens.config import Settings
from tracelens.diagnosis import orchestrator
from tracelens.diagnosis.caching import cache_path, evidence_digest
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trajdebug.input import to_unified
from tracelens.diagnosis.engines.trajdebug.report import previous_diagnostic_step
from tracelens.diagnosis.evidence import locate_quote
from tracelens.diagnosis.review_policy import valid_review_step
from tracelens.trajectories.ingest import fingerprint, parse_upload


def template(name="otel-genai-template.json"):
    path = Path(__file__).resolve().parents[2] / "frontend/public/templates" / name
    trace, = parse_upload(path.read_bytes(), path.name, workbench=True)
    trace.outcome = "failed"
    return trace


def test_compression_and_candidate_policies_only_constrain_trajdebug():
    trace = template()
    steps = [message.model_dump() for message in trace.messages]
    native = to_unified(trace)
    assert native["messages"][2]["role"] == "tool"
    assert native["messages"][2]["compress_role"] == "compress"
    assert previous_diagnostic_step(trace, 3) == 1
    assert not valid_review_step(2, steps, "TrajDebug")
    assert valid_review_step(2, steps, "AgentDebugX")
    assert valid_review_step(2, steps, "CHIEF")
    chief = to_chief(trace)
    assert chief["history"][2]["judgable"] is False
    assert "compress_role" not in chief["history"][2]
    agent = to_agentdebugx(trace)
    assert "judgable" not in agent["events"][2]
    assert agent["framework"] == native["metadata"]["extra"]["agent_framework_description"]

    pool = {"2": {"th1": "unused detailed view", "th3": "selected short view"}}
    quote = locate_quote("selected short view", trace, preferred=2, through=3, pool=pool, focus=3)
    assert quote["view_matches"][0]["tier"] == "th3"
    assert not locate_quote("unused detailed view", trace, through=3, pool=pool, focus=3)["matched"]
    assert steps == [message.model_dump() for message in trace.messages]


async def test_non_linear_history_rejected_before_failure_fanout_but_success_uses_trace(monkeypatch):
    trace = template()
    trace.linear_error = "无法建立串行历史"
    for project in (to_unified, to_agentdebugx, to_chief):
        with pytest.raises(ValueError, match="无法建立串行历史"):
            project(trace)

    def unexpected(*args):
        pytest.fail("Unavailable failure projections must never enter preparation or cache lookup")

    async def quality(original, settings, progress):
        assert original is trace
        return {"algorithm": "TRACE-S"}

    monkeypatch.setattr(orchestrator, "prepare_failure_trace", unexpected)
    monkeypatch.setattr(orchestrator, "assess_process_quality", quality)
    settings = Settings(base_url="", model="")
    for mode in ("fast", "standard", "deep"):
        with pytest.raises(ValueError, match="无法建立串行历史"):
            await orchestrator.diagnose_trace(trace, settings, unexpected, mode=mode)
    trace.outcome = "succeeded"
    result = await orchestrator.diagnose_trace(trace, settings, unexpected, mode="deep")
    assert result["algorithm"] == "TRACE-S"


def test_same_import_distinguishes_projection_acceptance_and_citation_address_in_cache(tmp_path):
    trace = template()
    identity = fingerprint(trace)
    settings = Settings(data_dir=tmp_path, api_key="private-key")
    original = cache_path("chief", trace, settings)
    trace.annotation["gold"] = "reference answer"
    assert cache_path("chief", trace, settings) == original

    trace.outcome_deviation = "Missing business requirement"
    after_review = cache_path("chief", trace, settings)
    trace.messages[1].content = "visible excerpt"
    after_projection = cache_path("chief", trace, settings)
    trace.messages[1].evidence_fields = [{"field": "message.content", "source_start": 8, "start": 0, "end": 7}]
    after_mapping = cache_path("chief", trace, settings)
    trace.messages[1].evidence_fields[0]["source_start"] = 37
    after_offset = cache_path("chief", trace, settings)
    assert fingerprint(trace) == identity
    assert len({original, after_review, after_projection, after_mapping, after_offset}) == 5
    assert len(after_offset.stem) == 64 and int(after_offset.stem, 16)


def test_cache_uses_archive_manifest_without_copying_body():
    trace = template("gdeclaw-template.zip")
    archive = trace.gdeclaw.archive
    first = evidence_digest(trace)
    archive.content_base64 = None
    assert evidence_digest(trace) == first
    archive.sha256 = "f" * 64
    assert evidence_digest(trace) != first
