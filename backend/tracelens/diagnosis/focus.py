"""Opt-in experiment. Explain one step and reconsider only with separate evidence."""

from collections import defaultdict

from .chronology import check_exceptions
from .evidence import evidence_field


FOCUS_RULES = {
    "zh": (
        "系统已选定 focus_step 作为排查起点。先独立核对这一步，causes 只允许这个步骤号。"
        "只用本步 candidate 原文描述当时具体做了什么或遗漏了什么，再对照任务约束、此前信息和后续原文，"
        "还原该错误如何改变任务结果。引擎解释只作线索。若有可核实的局部错误及影响，即使存在其他错误，"
        "也解释本步，不要求它单独导致全部失败。报错、执行、重复或发布结果可能只是后果。"
        "尽量给出本步和另一步的原文 ID。若没有事实支持、仅有推测或已消除影响，则该步填 null。"
        "禁止用其他步骤的错误补写本步根因。"
    ),
    "en": (
        "The system has selected focus_step. Explain only this key in causes. Verify the exact action or omission "
        "using a candidate quotation at this step and connect it to a constraint, earlier information and an observed "
        "impact. Engine explanations are leads. A grounded contributing error is enough even if other errors occurred. "
        "An error receipt, repetition, execution or publication may be only a consequence. Cite this step and another "
        "step where possible. Set its cause to null when speculative, repaired or unsupported. Never borrow a different "
        "step's mistake to explain this one."
    ),
}
ALTERNATIVE_RULES = {
    "zh": (
        "按实际因果贡献评价各路 support，票数和先后顺序不能证明因果。若 focus_step 有依据，推荐该步。"
        "recommendation.evidence_ids 只引用推荐步骤的 candidate ID。仅在确认纯传播时用 consequence_ids 引用后续候选，否则填 []。"
        "若本步无依据，默认 recommendation 为 null。只有以下两类情况才提出改选，本轮仍只写 focus_step 的解释。\n"
        "一、若 earlier_origins 中有更早的具体出错决策，且能追溯到它如何导致首选步骤的偏差，推荐其 step，"
        "evidence_ids 只填该条的 evidence_id，exceptions 填 []。\n"
        "二、若后续候选有 high 支持且有确切记录证明所有更早候选均可排除，才推荐该后续步骤。"
        "为每个更早步骤在 exceptions 中写一项，包含 candidate_id、kind、reason 和独立证据。"
        "kind 为 repaired 时用 repair_id 引用已实际修复的原文。unrelated 用 proof_id 引用证实早期行为正确或无关的记录。"
        "independent 用 proof_id 引用导致后续新错误的独立条件。证据必须发生在该步与推荐步骤之间。"
        "后两类只接受用户或工具的独立记录，三路均完成时也可引用其他执行者的独立核实。"
        "仅没发现早期错误、后面出现异常或未纠正问题都不构成排除证据。"
    ),
    "en": (
        "Rate each engine's causal support, independent of vote counts and order. Recommend focus_step if grounded. "
        "Use only candidate IDs at the recommended step in recommendation.evidence_ids. Use consequence_ids only "
        "for later candidates that simply propagate the same error, otherwise []. If the focus is unsupported, "
        "use a null recommendation except in two situations. Do not explain an alternative in this response.\n"
        "For a concrete upstream error in earlier_origins that accounts for the failure at the focus, recommend its "
        "step with only its evidence_id and empty exceptions.\n"
        "For a high-support later candidate, supply one exception per distinct earlier step. Give candidate_id, kind, "
        "reason and separate proof strictly between that step and the recommendation. For repaired, cite an actual "
        "correction with repair_id. For unrelated, cite a positive verification of compliance or irrelevance with "
        "proof_id. For independent, use proof_id to identify the separate condition that created a new failure. "
        "The latter two require a user or tool observation, or another named actor's independent verification with "
        "three participating engines. Lack of evidence, a later symptom or a missed rescue is insufficient."
    ),
}
VERIFY_RULES = {
    "zh": (
        "独立复查 focus_step，禁止重新选步。须引用本步的 candidate 原文和至少一个其他步骤的事实。"
        "若是前序来源，须引用原候选如何沿用该错误。若是后续候选，须核对排除早期候选的证明，"
        "在 causal_chain 引用每条 required_proof_ids，确认早期影响确已消除、无关或另有独立原因。证据不足、仅凭没发现错误或仍有歧义则将该原因填 null。"
    ),
    "en": (
        "Verify focus_step independently. Do not choose another step. Cite its candidate and a distinct event. "
        "For an upstream source, show how a primary candidate carried the error forward. For a later candidate, "
        "cite each required_proof_ids entry in causal_chain and verify the correction, compliance or independent condition for every excluded step. "
        "If ambiguous or based on absence of evidence, set the cause to null."
    ),
}


