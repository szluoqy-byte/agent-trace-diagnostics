"""Plan bounded TRACE-S requests and retain independently verified decisions."""

from collections import Counter
from dataclasses import dataclass, field
import json
import re
from typing import Literal

import httpx
from openai import APIError, APIStatusError
from pydantic import Field, StrictStr, ValidationError

from tracelens.contracts import Contract
from tracelens.model_runtime.errors import LENGTH_REASONS, MODEL_HTTP_HINTS, ModelError, context_rejected
from tracelens.model_runtime.chat import chat_completions
from tracelens.observability import log_event, log_scope

from .evidence import MAX_EVIDENCE_BYTES, assessment_input, evidence_bytes, evidence_json, preview_row
from .prompts import system_prompt


MAX_SUBJECTS = 6
MAX_RECOVERY_REFERENCES = 4
JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.IGNORECASE | re.DOTALL)


class Finding(Contract):
    related_ids: list[StrictStr] = Field(max_length=8)
    reason: str = Field(min_length=1, max_length=1500)
    suggestion: str = Field(default="", max_length=1000)


class EfficiencyFinding(Finding):
    invocation_id: StrictStr


class RecoveryFinding(Finding):
    failure_id: StrictStr
    verdict: Literal["appropriate", "needs_improvement", "insufficient"]


@dataclass
class Assessment:
    findings: dict = field(default_factory=dict)
    assessed_calls: set = field(default_factory=set)
    recovery: dict = field(default_factory=dict)
    invalid_json: Counter = field(default_factory=Counter)
    context_exhausted: bool = False

    def merge(self, result):
        self.findings.update(result.findings)
        self.assessed_calls.update(result.assessed_calls)
        self.recovery.update(result.recovery)
        self.invalid_json.update(result.invalid_json)


def project_batch(source, efficiency, recovery):
    calls = source["tool_calls"]
    chosen = set(efficiency) | recovery.keys() | {ref for refs in recovery.values() for ref in refs}
    delivery = source["final_delivery"]
    if delivery and not efficiency and delivery["id"] not in chosen:
        delivery = None
    batch = assessment_input(source["goal"], delivery,
                             {key: row if key in efficiency else preview_row(row)
                              for key, row in calls.items() if key in chosen},
                             efficiency=efficiency, recovery=recovery)
    if efficiency:
        # Include earlier comparable calls from the full sample, including across batch boundaries.
        for subject in efficiency:
            earlier = []
            for key, row in calls.items():
                if key == subject:
                    break
                if row["tool"] == calls[subject]["tool"] and row["result"] is not None:
                    earlier.append(key)
            earlier.sort(key=lambda key: calls[key]["arguments"] == calls[subject]["arguments"])
            for key in reversed(earlier[-2:]):
                if key in batch["tool_calls"]:
                    continue
                batch["tool_calls"][key] = calls[key]
                if evidence_bytes(batch) > MAX_EVIDENCE_BYTES:
                    batch["tool_calls"][key] = preview_row(calls[key])
                    if evidence_bytes(batch) > MAX_EVIDENCE_BYTES:
                        del batch["tool_calls"][key]
        batch["tool_calls"] = {key: batch["tool_calls"][key] for key in calls if key in batch["tool_calls"]}
    return batch


def recovery_refs(evidence, subject, allowed):
    calls = evidence["tool_calls"]
    tools = [key for key in allowed if key in calls]
    same = [key for key in tools if calls[key]["tool"] == calls[subject]["tool"]]
    other = [key for key in tools if calls[key]["tool"] != calls[subject]["tool"]]
    delivery = evidence["final_delivery"]
    ordered = same[:1] + other[:1] + ([delivery["id"]] if delivery and delivery["id"] in allowed else [])
    ordered = list(dict.fromkeys([*ordered, *tools]))[:MAX_RECOVERY_REFERENCES]
    while len(ordered) > 1 and evidence_bytes(project_batch(evidence, [], {subject: ordered})) > MAX_EVIDENCE_BYTES:
        ordered.pop()
    return ordered


