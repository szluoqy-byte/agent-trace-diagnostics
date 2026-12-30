"""Human-readable export; the raw model output is exported separately unchanged."""

from .synthesis import (AGREEMENT_STATES, LEGACY_COMPARISON_ENGINES, SUPPORT_LABELS,
                        preferred_report, review_target)
from .modes import ENGINE_LABELS
from .lightweight import STRATEGY
from .review_policy import reviewed_report
from .engines.trace import ANALYSIS_KIND as PROCESS_QUALITY

REVIEW_LABELS = {"confirmed": "人工确认", "modified": "人工确认", "waived": "推荐采用", "not_applicable": "—", "rejected": "—"}
COMPARISON_LABELS = {
    "aligned": "同一步骤，各路均有原文引用",
    "same_step": "同一步骤，原文引用有缺口",
    "different": "关键步骤不同",
    "unresolved": "至少一路未定位",
    "incomplete": "部分引擎未完成",
    "succeeded": "业务成功",
}
INSTANCE_LABELS = {
    "manifest_active": "持续影响最终结果",
    "latent_active": "未修复",
    "clean_resolution": "已修复",
    "costly_resolution": "已修复，仍有资源代价",
    "exploration": "探索行为，已排除",
    "unknown": "状态待核验",
}


def legacy_step_summary(result, synthesis):
    """For text-only reports, lead with the diagnosis of the selected step."""
    if (synthesis.get("strategy") == STRATEGY or synthesis.get("critical_step") is None
            or synthesis.get("status") != "completed" or synthesis.get("diagnosis")):
        return None
    attribution = (preferred_report(result, synthesis) or {}).get("attribution") or {}
    if attribution.get("critical_step") == synthesis.get("critical_step"):
        return (attribution.get("summary") or "").strip()


def synthesis_lines(synthesis, step_summary):
    diagnosis = synthesis.get("diagnosis")
    if not diagnosis:
        return [step_summary or synthesis["summary"], ""]
    basis = synthesis.get("attribution_basis")
    heading = "主要根因" if basis else "根因"
    lines = [f"**{heading}**　{diagnosis.get('root_cause') or '待确认'}", ""]
    if basis:
        lines.append(f"- **判断依据**　{basis['reason']}")
        for factor in basis["factors"]:
            lines.append(f"- **其他因素**　#{factor['step']} {factor['explanation']}")
    for key, label in (("symptom", "问题现象"), ("issue_type", "问题类型"), ("module", "涉及模块")):
        if value := diagnosis.get(key):
            lines.append(f"- **{label}**　{value}")
    if chain := diagnosis.get("causal_chain"):
        events = [f"#{item['evidence']['step']} {item['event']}" for item in chain]
        lines.append("- **因果链路**　" + " → ".join(events))
    return [*lines, ""]


