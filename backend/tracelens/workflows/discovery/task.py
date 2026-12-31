"""Combine supported diagnoses with checked behavioral observations for one release."""

import asyncio
from uuid import uuid4

from tracelens.model_runtime.errors import ModelError
from tracelens.quality import call_evidence
from tracelens.observability import log_exception
from .raw import controls, distinct_members, extract

from tracelens.workflows.issue_model import improvement_model
from .fusion import anchor, fuse
from .grouping import discover
from .reconsider import reconsider
from .verification import verify
from .subsets import verify_subsets
from .ambiguity import challenge
from .recovery import recover

DISCOVERY = 'diagnosis-issues-v1'
ADVICE = 'issue-advice-v1'

RULES = {
    'zh': (
        '\n归组和标题的事实依据限于诊断 summary、关键步骤 quote 与提供的诊断事件链 diagnosis_path。任务说明只交代目标，不能证明实际行为。'
        '候选的 example 和 rationale 仅用于核对机制，不能作为当前待判断轨迹的事实。'
        '输入是局部证据。没有提及某项动作，不代表该动作没有发生。不要把猜测的原因、缺少的防护措施或建议改动写成事实。'
        '标题只写可核实的失败机制，去掉仅属于该条轨迹的名称、编号和交付物。'
        '逐条检查新建的组与已有候选能否通过同一个具体修改解决。语义相同且只在业务对象、参数名称、表述上有差异时复用原组。'
        '每条有明确独立错误行为的诊断都应保留为问题，即使与其他诊断无法合并。'
        '仅当各条诊断支持相同触发条件、错误行为和具体干预位置，才跨任务合并。相同的结束状态不构成机制。'
        '合并多条或复用历史组时，必须在 basis 中说明共同的触发、错误行为和可同时干预的具体环节（最多 240 字）。'
        '需要分别排查不同环节才能确认共因时，保留独立的具体问题。若只能观察到结束状态、缺少故障行为，则放入 unassigned_ids。'
    ),
    'en': (
        '\nGround assignments and labels in the summary, step quote and supplied diagnosis_path. Task text is the goal. '
        'Use candidate examples and rationales only to compare mechanisms, never as evidence about a new case. '
        'These are partial observations. Absence from an excerpt never proves an action did not occur. Do not assert '
        'speculative causes, missing safeguards or proposed fixes as facts. Label the observed mechanism without '
        'case-specific names, numbers or deliverables. Merge across topics when the trigger, faulty behavior and '
        'intervention point match. A shared end state is insufficient. For multiple members or reuse, basis must describe '
        'the common trigger, faulty action and specific shared intervention point in at most 240 characters. Keep distinct '
        'causes separate. Reuse a matching mechanism across different tasks, expressions or argument names. '
        'Preserve concrete individual faults even without a match. If only a terminal state is known and no faulty behavior is identifiable, leave it unassigned.'
    ),
}


BEHAVIOR = {
    'zh': ('\nraw 是从原始轨迹中提取的行为证据。对 raw 按可验证的过程问题归组，可结合 support_quote，'
           '无需推断业务失败或定位根因。失败、成功和未知可有相同过程缺陷。保留业务结论，标题不得将未知影响写成事实。'
           '短执行可直接提供完整原文，不一定有解释性摘要。按目标与实际输入、输出和已记录行为判断，单纯正常记录放到 unassigned_ids。'
           '先将每个来源还原为约束、实际操作、可见状态变化和首次偏差位置。按操作比较，先跨来源检查有无同类，再定单例。'
           '一方有完整诊断、另一方仅有原始记录时，若相同操作偏差和修复点可证，无需诊断文本、业务后果完全相同。'
           '先比较引文支持的首次偏差位置和数据流向。上游输入已经异常与本环节处理错误必须分开。'
           '合并依据只写全部成员共有的可见行为，不能把某一条的内部细节推断到其他成员。'
           '排除正常控制、已无损恢复、只有相似报错或没有行为证据的情况。'
           '多次查询以辨认目标不构成用错对象。只归入确实依错误数据采取行动的成员，或另有明确违规的动作。'
           '已完成操作没有附加说明不等于未交付。每个编号对应一个独立观察。'),
    'en': ('\nFor raw observations, group demonstrable process defects across outcomes, considering support_quote. '
           'Brief executions may contain only direct evidence. Compare actual inputs and results with the goal. Leave normal records unassigned. '
           'Normalize each source into constraints, operation and visible transition. Compare across sources before '
           'declaring a singleton. The same evidenced action and fix may have different known consequences. '
           'Compare the earliest divergence in the quotes. Separate incorrect inputs from incorrect processing. '
           'Do not project one case’s internal details onto others. Do not assume business failure or claim root causes. Exclude normal safeguards, harmless recovery and '
           'isolated messages. Lookups to identify a target are normal. Require an action relying on the wrong data '
           'or a separate proven violation. A terse response need not negate a completed action. One ID is one observation.'),
}