def assessment_batches(evidence):
    efficiency, recovery = evidence["efficiency_candidates"], evidence["recovery_candidates"]
    if len(efficiency) + len(recovery) <= MAX_SUBJECTS and evidence_bytes(evidence) <= MAX_EVIDENCE_BYTES:
        yield evidence
        return
    subjects = [(key, recovery_refs(evidence, key, allowed)) for key, allowed in recovery.items()]
    for group in (subjects, [(key, None) for key in efficiency]):
        pending = []
        for entry in group:
            pending.append(entry)
            batch = subject_batch(evidence, pending)
            if len(pending) > 1 and (len(pending) > MAX_SUBJECTS or evidence_bytes(batch) > MAX_EVIDENCE_BYTES):
                yield subject_batch(evidence, pending[:-1])
                pending = [entry]
        if pending:
            yield subject_batch(evidence, pending)


def subject_batch(evidence, subjects):
    return project_batch(evidence, [key for key, refs in subjects if refs is None],
                         {key: refs for key, refs in subjects if refs is not None})


def grounded_rows(rows, subjects, key_field, schema, allowed, references, issues):
    if type(rows) is not list:
        issues["schema_error"] += 1
        return {}, set(subjects)
    keys = Counter(row[key_field] for row in rows
                   if isinstance(row, dict) and isinstance(row.get(key_field), str))
    findings, invalid = {}, set()
    unknown_subject = False
    for row in rows:
        key = row.get(key_field) if isinstance(row, dict) else None
        if not isinstance(key, str) or key not in subjects:
            issues["unknown_subject"] += 1
            unknown_subject = True
            continue
        if keys[key] > 1:
            if key not in invalid:
                issues["duplicate_subject"] += 1
            invalid.add(key)
            continue
        try:
            item = schema.model_validate(row)
        except ValidationError:
            issues["schema_error"] += 1
            invalid.add(key)
            continue
        related = item.related_ids
        if len(related) != len(set(related)) or key in related or not set(related) <= allowed(key):
            issues["invalid_evidence"] += 1
        elif not item.reason.strip() or (isinstance(item, EfficiencyFinding) and not item.suggestion.strip()):
            issues["schema_error"] += 1
        elif isinstance(item, RecoveryFinding) and item.verdict != "insufficient" and not related:
            issues["invalid_evidence"] += 1
        else:
            findings[key] = {**item.model_dump(exclude={key_field, "related_ids"}),
                             "evidence": [references[ref] for ref in [key, *related]]}
            continue
        invalid.add(key)
    return findings, (set(subjects) - findings.keys() if unknown_subject else invalid)


def validate_answer(content, batch, references):
    result = Assessment()
    issues = Counter()
    text = content.strip().removeprefix("\ufeff").strip()
    if fence := JSON_FENCE.fullmatch(text):
        text = fence[1]
    try:
        answer = json.loads(text)
    except (ValueError, RecursionError):
        return result, Counter(invalid_json=1)
    if not isinstance(answer, dict):
        return result, Counter(schema_error=1)
    extra_fields = answer.keys() - {"efficiency", "recovery"}
    if extra_fields:
        issues["schema_error"] += 1
    efficiency = set(batch["efficiency_candidates"])
    if efficiency:
        allowed = batch["tool_calls"].keys() | ({batch["final_delivery"]["id"]} if batch["final_delivery"] else set())
        result.findings, invalid = grounded_rows(answer.get("efficiency"), efficiency, "invocation_id",
                                                EfficiencyFinding, lambda _: allowed, references, issues)
        result.assessed_calls = set(result.findings) if extra_fields else efficiency - invalid
    recovery = batch["recovery_candidates"]
    if recovery:
        result.recovery, _ = grounded_rows(answer.get("recovery"), recovery, "failure_id", RecoveryFinding,
                                           lambda key: set(recovery[key]), references, issues)
        if missing := recovery.keys() - result.recovery.keys():
            issues["missing_recovery"] = len(missing)
    return result, issues


