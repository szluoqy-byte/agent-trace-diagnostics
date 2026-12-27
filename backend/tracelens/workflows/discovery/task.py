"""Freeze one primary issue per supported diagnosis. This stage never requests advice."""

from uuid import uuid4

from tracelens.workflows.issue_model import improvement_model
from .grouping import discover

DISCOVERY = 'diagnosis-issues-v1'
ADVICE = 'issue-advice-v1'

RULES = {
    'zh': (
        '\n归组和标题的事实依据限于诊断 summary、关键步骤 quote 与提供的诊断事件链 diagnosis_path。任务说明只交代目标，不能证明实际行为。'
        '输入是局部证据。没有提及某项动作，不代表该动作没有发生。不要把猜测的原因、缺少的防护措施或建议改动写成事实。'
        '标题只写可核实的失败机制，去掉仅属于该条轨迹的名称、编号和交付物。'
        '仅当各条诊断支持相同触发条件、错误行为和具体干预位置，才跨任务合并。相同的结束状态不构成机制。'
        '合并多条或复用历史组时，必须在 basis 中说明共同的触发、错误行为和可同时干预的具体环节（最多 240 字）。'
        '需要分别排查不同环节才能确认共因时，保留独立的具体问题。若只能观察到结束状态、缺少故障行为，则放入 unassigned_ids。'
    ),
    'en': (
        '\nGround assignments and labels in the summary, step quote and supplied diagnosis_path. Task text is the goal. '
        'These are partial observations. Absence from an excerpt never proves an action did not occur. Do not assert '
        'speculative causes, missing safeguards or proposed fixes as facts. Label the observed mechanism without '
        'case-specific names, numbers or deliverables. Merge across topics when the trigger, faulty behavior and '
        'intervention point match. A shared end state is insufficient. For multiple members or reuse, basis must describe '
        'the common trigger, faulty action and specific shared intervention point in at most 240 characters. Keep distinct '
        'causes separate. If only a terminal state is known and no faulty behavior is identifiable, leave it unassigned.'
    ),
}


async def discover_issues(agent, settings, prior):
    # Retain the acceptance analysis for humans and for scoped advice. Feeding
    # it back into grouping can turn an outcome hypothesis into a new cause.
    cases = {s['id']: {k: v for k, v in s.items() if k != 'outcome_deviation'} for s in agent['samples']}
    tested = dict(prior.get('tested', {}))
    async with improvement_model(settings, operation='issue_discovery') as model:
        groups, unassigned, failed, error = await discover(
            model, agent['agent']['name'], cases, prior, history=agent.get('catalog', ()), tested=tested,
            rules=RULES[model.language])
    for group in groups:
        # G1 is only a model-local identifier. Cross-run reuse requires the model
        # to assign a diagnosis to a supplied, same-Agent historical mechanism.
        if 'issue_key' not in group:
            group['issue_key'] = 'issue-' + uuid4().hex
    return {
        'status': ('partial' if groups or unassigned else 'failed') if failed else 'completed',
        'groups': groups, 'unassigned_ids': unassigned, 'failed_ids': failed, 'tested': tested,
        'usage': model.usage, **({'error': error} if error else {}),
    }