def _process_steps(engine, report):
    """Read typed references in native reports, never step numbers from free text."""
    official = report.get("official_output") or {}
    if engine == "chief":
        for row in (official.get("candidates") or {}).get("candidate_error_steps") or []:
            yield row.get("step_id")
            yield (row.get("data_issue") or {}).get("source_step")
    elif engine == "agentdebugx":
        for item in official.get("findings") or []:
            event = item.get("event_id")
            if (isinstance(event, str) and len(event) <= 15 and event.startswith("step-")
                    and event[5:].isascii() and event[5:].isdigit()):
                yield int(event[5:])
    elif engine == "trajdebug":
        chosen = (report.get("attribution") or {}).get("critical_instance_id")
        for item in report.get("instances", []):
            if item.get("terminal_relevant") or (chosen and item.get("id") == chosen):
                yield item.get("qualified_origin_step")
                yield item.get("origin_step")
        for trigger in report.get("triggers", []):
            yield trigger.get("step")


def earlier_origins(trace, reports, first, evidence):
    """Bound the pool to corroborated earlier decisions with an original action excerpt."""
    sources = defaultdict(set)
    for engine, report in reports.items():
        for step in _process_steps(engine, report):
            if type(step) is int and 0 <= step < first:
                sources[step].add(engine)

    result = []
    for step in sorted(sources, key=lambda pos: (-len(sources[pos]), pos)):
        message = trace.messages[step]
        if (len(sources[step]) < 2 or message.role != "assistant"
                or message.judgable is False or not message.content.strip()):
            continue
        quote = message.content[:500].strip()
        if not quote:
            continue
        start = message.content.index(quote)
        end = start + len(quote)
        key = f"E{len(evidence) + 1}"
        evidence[key] = dict(engine="trajectory", role="origin", step=step, quote=quote,
                             original_matched=True, matched=True, source_kind="original", start=start, end=end,
                             **evidence_field(message, start, end))
        result.append({"step": step, "engines": sorted(sources[step]), "evidence_id": key})
        if len(result) == 2:
            break
    return result


def alternative(answer, grounded, candidates, evidence, origins, messages):
    """Return a proposed alternative only after checking the positive evidence for that change."""
    recommendation = answer.recommendation
    first = grounded["critical_step"]
    if (not recommendation or recommendation.step == first or first is None
            or (grounded.get("diagnosis") or {}).get("root_cause")):
        return None
    assessments = grounded.get("assessments") or {}
    target = recommendation.step
    if target < first:
        for origin in origins:
            if (target == origin["step"] and set(recommendation.evidence_ids) == {origin["evidence_id"]}
                    and not recommendation.exceptions):
                return {"step": target, "origin": origin}
        return None

    # ground_answer has already verified the model's target and original candidate citations.
    if (grounded.get("model_recommendation") or {}).get("step") != target:
        return None
    cited = [evidence[key] for key in recommendation.evidence_ids]
    exclusions, _ = check_exceptions(recommendation, candidates, evidence, assessments, cited)
    if not exclusions:
        return None
    proofs = []
    for exception in recommendation.exceptions:
        earlier = evidence[exception.candidate_id]
        key = exception.repair_id if exception.kind == "repaired" else exception.proof_id
        proof = evidence.get(key)
        if not (proof and proof.get("original_matched") and earlier["step"] < proof["step"] < target):
            return None
        if proof["quote"] in {ref["quote"] for ref in [earlier, *cited]}:
            return None
        # A different engine quoting the same action is not a separate observation.
        if exception.kind != "repaired":
            witness = messages[proof["step"]]
            actor = messages[earlier["step"]]
            other_actor = (len(candidates) >= 3 and witness.role == "assistant" and witness.name and actor.name
                           and witness.name != actor.name)
            if witness.role not in {"tool", "user"} and not other_actor:
                return None
        proofs.append(key)
    return {"step": target, "proof_ids": proofs}


def projected_origin(chronology, steps, synthesis, step_count):
    """Only a saved, bound and independently supported origin may precede all primary choices."""
    origin = chronology.get("origin") or {}
    step = origin.get("step")
    if type(step) is not int or step < 0 or (step_count is not None and step >= step_count):
        return None
    valid = [n for n in steps.values() if type(n) is int and n >= 0 and (step_count is None or n < step_count)]
    if (not valid or min(valid) != chronology.get("first_step") or step >= min(valid)
            or len(set(origin.get("engines", [])) & set(steps)) < 2):
        return None
    diagnosis = synthesis.get("diagnosis") or {}
    events = [entry["evidence"] for entry in diagnosis.get("causal_chain", [])
              if (entry.get("evidence") or {}).get("original_matched")]
    if (diagnosis.get("root_cause") and any(e["step"] == step and e.get("role") == "candidate"
                                           and e.get("engine") == "trajectory" for e in events)
            and any(e["step"] in valid for e in events)):
        return step
    return None