async def assess(evidence, references, settings, language, usage):
    async def count_request(_request):
        usage["requests"] += 1

    combined = Assessment()
    error = "TRACE-S 未获得格式及证据引用有效的评估结果，请重试。"
    try:
        async with chat_completions(settings, "trace_assessment", count_request) as complete:
            for number, batch in enumerate(assessment_batches(evidence), 1):
                with log_scope(operation="trace_assessment", stage=f"trace_batch_{number}"):
                    await assess_batch(complete, batch, references, settings, language, usage, combined)
    except ModelError as exc:
        error = str(exc)
    except APIStatusError as exc:
        hint = MODEL_HTTP_HINTS.get(exc.status_code, "请检查模型连接。")
        error = f"TRACE-S 模型请求失败（HTTP {exc.status_code}）。{hint}"
    except (APIError, httpx.HTTPError):
        error = "TRACE-S 无法完成模型请求，请检查模型连接和超时设置。"
    if not combined.assessed_calls and not combined.recovery:
        if combined.context_exhausted:
            raise ModelError("TRACE-S 单条评估证据仍超过模型上下文，请选择更长上下文的模型。", usage=usage)
        raise ModelError(error, usage=usage)
    return combined


async def assess_batch(complete, batch, references, settings, language, usage, combined, *, repair=False):
    try:
        result, issues = await request_batch(complete, batch, references, settings, language, usage, repair=repair)
    except APIStatusError as exc:
        if not context_rejected(exc.status_code, exc.body):
            raise
        result, issues = Assessment(), Counter(context=1)
    combined.merge(result)
    pending = [(key, None) for key in batch["efficiency_candidates"] if key not in result.assessed_calls]
    pending.extend((key, refs) for key, refs in batch["recovery_candidates"].items() if key not in result.recovery)
    if not pending:
        return
    if "context" in issues or ("length" in issues and len(pending) > 1):
        if len(pending) == 1:
            # The single subject and its recovery references are indivisible.
            combined.context_exhausted = True
            log_event("model.response_rejected", level="WARNING", error_code="context", expected_count=1)
            return
        middle = len(pending) // 2
        log_event("engine.assessment_batch_split", expected_count=len(pending),
                  error_code="context" if "context" in issues else "length")
        for part in (pending[:middle], pending[middle:]):
            await assess_batch(complete, subject_batch(batch, part), references, settings, language, usage,
                               combined, repair=repair)
        return
    if repair:
        if "invalid_json" in issues:
            combined.invalid_json.update(efficiency=len(batch["efficiency_candidates"]),
                                         recovery=len(batch["recovery_candidates"]))
        return
    repairs = [pending]
    if "invalid_json" in issues and len(pending) > 1:
        middle = (len(pending) + 1) // 2
        repairs = [pending[:middle], pending[middle:]]
        log_event("engine.assessment_batch_split", expected_count=len(pending))
    replay_full_batch = len(repairs) == 1 and bool(issues.keys() & {"invalid_json", "empty", "length"})
    for part, subjects in enumerate(repairs, 1):
        repair_batch = batch if replay_full_batch else subject_batch(batch, subjects)
        with log_scope(repair_part=part):
            await assess_batch(complete, repair_batch, references, settings, language, usage, combined, repair=True)


async def request_batch(complete, batch, references, settings, language, usage, *, repair=False):
    user_message = evidence_json(batch)
    expected = len(batch["efficiency_candidates"]) + len(batch["recovery_candidates"])
    log_event("engine.assessment_batch", request_bytes=len(user_message.encode("utf-8")),
              expected_count=expected, retry_index=int(repair))
    reply = await complete(
        max_tokens=min(settings.max_tokens, 4096), response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system_prompt(language, repair=repair)},
                  {"role": "user", "content": user_message}],
    )
    if reply.usage:
        for field in ("prompt_tokens", "completion_tokens"):
            usage[field] = usage.get(field, 0) + (getattr(reply.usage, field) or 0)
    choice = reply.choices[0] if reply.choices else None
    if choice and (choice.finish_reason == "content_filter" or choice.message.refusal):
        log_event("model.response_rejected", level="WARNING", error_code="filtered",
                  expected_count=expected, retry_index=int(repair))
        raise ModelError("TRACE-S 评估响应被模型服务拦截，请检查内容过滤设置。", usage=usage)
    if not choice or choice.finish_reason in LENGTH_REASONS or not choice.message.content:
        reason = "length" if choice and choice.finish_reason in LENGTH_REASONS else "empty"
        result, issues = Assessment(), Counter({reason: 1})
    else:
        result, issues = validate_answer(choice.message.content, batch, references)
    for code, count in issues.items():
        log_event("model.response_rejected", level="WARNING", error_code=code, invalid_count=count,
                  expected_count=expected, retry_index=int(repair),
                  completed_count=len(result.assessed_calls) + len(result.recovery))
    return result, issues