def markdown_report(trace, job, reviews, feedback=None):
    if job["result"].get("analysis_kind") == PROCESS_QUALITY:
        return quality_markdown(trace, job["result"])
    data = trace.get("data", {})
    messages = data.get("messages")
    step_count = len(messages) if messages is not None else None
    result, status, reasons = reviewed_report({"status": "completed", **job}, reviews, data)
    ai = result["attribution"]
    final = reviews[0]["data"] if reviews else review_target(result, step_count=step_count, outcome=data.get("outcome"))[0]
    step = final.get("critical_step")
    comparison = result.get("comparison") or {}
    runs = result.get("engine_runs") or {}
    lines = [f"# 天罗智能轨迹诊断 · {trace['title']}", ""]
    if data.get('outcome') in {'failed', 'succeeded'}:
        lines += ["分析时业务结果：" + ("失败" if data['outcome'] == 'failed' else "成功"), ""]
    if result.get("mode") == "demo":
        lines += ["历史合成数据，未运行模型。", ""]
    else:
        lines += [f"诊断模型：{result.get('model') or '未记录'}", ""]
        algorithm = result.get("algorithm") or ""
        if label := ENGINE_LABELS.get(algorithm.lower()):
            lines += [f"诊断引擎：{label}", ""]
        if algorithm == "CHIEF" and (agent := result.get("root_cause_agent")):
            lines += [f"根因 Agent：{agent}", ""]
    synthesis = result.get("synthesis") or {}
    step_summary = legacy_step_summary(result, synthesis)
    preferred_step = synthesis.get("critical_step")
    if reasons:
        lines += ["## 原诊断的归因核验提示", ""]
        for note in reasons:
            lines.append("- " + note["message"])
        lines.append("")
    if reviews or "critical_step" not in synthesis:
        lines += ["## 当前结论", "", final["summary"],
                  f"关键步骤：{f'#{step}' if step is not None else '未确定'} | 根因类别：{final['category']}",
                  f"结论状态：{REVIEW_LABELS.get(status, '建议复核')}", final.get("notes", ""), ""]
    if reviews:
        action = {"confirmed": "确认模型结论", "modified": "修正结论", "rejected": "已驳回"}[status]
        lines += [f"人工复核记录：{action}", ""]
    if "critical_step" in synthesis:
        lines += ["## 综合分析（复核前）" if reviews else "## 综合分析", "", *synthesis_lines(synthesis, step_summary)]
        if preferred_step is not None:
            label = ("一致关键步骤" if comparison.get("state") in AGREEMENT_STATES
                     else "模型候选步骤" if reviews else "综合关键步骤" if status == "waived" else "暂定关键步骤")
            lines += [f"{label}：#{preferred_step}", ""]
        else:
            lines += ["暂无有效候选步骤。", ""]
        if preferred_step is not None and synthesis.get("status") != "completed":
            lines += ["综合评估未完成，关键步骤依据已完成的引擎诊断。", ""]
        if source := synthesis.get("single_engine"):
            lines += [f"仅 {ENGINE_LABELS[source]} 提供了有效候选。", ""]
        if source := synthesis.get("explanation_source"):
            lines += [f"根因解释复用 {ENGINE_LABELS[source]} 的同一步分析。", ""]
        elif synthesis.get("explanation_status") == "explained":
            lines += ["根因解释由模型依据所选步骤和相关原文补充。", ""]
        if extras := synthesis.get("auxiliary_candidates"):
            steps = "、".join(f"#{item['step']}" for item in extras)
            lines += [f"上游辅助候选　{steps}（仅供回查，不参与选步）", ""]
        if not reviews:
            lines += [f"结论状态：{REVIEW_LABELS.get(status, '建议复核')}", ""]
    if deviation := (job.get("business_input") or {}).get("outcome_deviation", result.get("outcome_deviation")):
        lines += ["## 事后验收说明", "", *("> " + line for line in deviation.splitlines()), ""]
    lines += ["## 模型原始结论", "", ai["reasoning"]]
    for warning in result.get("warnings", []):
        lines += ["", "提示：" + warning]
    if comparison:
        lines += ["", "## 多路诊断对照" if len(runs) > 2 else "## 双路诊断对照", "", COMPARISON_LABELS[comparison["state"]], ""]
        if step_summary and step_summary != synthesis["summary"]:
            lines += ["原综合摘要　" + synthesis["summary"], ""]
        if synthesis.get("tie_break") == "model":
            lines += ["候选同分，采用有原文依据的模型推荐。" + synthesis["model_recommendation"]["reason"], ""]
        if (chronology := synthesis.get("chronology")) and preferred_step is not None:
            if origin := chronology.get("origin"):
                engines = "、".join(ENGINE_LABELS.get(name, name) for name in origin["engines"])
                lines += [f"{engines} 的中间记录都提到更早的步骤 #{preferred_step}。"
                          f"综合分析根据原文补充定位到这一步，原最早候选为 #{chronology['first_step']}。", ""]
            elif preferred_step == chronology["first_step"]:
                verified = (synthesis.get("verification") or {}).get("status")
                detail = ("补充核验未完成。" if verified in {"failed", "budget_exhausted"}
                          else "现有证据不足以排除这一步。")
                lines += [f"综合分析保留最早候选 #{preferred_step}。{detail}", ""]
            else:
                for skip in chronology["exceptions"]:
                    proof = (f"（修复步骤 #{skip['repair_step']}）" if "repair_step" in skip else
                             f"（核验步骤 #{skip['proof_step']}）" if "proof_step" in skip else "")
                    lines += [f"综合分析选择 #{preferred_step}，排除 #{skip['step']}。{skip['reason']}{proof}", ""]
        participants = comparison.get("engines", LEGACY_COMPARISON_ENGINES)
        for name, run in runs.items():
            label = ENGINE_LABELS.get(name, name)
            if run["status"] == "completed" and name not in participants:
                label += "（参考）"
            branch = result if name == comparison["primary"] else (run.get("report") or {})
            attribution = branch.get("attribution") or {}
            branch_step = attribution.get("critical_step")
            title = f"#{branch_step}" if branch_step is not None else "未定位"
            if assessment := (synthesis.get("assessments") or {}).get(name):
                lines.append(f"- {label} · {title} · 候选置信度 {SUPPORT_LABELS[assessment['support']]} · {assessment.get('reason', '')}")
                lines.append(f"  - {attribution.get('summary') or run.get('error', '')}")
            else:
                lines.append(f"- {label} · {title} · {attribution.get('summary') or run.get('error', '')}")
            if name in {"agentdebugx", "chief"} and branch is not result:
                lines.extend(evidence_lines(branch))
                lines.extend("  - 建议 " + item for item in attribution.get("fix_suggestions", []))
    otel = trace.get("data", {}).get("otel")
    if otel:
        lines += ["", "## OTel GenAI 来源", "", f"Trace ID：{otel['trace_id']}",
                  "原始 span 与逐消息来源映射保存在完整 JSON 导出中。"]
        for warning in otel.get("warnings", []):
            lines += ["", "导入提示：" + warning]
        for message in trace["data"]["messages"]:
            refs = message.get("source_refs", [])
            locations = [f"{r['span_id']} · {r['attribute']}" + (f"[{r['message_index']}]" if r.get("message_index") is not None else "") for r in refs]
            lines.append(f"- #{message['step']}：" + "；".join(locations))
    lines += ["", "## 引用证据", ""]
    chain = (synthesis.get("diagnosis") or {}).get("causal_chain", [])
    chain_lines = evidence_lines({"evidence": [item["evidence"] for item in chain]})
    lines.extend(dict.fromkeys(chain_lines + evidence_lines(synthesis) + evidence_lines(result)))
    summary = result.get("evidence_summary")
    if summary:
        lines += [f"引用来源：原文 {summary['original']} · 压缩视图 {summary['compressed']} · 未定位 {summary['unlocated']}。", "",
                  "来源定位只说明引文可追溯，不代表压缩内容或诊断语义已获人工确认。", ""]
    for trigger in result.get("triggers", []):
        lines += [f"### {trigger['id']} · #{trigger['step']} · {trigger.get('taxonomy_tag') or trigger['category']}", "", trigger["description"]]
        for key, label in (("commitment", "错误行为或环境异常"), ("reference", "相关约束或参考依据")):
            e = trigger[key]
            compressed = e.get("source_kind") == "compressed"
            locations = e.get("view_matches", [])
            where = (f"压缩视图 #{e['step']} · {locations[0]['tier']}（对照原始消息 #{e['step']}）" if compressed and locations else
                     f"原始输入 {e['source_id']}" if e.get("source_id") else f"原文 #{e.get('step')}")
            if not e.get("matched", True):
                where = "引用来源待核对"
            lines += [f"{label} · {where}：", "", *["> " + line for line in e["quote"].splitlines()], ""]
            if compressed and locations:
                location = locations[0]
                text = result.get("compression_views", {}).get(str(location["step"]), {}).get(location["tier"], "")
                lines += ["对应压缩视图：", "", *["> " + line for line in text.splitlines()], ""]
    if result.get("instances"):
        lines += ["", "## 错误生命周期", ""]
    for item in result.get("instances", []):
        state = INSTANCE_LABELS.get(item.get("error_state") or item.get("status"), "状态待核验")
        origin = item.get("qualified_origin_step", item["origin_step"])
        effective = f"#{origin}" if origin is not None else "未确定"
        lines += [f"- {item['id']} · 检测起点 #{item['origin_step']} · 有效起点 {effective}",
                  f"  状态：{state} · 影响最终结果：{'是' if item['terminal_relevant'] else '否'}",
                  "  " + item["explanation"]]
    if result.get("algorithm") != "CHIEF":
        lines += ["", "## 修复与验证建议", ""]
        suggestions = ai.get("fix_suggestions", [])
        lines += ["- " + text for text in suggestions] if suggestions else ["本次诊断未附带修复建议。可在任务详情查看改进建议，或在复核说明中补充验证计划。"]
    if feedback:
        lines += ['', '## 历史改进建议', '']
        data = feedback['result']
        if data.get('scope') == 'trace':
            basis = {'review': '人工复核', 'synthesis': '综合结论',
                     'provisional': '建议复核的暂定结论', 'diagnosis': '诊断结论'}[data['basis']]
            lines += [f"依据{basis}的关键步骤 #{data['critical_step']}。", '', data['evidence']['quote']]
            for item in data['suggestions']:
                lines += ['', f"### {item['problem']}", '', f"建议改动：{item['change']}",
                          f"回归验证：{item['verification']}"]
            if not data['suggestions']:
                lines += ['', '现有证据不足以提出具体改进建议。']
        else:
            lines += [f"基于模型原始诊断的关键步骤 #{data.get('critical_step')}。应用前请验证效果。", '',
                      data.get('hint_sentence', ''), '', data.get('narrative_summary', '')]
            for item in data.get('alternatives', []):
                lines += ['', f"### 替代候选 #{item.get('step')} · {item.get('taxonomy_tag', '')}", '',
                          item.get('reason', ''), '', item.get('hint_sentence', '')]
        lines += ['', f"生成模型：{data.get('model', '')}"]
        lines += ['', '建议生成用量：' + str(data.get('usage', {}))]
    lines += ["", "## 运行用量", "", str(result.get("usage", {}))]
    return "\n".join(lines)


