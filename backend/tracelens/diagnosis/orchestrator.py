"""Orchestrate independent engine runs and report workbench evidence alignment."""

import asyncio
from time import monotonic

from tracelens.model_runtime.errors import ModelError
from tracelens.trajectories.adapters import deepagent, otel_genai
from tracelens.observability import log_event, log_exception, log_scope
from .modes import MODE_ENGINES
from tracelens.diagnosis.engines.agentdebugx.runner import diagnose_agentdebugx
from tracelens.diagnosis.engines.chief.runner import diagnose_chief
from tracelens.diagnosis.engines.trajdebug.runner import diagnose as diagnose_trajdebug
from tracelens.diagnosis.engines.trace.runner import assess_process_quality
from .caching import run_cached_engine
from .gdeclaw_input import project_failure_trace
from .synthesis import synthesize


FAILURE = "该引擎运行失败，请重试。"


def root_evidence(report):
    root = (report.get("attribution") or {}).get("critical_step")
    references = [*report.get("evidence", [])]
    references.extend(trigger["commitment"] for trigger in report.get("triggers", []) if trigger.get("commitment"))
    references.extend(item for row in report.get("instances", []) for item in row.get("lifecycle_evidence", []))
    return [item for item in references if root is not None and item.get("step") == root and item.get("original_matched")]


def compare_results(trace, runs):
    if any(run["status"] != "completed" for run in runs.values()):
        return "incomplete"
    if trace.outcome == "succeeded":
        return "succeeded"
    reports = [row["report"] for row in runs.values()]
    steps = [(report.get("attribution") or {}).get("critical_step") for report in reports]
    if any(type(step) is not int or not 0 <= step < len(trace.messages) for step in steps):
        return "unresolved"
    if len(set(steps)) > 1:
        return "different"
    return "aligned" if all(root_evidence(report) for report in reports) else "same_step"


def refresh_span_input(trace):
    """Refresh an older import for this run only. Never change the saved evidence order."""
    if trace.deepagent and trace.agent_framework_description != deepagent.FRAMEWORK:
        source = trace.deepagent
        updated = deepagent.convert_trace(source.trace_id, source.spans, trace.source, trace.outcome)
        version = deepagent.PROJECTION_VERSION
    elif trace.otel and trace.otel.spans and trace.otel.adapter_version != otel_genai.PROJECTION_VERSION:
        updated = otel_genai.rebuild_import(trace.otel, trace.source)
        version = otel_genai.PROJECTION_VERSION
    else:
        return trace, None
    if [m.source_step for m in updated.messages] != [m.source_step for m in trace.messages]:
        return trace, None
    changes = {"messages": updated.messages, "agent_framework_description": updated.agent_framework_description}
    if trace.otel:
        changes.update(otel=updated.otel, runtime_inputs=updated.runtime_inputs)
    return trace.model_copy(update=changes), {"version": version, "messages": [m.model_dump() for m in updated.messages]}


async def diagnose_trace(trace, settings, progress, *, mode, fresh_cache=False):
    if trace.outcome == "succeeded":
        return await _run_engine("trace", assess_process_quality, trace, settings, progress, fresh_cache)
    snapshot = None
    if trace.gdeclaw:
        trace, snapshot = await asyncio.to_thread(project_failure_trace, trace)
    elif trace.deepagent or trace.otel:
        trace, snapshot = await asyncio.to_thread(refresh_span_input, trace)
    runners = {"trajdebug": diagnose_trajdebug, "agentdebugx": diagnose_agentdebugx, "chief": diagnose_chief}
    names = MODE_ENGINES[mode]
    if len(names) == 1:
        name = names[0]
        report = await _run_engine(name, runners[name], trace, settings, progress, fresh_cache)
    else:
        report = await _diagnose_multiple(trace, settings, progress, names, runners, fresh_cache)
    if trace.outcome_deviation:
        report = {**report, "outcome_deviation": trace.outcome_deviation}
    return {**report, "input_snapshot": snapshot} if snapshot else report


