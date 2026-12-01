"""Run TRACE-S over captured execution evidence with the shared model runtime."""

import json
import os
from time import monotonic
from typing import Literal

import httpx
from openai import APIError, APIStatusError, AsyncOpenAI
from pydantic import Field, StrictStr

from tracelens.contracts import Contract
from tracelens.model_runtime.request_log import complete_chat
from tracelens.observability import log_event
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.errors import MODEL_HTTP_HINTS, ModelError
from tracelens.model_runtime.headers import merge_headers
from tracelens.model_runtime.prompt_language import normalize_prompt_language

from . import ALGORITHM, ANALYSIS_KIND
from .evidence import build_evidence
from .prompts import system_prompt


ENGINE_VERSION = "trace-s-v3"
REFERENCE = "https://arxiv.org/abs/2510.02837"


class Finding(Contract):
    related_ids: list[StrictStr] = Field(max_length=8)
    reason: str = Field(min_length=1, max_length=1500)
    suggestion: str = Field(max_length=1000)


class EfficiencyFinding(Finding):
    invocation_id: StrictStr


class RecoveryFinding(Finding):
    failure_id: StrictStr
    verdict: Literal["appropriate", "needs_improvement", "insufficient"]


class QualityAnswer(Contract):
    efficiency: list[EfficiencyFinding] = Field(max_length=32)
    recovery: list[RecoveryFinding] = Field(max_length=32)


def evidence_for(item, subject, allowed, references):
    related = item.related_ids
    if not item.reason.strip() or len(related) != len(set(related)) or subject in related or not set(related) <= allowed:
        raise ValueError("TRACE-S invalid evidence")
    return [references[key] for key in [subject, *related]]


def ground_answer(answer, evidence, references):
    eligible = set(evidence["efficiency_candidates"])
    recovery_candidates = evidence["recovery_candidates"]
    findings = {}
    for item in answer.efficiency:
        key = item.invocation_id
        if key not in eligible or key in findings or not item.suggestion.strip():
            raise ValueError("TRACE-S invalid efficiency finding")
        findings[key] = {"reason": item.reason, "suggestion": item.suggestion,
                         "evidence": evidence_for(item, key, references.keys(), references)}
    recovery = {}
    for item in answer.recovery:
        key = item.failure_id
        if key not in recovery_candidates or key in recovery or (item.verdict != "insufficient" and not item.related_ids):
            raise ValueError("TRACE-S invalid recovery finding")
        recovery[key] = {"verdict": item.verdict, "reason": item.reason, "suggestion": item.suggestion,
                         "evidence": evidence_for(item, key, set(recovery_candidates[key]), references)}
    if recovery.keys() != recovery_candidates.keys():
        raise ValueError("TRACE-S incomplete recovery assessment")
    return list(findings.values()), recovery


def recovery_status(stats, assessed):
    if not stats["tools"]:
        return "insufficient"
    if not stats["errors"]:
        return "not_applicable" if stats["observable"] == stats["tools"] else "insufficient"
    if not assessed:
        return "insufficient"
    return "completed" if assessed == stats["errors"] else "partial"


