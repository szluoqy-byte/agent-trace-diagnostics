"""Orchestrate independent engine runs and report workbench evidence alignment."""

import asyncio
from time import monotonic

from tracelens.model_runtime.errors import ModelError
from tracelens.trajectories.registry import prepare_failure_trace
from tracelens.observability import log_event, log_exception, log_scope
from .attribution_check import check_attribution
from .evidence import root_evidence
from .modes import MODE_ENGINES
from tracelens.diagnosis.engines.agentdebugx.runner import diagnose_agentdebugx
from tracelens.diagnosis.engines.chief.runner import diagnose_chief
from tracelens.diagnosis.engines.trajdebug.runner import diagnose as diagnose_trajdebug
from tracelens.diagnosis.engines.trace.runner import assess_process_quality
from .caching import run_cached_engine
from .input import require_linear_diagnosis
from . import lightweight, root_runtime
from .synthesis import synthesize


FAILURE = "该引擎运行失败，请重试。"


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


async def diagnose_trace(trace, settings, progress, *, mode, fresh_cache=False):
    if trace.outcome == "succeeded":
        return await _run_engine("trace", assess_process_quality, trace, settings, progress, fresh_cache)
    require_linear_diagnosis(trace)
    trace, snapshot = await asyncio.to_thread(prepare_failure_trace, trace)
    runners = {"trajdebug": diagnose_trajdebug, "agentdebugx": diagnose_agentdebugx, "chief": diagnose_chief}
    names = MODE_ENGINES[mode]
    if len(names) == 1:
        name = names[0]

        async def update(stage, percent, partial):
            await progress(stage, min(percent, 94), partial)

        report = await _run_engine(name, runners[name], trace, settings, update, fresh_cache)
        if progress and report.get("official_output"):
            await progress("核对根因与原文", 95, {key: report[key] for key in ("usage", "provenance") if key in report})
        refined, _ = await root_runtime.refine(trace, settings, {name: report}, mode=mode, fresh_cache=fresh_cache)
        report = refined[name]
    else:
        report = await _diagnose_multiple(trace, settings, progress, mode, runners, fresh_cache)
    report = {**report, 'attribution_check': check_attribution(trace, report)}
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


async def _diagnose_multiple(trace, settings, progress, mode, runners, fresh_cache):
    names = MODE_ENGINES[mode]
    progress_by_engine = dict.fromkeys(names, 0)
    latest = {name: {"status": "running"} for name in names}

    async def publish():
        completed_percent = int(sum(progress_by_engine.values()) / len(names))
        await progress("多引擎诊断" if len(names) > 2 else "双路诊断", min(completed_percent, 94), {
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

    # A failed progress write must not leave orphan siblings publishing to a
    # job that has already been marked failed by the queue.
    async with asyncio.TaskGroup() as group:
        for name in names:
            group.create_task(execute(name, runners[name]))
    reports = {name: row["report"] for name, row in latest.items() if row["status"] == "completed"}
    primary = next(iter(reports), None)
    if primary is None:
        await progress("诊断失败", 99, {"engine_runs": latest, "synthesis": {"status": "incomplete"}})
        raise ModelError("所有诊断引擎均失败，请检查模型连接后重试。")
    fixed = mode in {"standard", "deep"}
    selection = None
    if fixed:
        await progress("核对根因与原文", 95, {"engine_runs": {
            name: {"status": row["status"]} for name, row in latest.items()
        }})
        reports, selection = await root_runtime.refine(trace, settings, reports, mode=mode, fresh_cache=fresh_cache)
        for name, report in reports.items():
            latest[name]["report"] = report
    result = dict(latest[primary]["report"])
    result.update(
        comparison={"state": compare_results(trace, latest), "primary": primary, "engines": list(reports)},
        engine_runs={name: {key: value for key, value in row.items() if key != "report" or name != primary}
                     for name, row in latest.items()},
    )
    log_event("engine.group_finished", engine_count=len(latest), completed_count=len(reports),
              failed_count=len(latest) - len(reports), outcome=result["comparison"]["state"])
    if len(reports) < 2 and not fixed:
        result["synthesis"] = {"status": "incomplete"}
    else:
        if trace.outcome == "failed":
            await progress("综合分析", 99, {"engine_runs": {
                name: {"status": latest[name]["status"]} for name in names
            }, "comparison": result["comparison"], "synthesis": {"status": "running"}})
        started = monotonic()
        log_event("synthesis.started", engine_count=len(reports))
        try:
            if selection is not None:
                result["synthesis"] = selection
            elif fixed:
                result["synthesis"] = await lightweight.synthesize(trace, reports, settings, mode=mode)
            else:
                result["synthesis"] = await synthesize(
                    trace, reports, {name: root_evidence(report) for name, report in reports.items()},
                    settings, result["comparison"],
                )
        except Exception as exc:
            log_exception("synthesis.failed", exc)
            result["synthesis"] = lightweight.unresolved("failed") if fixed else {"status": "failed"}
        summary = result["synthesis"]
        log_event("synthesis.finished", outcome=summary.get("status"), strategy=summary.get("strategy"),
                  explanation_status=summary.get("explanation_status"), error_code=summary.get("failure"),
                  request_count=summary.get("requests"),
                  duration_ms=round((monotonic() - started) * 1000, 2))
        if trace.outcome == "failed":
            review_time = (result.get("root_review") or {}).get("seconds", 0) if selection else 0
            result["synthesis"]["duration_seconds"] = round(monotonic() - started + review_time, 2)
    return result