async def discover_issues(agent, settings, prior, *, loader=None, checkpoint=None):
    sources = agent.get('raw_sources', [])
    completed = dict(prior.get('observations', {}))
    state = prior.get('_discovery', {})
    async with improvement_model(settings, operation='issue_discovery') as model:
        model.discovery_state = state

        async def save(*, force=False):
            if checkpoint:
                await checkpoint({**prior, '_discovery': state, 'observations': completed, 'usage': model.usage},
                                 force=force)

        model.discovery_checkpoint = save
        try:
            supplemental = {s['trace_id'] for s in sources if s.get('diagnosis_digest')}
            diagnoses = {s['trace_id']: anchor(s) for s in agent['samples']
                         if s['source'] != 'raw' and s['trace_id'] in supplemental}
            hints = agent.get('call_evidence', {})
            await extract(model, sources, loader, completed, diagnoses, hints)
            await fuse(model, diagnoses, completed, hints)
            # Ordering must be independent of how requests were split or resumed.
            samples = [*agent['samples'], *(s for src in sources
                       for s in completed.get(src['trace_id'], {}).get('samples', []))]
            outcome = await _group(agent, model, prior, samples, controls(sources, completed),
                                   completed=completed, loader=loader)
        except ModelError as exc:
            outcome = {**prior, 'status': 'failed', 'error': str(exc)}
        except (asyncio.CancelledError, Exception):
            try:
                await save(force=True)
            except Exception as exc:
                log_exception("discovery.checkpoint_failed", exc)
            raise
        if outcome['status'] != 'completed':
            outcome['_discovery'] = state
        if sources:
            outcome['observations'] = completed
        return {**outcome, 'usage': model.usage}


async def _group(agent, model, prior, samples, counterexamples, *, completed=None, loader=None):
    # Retain the acceptance analysis for humans and for scoped advice. Feeding
    # it back into grouping can turn an outcome hypothesis into a new cause.
    cases = {s['id']: {k: v for k, v in s.items() if k != 'outcome_deviation'} for s in samples}
    # A diagnosis can participate even with review warnings. A new, disputed AI singleton
    # without an aligned path needs independent support before it can become an issue.
    dual = {s['trace_id'] for s in agent.get('raw_sources', []) if s.get('diagnosis_digest')}
    established = {ref for group in prior.get('groups', []) for ref in group['member_ids']}
    for case in cases.values():
        if (case['id'] not in established and case.get('source') == 'ai_unsettled' and not case.get('diagnosis_path')
                and case.get('trace_id') in dual):
            case['check_primary'] = True
    assisted = 'call_evidence' in agent
    signals = agent.get('signals', [])
    if assisted:
        hints = agent['call_evidence']
        signals = call_evidence.project(hints, samples)
        for case in cases.values():
            if facts := call_evidence.context(hints, case):
                case['call_context'] = facts
    tested = dict(prior.get('tested', {}))
    rules = RULES[model.language]
    if any(s['source'] == 'raw' for s in samples):
        rules += BEHAVIOR[model.language]
    if assisted and signals:
        rules += ('\ncall_context 是引文所在步骤的调用对照。频次、相同错误或相同终态都不能作为归组依据。'
                  '核对各自的输入、动作、返回和恢复情况。只有共同的具体偏差和干预位置才能合并。'
                  if model.language == 'zh' else
                  '\nUse call_context only to check recovery and compare exact cited steps. Shared errors, counts '
                  'and outcomes cannot justify merging. Require the same specific faulty action and intervention.')
    # A lone observation with no existing issue has no comparison to make. Its
    # independent evidence check still runs and determines whether it can be published.
    if (len(cases) == 1 and samples[0]['source'] == 'raw' and not samples[0].get('verbatim')
            and not agent.get('catalog')
            and not prior.get('groups') and not prior.get('unassigned_ids')):
        sample = samples[0]
        key = 'issue-' + uuid4().hex
        groups = [{'id': 'G1', 'label': sample['summary'], 'priority': 'medium', 'issue_key': key,
                   'member_ids': [sample['id']], 'representative_ids': [], 'provisional': True}]
        tested[sample['id']] = [key]
        unassigned, failed, error = [], [], None
    else:
        groups, unassigned, failed, error = await discover(
            model, agent['agent']['name'], cases, prior, history=agent.get('catalog', ()), tested=tested,
            rules=rules)
    reviews, objections = {}, []
    if not failed:
        fallback = {}
        if agent.get('raw_sources'):
            distinct_members(groups, cases, unassigned, prior)
        if agent.get('mode', 'update') == 'update' or (agent.get('raw_sources') and not prior.get('groups')):
            fallback = await reconsider(model, agent['agent']['name'], cases, groups, unassigned, prior, rules,
                                        history=agent.get('catalog', ()))
        reviews, objections = await verify(
            model, cases, groups, unassigned, signals, prior, fallback=fallback, check_events=not assisted,
            counterexamples=counterexamples)
        if agent.get('raw_sources') and not agent.get('catalog'):
            excluded = await challenge(model, cases, groups, unassigned, objections, prior)
            await verify_subsets(model, cases, groups, unassigned, objections, tested, signals,
                                 counterexamples, excluded=excluded)
            if not prior.get('groups') and not prior.get('unassigned_ids'):
                excluded.update(i for o in objections for i in o['ids']
                                if o.get('kind') == 'individual' or o['roles'].get(i) == 'recovered')
                await recover(model, agent['raw_sources'], completed, loader, cases, groups, unassigned,
                              tested, signals, counterexamples, excluded, agent.get('call_evidence'))
    objections.extend(item for item in prior.get('objections', []) if item.get('kind') == 'individual'
                      and set(item['ids']) <= set(unassigned))
    return {
        'status': ('partial' if groups or unassigned else 'failed') if failed else 'completed',
        'groups': groups, 'signal_reviews': reviews, 'objections': objections,
        'unassigned_ids': unassigned, 'failed_ids': failed, 'tested': tested,
        'usage': model.usage, **({'error': error} if error else {}),
    }