async def assess(evidence, references, settings, language, usage):
    async def count_request(_request):
        usage["requests"] += 1

    headers = merge_headers({"Authorization": f"Bearer {settings.api_key or 'EMPTY'}"}, settings.headers)
    base_url = settings.base_url.strip().rstrip("/").removesuffix("/chat/completions").rstrip("/")
    trust_env = os.getenv("DETECTOR_HTTP_TRUST_ENV", "").strip().lower() in {"1", "true", "yes", "on"}
    transport = httpx.AsyncClient(trust_env=trust_env, timeout=settings.timeout, follow_redirects=True,
                                  event_hooks={"request": [count_request]})
    ModelSlots.for_settings(settings).attach_async(transport, operation="trace_assessment", model=settings.model)
    try:
        async with AsyncOpenAI(base_url=base_url, api_key=settings.api_key or "EMPTY", default_headers=headers,
                               timeout=settings.timeout, max_retries=settings.max_retries, http_client=transport) as client:
            user_message = json.dumps(evidence, ensure_ascii=False)
            for repair in (False, True):
                reply = await complete_chat(
                    client, model=settings.model, max_tokens=min(settings.max_tokens, 4096),
                    extra_body=settings.request_parameters or None, response_format={"type": "json_object"},
                    messages=[{"role": "system", "content": system_prompt(language, repair=repair)},
                              {"role": "user", "content": user_message}],
                )
                if reply.usage:
                    for field in ("prompt_tokens", "completion_tokens"):
                        usage[field] = usage.get(field, 0) + (getattr(reply.usage, field) or 0)
                choice = reply.choices[0] if reply.choices else None
                if choice and (choice.finish_reason == "content_filter" or choice.message.refusal):
                    log_event("model.response_rejected", level="WARNING", operation="trace_assessment", error_code="filtered")
                    raise ModelError("TRACE-S 评估响应被模型服务拦截，请检查内容过滤设置。", usage=usage)
                if not choice or choice.finish_reason == "length" or not choice.message.content:
                    reason = "length" if choice and choice.finish_reason == "length" else "empty"
                    log_event("model.response_rejected", level="WARNING", operation="trace_assessment", error_code=reason)
                    continue
                try:
                    return ground_answer(QualityAnswer.model_validate_json(choice.message.content), evidence, references)
                except ValueError:
                    log_event("model.response_rejected", level="WARNING", operation="trace_assessment", error_code="format_or_evidence")
                    continue
    except APIStatusError as exc:
        hint = MODEL_HTTP_HINTS.get(exc.status_code, "请检查模型连接。")
        raise ModelError(f"TRACE-S 模型请求失败（HTTP {exc.status_code}）。{hint}", usage=usage) from None
    except (APIError, httpx.HTTPError) as exc:
        raise ModelError("TRACE-S 无法完成模型请求，请检查模型连接和超时设置。", usage=usage) from exc
    raise ModelError("TRACE-S 未获得格式及证据引用有效的评估结果，请重试。", usage=usage)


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
        "provenance": {"repository": REFERENCE, "implementation": "paper_adaptation", "prompt_profile": f"trace-s-{language}-v1"},
    }
    await progress("整理过程证据", 15, report)
    evidence, references, stats = build_evidence(trace)
    unobservable_errors = [key for key, candidates in evidence["recovery_candidates"].items() if not candidates]
    evidence["recovery_candidates"] = {key: values for key, values in evidence["recovery_candidates"].items() if values}
    if not evidence["final_delivery"]:
        evidence["efficiency_candidates"] = []
    findings, recovery = [], {}
    if evidence["efficiency_candidates"] or evidence["recovery_candidates"]:
        if not settings.ready:
            raise ModelError("请先配置诊断模型再运行 TRACE-S。")
        await progress("评估执行效率与异常恢复", 50, report)
        findings, recovery = await assess(evidence, references, settings, language, usage)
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
    analyzed = len(evidence["efficiency_candidates"])
    efficiency_status = ("insufficient" if not analyzed else
                         "completed" if analyzed == stats["tools"] and stats["complete_context"] else "partial")
    report["process_quality"] = {
        "efficiency": {"status": efficiency_status, "tool_calls": stats["tools"], "assessed_calls": analyzed,
                       "score": round(1 - len(findings) / analyzed, 4) if efficiency_status == "completed" else None,
                       "findings": findings, "coverage": stats["efficiency_coverage"],
                       "delivery": stats["delivery"]},
        "recovery": {"status": recovery_state, "error_calls": stats["errors"], "assessed_errors": assessed_errors,
                     "score": round(appropriate / assessed_errors, 4) if recovery_state == "completed" else None,
                     "assessments": assessments},
    }
    report["duration_seconds"] = round(monotonic() - started, 2)
    return report
