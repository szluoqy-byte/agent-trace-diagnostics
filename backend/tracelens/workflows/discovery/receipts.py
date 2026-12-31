"""Find omitted repeated contract failures in independently recorded tool receipts."""

import json
import re
from collections import defaultdict

from .ambiguity import REPEAT
from .raw import FAILED_STATUS
from .scope import clipped


# Only recall directly rejected actions. Timeouts, access denial, generic
# status codes and unsuccessful searches do not establish a contract error.
CONTRACT = re.compile(
    r'\b(?:invalid|unexpected|missing|unknown|unsupported|required) (?:\w+ ){0,2}(?:argument|parameter|field|keyword)s?\b'
    r'|\b(?:typeerror|validationerror|schema error|syntaxerror|parse error|parsing failed)\b'
    r'|\b(?:not|cannot|failed to|unable to|no valid) (?:\w+ ){0,3}pars(?:ed|e)\b'
    r'|(?:参数|字段|格式)(?:错误|无效|缺失|不合法)|无法解析|解析失败', re.I)
SPECIFIC = re.compile(r'(?:argument|parameter|field|参数|字段)\s*[:=]?\s*[`"\x27“][^"`\x27”]+[`"\x27”]', re.I)


def _signature(text):
    if not text or len(text) > 2048:
        return ''
    if text.startswith('{'):
        try:
            obj = json.loads(text)
        except (ValueError, RecursionError):
            return ''
        if not isinstance(obj, dict) or (not obj.get('error') and str(obj.get('status')).lower()
                                         not in ('error', 'failed', 'failure', 'exception')):
            return ''
        text = str(obj.get('error') or obj.get('message') or '')
    if not CONTRACT.search(text):
        return ''
    return ' '.join(text.split())


def episodes(messages):
    """Count one receipt per action, within one user turn, with no intervening recovery."""
    attempts = defaultdict(list)
    action = None
    for i, m in enumerate(messages):
        role = m.get('role')
        if role == 'assistant':
            action = i if (m.get('content') or '').strip() else None
            continue
        if role not in ('tool', 'user'):
            continue
        paired = role == 'tool' and action is not None and i - action <= 2
        key = _signature(m['content'].strip()) if paired else ''
        if key:
            if attempts[key] and action - attempts[key][-1][1] > 4:
                attempts[key] = []
            attempts[key].append((action, i))
            if len(attempts[key]) == (2 if SPECIFIC.search(key) else 3):
                yield key, tuple(attempts[key])
        elif role == 'user' or not FAILED_STATUS.search(m['content'][:1024]):
            attempts.clear()
        action = None


def candidate(source, messages, steps, known, language):
    anchors = {n for pair in steps for n in pair}
    existing = [s for s in known if s['step'] in anchors and
                (REPEAT.search(s.get('category', '')) or CONTRACT.search(s.get('category', '')))]
    if len(existing) > 1:
        return None
    action, receipt = steps[-1]
    first = steps[0][1]
    if existing:
        case = existing[0]
    else:
        slot = max((s['slot'] for s in known), default=0) + 1
        case = dict(id=f"{source['ref']}-{slot}", slot=slot, trace_id=source['trace_id'],
                    source_digest=source['digest'], title=source['title'], job_id=None, review_id=None,
                    source='raw', outcome=source['outcome'], quote_kind='matched',
                    step=action, quote=messages[action]['content'].strip()[-320:],
                    support_step=receipt, support_quote=messages[receipt]['content'].strip()[:320],
                    category='重复调用' if language == 'zh' else 'Repeated invocation',
                    summary=(f'步骤 {first} 和 {receipt} 均有调用格式或参数被拒的回执。' if language == 'zh'
                             else f'Calls rejected for syntax or argument errors at steps {first} and {receipt}.'))
    context = [{'step': i, 'role': messages[i]['role'], 'text': messages[i]['content'].strip()[-230:]}
               for i in range(steps[0][0], receipt + 1) if i != case['step']]
    return {**case, 'context': context, 'eligible_steps': [n for step in steps[1:] for n in step],
            'execution_facts': {'action_steps': [a for a, _ in steps], 'rejection_steps': [b for _, b in steps],
                                'same_rejection': clipped(_signature(messages[receipt]['content'].strip()), 240)}}


FOCUS = {
    'zh': ('只核对动作提交、拒绝回执和再次提交的先后顺序。execution_facts 是从完整轨迹逐步匹配到的事实。'
           'action_steps 是不同动作，rejection_steps 是一一对应的拒绝步骤。核对收到同一拒绝后，'
           '是否仍重复同一类无效提交。只核实调用协议层的重复损耗，不判断内容能否完成业务。'
           '若拒绝原因不同、主动调整了失败的调用约定、合理等待或只是同次失败的多份副本，则不能合并。'
           'at 只能取本条 eligible_steps 中的后续尝试或对应回执。'),
    'en': ('Check attempts and parser or tool receipts in order. Repeated invalid submissions after the same '
           'explicit contract rejection can establish wasted actions without proving failed delivery. '
           'Do not group reasonable adaptations, polling or copies of one failure.'),
}
