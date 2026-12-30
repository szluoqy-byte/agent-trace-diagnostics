"""Check support for a proposed step without changing the original attribution."""

import re

from .synthesis import review_target


# Read execution output only. Replayed prompts can contain examples of errors or calls.
_SECTION = re.compile(r"(?m)^\[([^\]\n]{1,48})\]\s*$")
_ERROR = re.compile(r"(?i)^(?:error\b|failure\b|failed\b|aborted\b|timeout\b|异常|报错|执行失败|执行中断|超时)"
                    r'|"success"\s*:\s*false|"status"\s*:\s*"(?:failed|error|aborted)"')
_CALL = re.compile(r'(?i)"(?:tool_calls?|function_call|function)"\s*:|\b(?:call|invoke|handoff|delegate)\b|调用|委托|转交')
_OK = re.compile(r'(?i)^(?:success(?:ful)?\b|ok\b|执行成功|调用成功)|"success"\s*:\s*true')
_MODEL = re.compile(r"(?i)\b(?:llm|model|rate limit|token limit|quota exceeded)\b|模型|限流|上下文长度")
_EXTERNAL = re.compile(r"(?i)\b(?:http [45]\d\d|connection reset|gateway|network|dns|broken pipe)\b|网络|网关|连接中断")


def observation(message):
    """Reduce a bounded part of the event to observable status, never infer from user text."""
    if message.role not in ('assistant', 'tool'):
        return '', False
    text = message.content.strip()
    if text.startswith('[Span]'):
        parts = _SECTION.split(text)
        sections = dict(zip(parts[1::2], parts[2::2]))
        error = sections.get('Error', '').strip()
        finish = sections.get('Finish reason', '').strip().lower()
        if error or finish in {'error', 'aborted', 'failed', 'cancelled', 'timeout', 'content_filter'}:
            return (error or finish)[:1024], True
        text = sections.get('Output', '').strip()
    text = text[:2048]
    return text, message.role == 'tool' and bool(_ERROR.search(text))


def layer(message, text, failed):
    if failed and _MODEL.search(message.name + ' ' + text):
        return '模型服务'
    if failed and _EXTERNAL.search(text):
        return '外部依赖'
    if message.role == 'tool':
        return '工具执行'
    if message.role == 'assistant' and not failed:
        return 'Agent 决策'
    return '执行环境'


def check_attribution(trace, report):
    """Attach prompts for evidence review. A warning can withhold, never grant, a waiver."""
    messages = trace.messages
    comparison = report.get('comparison') or {}
    target = review_target(report, step_count=len(messages), outcome=trace.outcome)[0] if report.get('attribution') else {}
    step = target.get('critical_step')
    notes = []

    def warn(code, message, *steps):
        notes.append({'code': code, 'message': message, 'steps': list(steps)})

    location = None
    if type(step) is not int or not 0 <= step < len(messages):
        warn('missing_step', '缺少能回查原文的关键步骤，请先核对失败发生的位置。')
    else:
        root = messages[step]
        text, failed = observation(root)
        location = layer(root, text, failed)
        if comparison.get('state') in {'aligned', 'same_step'}:
            # Several members may share a single observation. This is not independent agreement.
            selections = [report.get('root_selection') or {}]
            selections.extend((run.get('report') or {}).get('root_selection') or {}
                              for run in (report.get('engine_runs') or {}).values())
            if any(s.get('changed') or s.get('original_cited') is False for s in selections):
                warn('shared_review', '引擎经补充核对后指向同一步，请核实补充证据及原始定位。', step)
        if comparison.get('state') == 'same_step':
            warn('incomplete_evidence', '引擎定位一致，但部分引擎没有匹配到该步骤的原文。', step)
        if comparison.get('state') == 'aligned' and (report.get('synthesis') or {}).get('status') != 'completed':
            warn('incomplete_synthesis', '引擎定位一致，综合分析未完成。请核对该步骤与交付偏差的关系。', step)
        if not failed and root.role == 'assistant' and _CALL.search(text):
            later = []
            for event in messages[step + 1:]:
                detail, error = observation(event)
                if error:
                    later.append(event.step)
                    if len(later) == 1:
                        location = layer(event, detail, True)
                    if len(later) == 3:
                        break
            if later:
                warn('later_failure', '调用之后另有执行异常。请核对调用本身是否违反要求，或交付是否因后续异常中断。', step, *later)
        if failed and root.role == 'tool' and root.name:
            for event in messages[step + 1:]:
                if event.role == 'tool' and event.name == root.name:
                    detail, error = observation(event)
                    if not error and _OK.search(detail):
                        warn('possible_recovery', '同名工具后来返回成功。请确认是否为同一操作，以及原异常是否仍影响交付。', step, event.step)
                        break
    return {'version': 1, 'layer': location, 'notes': notes, 'needs_review': bool(notes)}
