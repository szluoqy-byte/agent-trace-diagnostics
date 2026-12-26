"""Reuse successfully validated results from the platform-managed engines."""

import hashlib
import json
from time import monotonic

from tracelens.diagnosis.engines.agentdebugx import AGENTDEBUGX_COMMIT
from tracelens.diagnosis.engines.agentdebugx.prompts import prompt_profile as agentdebugx_profile
from tracelens.diagnosis.engines.chief import CHIEF_COMMIT
from tracelens.diagnosis.engines.chief.prompts import prompt_profile as chief_profile
from tracelens.trajectories.models import Trajectory
from tracelens.trajectories.registry import adapter_for
from tracelens.diagnosis.engines.trace.runner import ENGINE_VERSION as TRACE_VERSION
from tracelens.model_runtime.prompt_language import normalize_prompt_language
from tracelens.observability import log_event, log_exception
from tracelens.storage.engine_cache import CACHE_LABELS, cache_directory, read_engine_report, write_engine_report


# Bump when a platform input adapter or report projection changes compatibility.
CACHE_VERSION = 2
ENGINE_IDENTITIES = {
    "agentdebugx": ("AgentDebugX", AGENTDEBUGX_COMMIT, agentdebugx_profile),
    "chief": ("CHIEF", CHIEF_COMMIT, chief_profile),
    "trace": ("TRACE-S", TRACE_VERSION, normalize_prompt_language),
}
MODEL_FIELDS = ("base_url", "model", "prompt_language", "api_key", "headers", "request_parameters", "max_tokens",
                "llm_concurrency", "timeout", "max_retries")


def evidence_digest(trace: Trajectory) -> str:
    """Hash the prepared run and evidence addresses, independently of import deduplication."""
    # Keep outcome_deviation for failure engines. TRACE-S never consumes business_analysis.
    # The archive manifest already includes its digest. Never copy the ZIP body.
    excluded = {"annotation": True, "business_analysis": True, "gdeclaw": {"archive": {"content_base64"}}}
    digest = hashlib.sha256(trace.model_dump_json(exclude=excluded).encode())
    # In-memory citation maps deliberately do not appear in persisted messages.
    # Identical excerpts can point to different original fields and character ranges.
    for message in trace.messages:
        if message.evidence_fields:
            digest.update(json.dumps([message.step, message.evidence_fields], ensure_ascii=False,
                                     sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest()


def cache_path(engine, trace, settings):
    _, version, profile = ENGINE_IDENTITIES[engine]
    adapter = adapter_for(trace) if engine == "trace" else None
    evidence = [trace.format_id, evidence_digest(trace), adapter.quality_profile if adapter else None]
    model = {key: getattr(settings, key) for key in MODEL_FIELDS}
    if settings.stream:  # Keep existing non-streaming cache keys valid.
        model["stream"] = True
    # Connection settings contribute only to the hash. Cache files store reports.
    key = json.dumps([CACHE_VERSION, engine, version, profile(settings.prompt_language), evidence, model],
                     ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(key.encode()).hexdigest()
    return cache_directory(settings.data_dir, engine) / f"{digest}.json"


def cacheable(report, engine, trace):
    if not report or report.get("algorithm") != ENGINE_IDENTITIES[engine][0]:
        return False
    usage = report.get("usage") or {}
    if not isinstance(usage, dict) or not isinstance(usage.get("requests"), int) or usage["requests"] < 1:
        return False
    if engine == "trace":
        quality = report.get("process_quality")
        return isinstance(quality, dict) and all(isinstance(result := quality.get(dimension), dict)
                    and not result.get("model_unassessed") for dimension in ("efficiency", "recovery"))
    attribution = report.get("attribution") or {}
    if not isinstance(attribution, dict):
        return False
    step = attribution.get("critical_step")
    evidence = report.get("evidence")
    return (type(step) is int and 0 <= step < len(trace.messages)
            and isinstance(evidence, list) and any(isinstance(ref, dict) and ref.get("step") == step
                                                   and ref.get("original_matched") for ref in evidence))


async def run_cached_engine(engine, run, trace, settings, progress, *, fresh_cache):
    started = monotonic()
    if not settings.ready:
        return await run(trace, settings, progress)
    path = cache_path(engine, trace, settings)
    if not fresh_cache:
        cached = read_engine_report(path)
        if cacheable(cached, engine, trace):
            log_event("engine.cache", engine=engine, cache_status="hit")
            usage = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "cache_hits": 1,
                     "cache_scope": "engine_result"}
            if unit := cached["usage"].get("request_unit"):
                usage["request_unit"] = unit
            report = {**cached, "usage": usage, "duration_seconds": round(monotonic() - started, 2)}
            await progress(f"{CACHE_LABELS[engine]} 缓存命中", 100, report)
            return report
    log_event("engine.cache", engine=engine, cache_status="bypass" if fresh_cache else "miss")
    report = await run(trace, settings, progress)
    if cacheable(report, engine, trace):
        try:
            write_engine_report(path, report)
        except (OSError, ValueError, TypeError) as exc:
            log_exception("engine.cache_write_failed", exc, level="WARNING", engine=engine)
    return report
