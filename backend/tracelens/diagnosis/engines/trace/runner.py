"""Run TRACE-S over captured execution evidence with the shared model runtime."""

from time import monotonic

from tracelens.model_runtime.errors import ModelError
from tracelens.model_runtime.prompt_language import normalize_prompt_language

from . import ALGORITHM, ANALYSIS_KIND
from .assessment import Assessment, assess
from .evidence import build_evidence


ENGINE_VERSION = "trace-s-v7"
REFERENCE = "https://arxiv.org/abs/2510.02837"


def recovery_status(stats, assessed):
    if not stats["tools"]:
        return "insufficient"
    if not stats["errors"]:
        return "not_applicable" if stats["observable"] == stats["tools"] else "insufficient"
    if not assessed:
        return "insufficient"
    return "completed" if assessed == stats["errors"] else "partial"


async def assess_process_quality(trace, settings, progress):
    if trace.outcome != "succeeded":
        raise ValueError("TRACE-S 仅适用于业务成功的轨迹")
    started = monotonic()
    language = normalize_prompt_language(settings.prompt_language)
    usage = {"requests": 0}
    report = {
        "schema_version": 2, "analysis_kind": ANALYSIS_KIND, "algorithm": ALGORITHM,
        "engine_version": ENGINE_VERSION, "task_outcome": trace.outcome, "mode": "live", "model": settings.model,
        "triggers": [], "instances": [], "usage": usage,
        "provenance": {"repository": REFERENCE, "implementation": "paper_adaptation", "prompt_profile": f"trace-s-{language}-v3"},
    }
    await progress("整理过程证据", 15, report)
    evidence, references, stats = build_evidence(trace)
    unobservable_errors = [key for key, candidates in evidence["recovery_candidates"].items() if not candidates]
    evidence["recovery_candidates"] = {key: values for key, values in evidence["recovery_candidates"].items() if values}
    if not evidence["final_delivery"]:
        evidence["efficiency_candidates"] = []
    assessment = Assessment()
    if evidence["efficiency_candidates"] or evidence["recovery_candidates"]:
        if not settings.ready:
            raise ModelError("请先配置诊断模型再运行 TRACE-S。")
        await progress("评估执行效率与异常恢复", 50, report)
        assessment = await assess(evidence, references, settings, language, usage)
    findings = sorted(assessment.findings.values(), key=lambda item: item["evidence"][0]["call_number"])
    recovery = assessment.recovery
    unassessed_errors = evidence["recovery_candidates"].keys() - recovery.keys()
    unassessed_calls = len(evidence["efficiency_candidates"]) - len(assessment.assessed_calls)
    for key in unassessed_errors:
        recovery[key] = {"verdict": "not_assessed", "reason": (
            "模型未返回可核验的评估结论。" if language == "zh" else "The model did not return a verifiable assessment."
        ), "suggestion": "", "evidence": [references[key]]}
    for key in unobservable_errors:
        recovery[key] = {"verdict": "insufficient", "reason": (
            "未采集到可关联的后续动作。" if language == "zh" else "No related subsequent action was captured."
        ), "suggestion": "", "evidence": [references[key]]}
    assessments = list(recovery.values())
    assessments.extend({"verdict": "not_assessed", "reason": (
        "本次评估的证据条数达到上限，未能纳入该异常或其后续动作。" if language == "zh"
        else "The evidence budget excluded this error or its subsequent actions."
    ), "suggestion": "", "evidence": [location]} for location in stats["skipped_recoveries"])
    assessments.sort(key=lambda item: item["evidence"][0]["call_number"])
    assessed_errors = sum(item["verdict"] in {"appropriate", "needs_improvement"} for item in assessments)
    appropriate = sum(item["verdict"] == "appropriate" for item in assessments)
    recovery_state = recovery_status(stats, assessed_errors)
    analyzed = len(assessment.assessed_calls)
    efficiency_status = ("insufficient" if not analyzed else
                         "completed" if analyzed == stats["tools"] and stats["complete_context"] else "partial")
    report["process_quality"] = {
        "efficiency": {"status": efficiency_status, "tool_calls": stats["tools"], "assessed_calls": analyzed,
                       "candidate_calls": len(evidence["efficiency_candidates"]),
                       "score": round(1 - len(findings) / analyzed, 4) if efficiency_status == "completed" else None,
                       "findings": findings, "coverage": stats["efficiency_coverage"],
                       "delivery": stats["delivery"]},
        "recovery": {"status": recovery_state, "error_calls": stats["errors"], "assessed_errors": assessed_errors,
                     "score": round(appropriate / assessed_errors, 4) if recovery_state == "completed" else None,
                     "assessments": assessments},
    }
    for dimension, count in (("efficiency", unassessed_calls), ("recovery", len(unassessed_errors))):
        if count:
            report["process_quality"][dimension]["model_unassessed"] = count
        if invalid_json := assessment.invalid_json[dimension]:
            report["process_quality"][dimension]["model_invalid_json"] = invalid_json
    report["duration_seconds"] = round(monotonic() - started, 2)
    return report