def evidence_lines(report):
    lines = []
    for item in report.get("evidence", []):
        location = f"原文 #{item.get('step')}" if item.get("matched") else "未定位"
        if item.get("source_kind") == "task":
            location = "任务要求"
        lines.append(f"  - {location} · {item['quote']}")
    return lines


def quality_markdown(trace, report):
    quality = report["process_quality"]
    efficiency, recovery = quality["efficiency"], quality["recovery"]
    statuses = {"completed": "已评估", "partial": "仅评估部分调用",
                "insufficient": "证据不足", "not_applicable": "未记录工具异常"}
    verdicts = {"appropriate": "恢复合理", "needs_improvement": "可改进",
                "insufficient": "证据不足", "not_assessed": "未纳入评估"}
    efficiency_label = ("模型评估未完成" if efficiency.get("model_unassessed") and not efficiency["assessed_calls"]
                        else statuses[efficiency["status"]])
    lines = [f"# 天罗智能轨迹诊断 · {trace['title']}", "",
             "业务结果：成功", f"过程质量评估：{report['algorithm']}", f"评估模型：{report['model']}", "",
             "## 执行效率", "", f"{efficiency_label} · "
             f"全轨迹覆盖 {efficiency['assessed_calls']} / {efficiency['tool_calls']} 次调用"]
    candidates = efficiency.get("candidate_calls")
    if candidates is None and efficiency.get("model_unassessed") is not None:
        candidates = efficiency["assessed_calls"] + efficiency["model_unassessed"]
    if candidates:
        lines.append(f"本轮候选完成 {efficiency['assessed_calls']} / {candidates} 次")
    if count := efficiency.get("model_unassessed"):
        lines.append(f"{count} 次调用未获得可核验的模型评估。")
    if count := efficiency.get("model_invalid_json"):
        lines.append(f"其中 {count} 次因模型响应无法解析为 JSON。")
    if efficiency["score"] is not None:
        lines.append(f"已采集工具调用效率：{efficiency['score']:.0%}")
    if delivery_detail := efficiency.get("delivery"):
        reasons = {
            "completion_reference": "完成事件引用的 assistant 消息", "assistant_event": "本轮 assistant 消息",
            "agent_output": "根 Agent 输出", "model_output": "本轮模型输出",
            "no_candidate": "未找到本轮的交付候选", "empty": "候选内容为空",
            "external_reference": "外部正文未随轨迹采集", "missing_reference": "完成事件引用的消息未在本轮找到",
            "ambiguous_reference": "消息引用无法唯一定位", "ambiguous_scope": "交付归属不明确",
            "ambiguous_output": "同一次调用返回多个候选，无法确认实际采用的输出",
            "prior_turn": "候选输出来自之前的交互轮次", "failed_output": "候选输出失败或被拦截",
            "intermediate": "候选仍处于未完成阶段", "later_tool": "候选之后还有工具活动，缺少后续交付",
        }
        lines.append(f"交付识别：{reasons.get(delivery_detail['reason'], '请核对原始轨迹')}")
        if source := delivery_detail.get("evidence"):
            lines.append(quality_location(source))
    if (coverage := efficiency.get("coverage")) and efficiency["status"] != "completed":
        delivery = {"available": "已采集", "missing": "未识别到可评估的交付", "partial": "交付内容仅部分纳入证据"}
        lines.append(f"最终交付：{delivery[coverage['delivery']]} · "
                     f"完整入参和结果 {coverage['complete_calls']} 次 · "
                     f"缺入参 {coverage['missing_arguments']} 次 · 缺结果 {coverage['missing_result']} 次 · "
                     f"超出选择范围 {coverage['outside_budget']} 次")
        if coverage.get("unexpanded_payload") is not None:
            inspected = coverage.get("inspected_calls", efficiency["tool_calls"] - coverage["unexpanded_payload"])
            lines.append(f"尝试读取正文 {inspected} 次 · 因读取预算未读取 {coverage['unexpanded_payload']} 次")
        elif coverage.get("inspected_calls") is not None:
            lines.append(f"尝试读取正文 {coverage['inspected_calls']} 次")
        if "truncated_payload" in coverage and "unavailable_payload" in coverage:
            lines.append(f"超出评估长度预算 {coverage['truncated_payload']} 次 · "
                         f"归档正文或引用未能完整读取 {coverage['unavailable_payload']} 次")
        elif coverage["partial_payload"]:
            lines.append(f"报文超限或引用未展开 {coverage['partial_payload']} 次")
    if efficiency["status"] in {"completed", "partial"} and not efficiency["findings"]:
        lines.append("本次评估范围内未发现明确可避免的调用。")
    lines.extend(quality_evidence_lines(efficiency["findings"], verdicts))
    label = "仅评估部分异常" if recovery["status"] == "partial" else statuses[recovery["status"]]
    if recovery.get("model_unassessed") and not recovery["assessed_errors"]:
        label = "模型评估未完成"
    lines.extend(["", "## 异常恢复", "", f"{label} · "
                  f"已评估 {recovery['assessed_errors']} / {recovery['error_calls']} 次已记录工具异常"])
    if count := recovery.get("model_invalid_json"):
        lines.append(f"{count} 次异常因模型响应无法解析为 JSON 未完成评估。")
    if recovery["error_calls"]:
        counts = {key: sum(item["verdict"] == key for item in recovery["assessments"]) for key in verdicts}
        counts["not_assessed"] += max(0, recovery["error_calls"] - len(recovery["assessments"]))
        lines.append(" · ".join(f"{title} {counts[key]} 次" for key, title in verdicts.items()))
    if recovery["score"] is not None:
        lines.append(f"工具异常恢复合理率：{recovery['score']:.0%}")
    lines.extend(quality_evidence_lines(recovery["assessments"], verdicts))
    return "\n".join(lines) + "\n"


def quality_evidence_lines(findings, verdicts):
    lines = []
    for finding in findings:
        verdict = verdicts.get(finding.get("verdict"))
        label = f"**{verdict}** · " if verdict else ""
        lines.extend(["", f"- {label}{finding['reason']}"])
        if finding["suggestion"]:
            lines.append(f"  - 建议 {finding['suggestion']}")
        for ref in finding["evidence"]:
            lines.append(quality_location(ref))
    return lines


def quality_location(ref):
    step = f" · 诊断步骤 #{ref['step']}" if ref["step"] is not None else ""
    return f"  - 调用 #{ref['call_number']} {ref['title']} · Span ID `{ref['span_id']}`{step}"