async def _run_engine(name, run, trace, settings, progress, fresh_cache):
    with log_scope(engine=name):
        started = monotonic()
        log_event("engine.started")
        try:
            if name == "trajdebug":
                report = await run(trace, settings, progress, **({"fresh_cache": True} if fresh_cache else {}))
            else:
                report = await run_cached_engine(name, run, trace, settings, progress, fresh_cache=fresh_cache)
        except asyncio.CancelledError:
            log_event("engine.interrupted", level="WARNING", duration_ms=round((monotonic() - started) * 1000, 2))
            raise
        except Exception as exc:
            log_exception("engine.failed", exc, level="WARNING" if isinstance(exc, ModelError) else "ERROR",
                          duration_ms=round((monotonic() - started) * 1000, 2))
            raise
        usage = report.get("usage") or {}
        log_event("engine.finished", duration_ms=round((monotonic() - started) * 1000, 2),
                  request_count=usage.get("requests"), input_tokens=usage.get("prompt_tokens"),
                  output_tokens=usage.get("completion_tokens"))
        return report


async def _diagnose_multiple(trace, settings, progress, names, runners, fresh_cache):
    progress_by_engine = dict.fromkeys(names, 0)
    latest = {name: {"status": "running"} for name in names}

    async def publish():
        completed_percent = int(sum(progress_by_engine.values()) / len(names))
        await progress("多引擎诊断" if len(names) > 2 else "双路诊断", min(completed_percent, 99), {
            "engine_runs": {name: {key: value for key, value in row.items() if key != "report"}
                            for name, row in latest.items()},
        })

    async def execute(name, run):
        started = monotonic()

        async def update(stage, percent, report):
            progress_by_engine[name] = percent
            latest[name].update(stage=stage, progress=percent)
            if provenance := report.get("provenance"):
                latest[name]["provenance"] = provenance
            if "usage" in report:
                latest[name]["usage"] = report["usage"]
            await publish()

        try:
            report = await _run_engine(name, run, trace, settings, update, fresh_cache)
            latest[name].update(status="completed", report=report, progress=100)
            latest[name].pop("usage", None)
        except Exception as exc:
            error = str(exc) if isinstance(exc, ModelError) else FAILURE
            latest[name].update(status="failed", error=error, progress=100)
            if isinstance(exc, ModelError) and exc.usage:
                latest[name]["usage"] = exc.usage
        latest[name]["seconds"] = round(monotonic() - started, 2)
        progress_by_engine[name] = 100
        await publish()

    await asyncio.gather(*(execute(name, runners[name]) for name in names))
    reports = {name: row["report"] for name, row in latest.items() if row["status"] == "completed"}
    primary = next(iter(reports), None)
    if primary is None:
        await progress("诊断失败", 99, {"engine_runs": latest, "synthesis": {"status": "incomplete"}})
        raise ModelError("所有诊断引擎均失败，请检查模型连接后重试。")
    result = dict(latest[primary]["report"])
    result.update(
        comparison={"state": compare_results(trace, latest), "primary": primary, "engines": list(reports)},
        engine_runs={name: {key: value for key, value in row.items() if key != "report" or name != primary}
                     for name, row in latest.items()},
    )
    log_event("engine.group_finished", engine_count=len(latest), completed_count=len(reports),
              failed_count=len(latest) - len(reports), outcome=result["comparison"]["state"])
    if len(reports) < 2:
        result["synthesis"] = {"status": "incomplete"}
    else:
        if trace.outcome == "failed":
            await progress("综合分析", 99, {"engine_runs": {
                name: {"status": latest[name]["status"]} for name in names
            }, "comparison": result["comparison"], "synthesis": {"status": "running"}})
        started = monotonic()
        log_event("synthesis.started", engine_count=len(reports))
        try:
            result["synthesis"] = await synthesize(
                trace, reports, {name: root_evidence(report) for name, report in reports.items()}, settings, result["comparison"],
            )
        except Exception as exc:
            log_exception("synthesis.failed", exc)
            result["synthesis"] = {"status": "failed"}
        log_event("synthesis.finished", outcome=result["synthesis"].get("status"),
                  error_code=result["synthesis"].get("failure"), request_count=result["synthesis"].get("requests"),
                  duration_ms=round((monotonic() - started) * 1000, 2))
        if trace.outcome == "failed":
            result["synthesis"]["duration_seconds"] = round(monotonic() - started, 2)
    return result
