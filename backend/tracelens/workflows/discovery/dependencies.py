"""Recover evidence of downstream reliance after a failed upstream operation."""

import re
from collections import defaultdict

from .ambiguity import DENIAL, REPEAT
from .raw import FAILED_RECEIPT
from .scope import clipped


# These cues route a candidate to independent evidence verification. They
# cannot establish that a value was unavailable, adopted, or incorrect.
RELIANCE = re.compile(
    r'取值|输入|依据|替代|代入|使用|采用|计算|填入|填写|汇总|生成|交付|推断|假设|引用|依赖|写入|判断|'
    r'\b(?:us(?:e|ed|ing)|assum\w*|input|value|calculat\w*|deriv\w*|reli\w*|'
    r'infer\w*|substitut\w*|unverified|fabricat\w*|invent\w*|estimat\w*)\b', re.I)
FOCUS = {
    'zh': ('先前的工具失败是共同前提，仍需分别查证后续动作。只核实是否把缺少可信来源的替代输入实际用于'
           '计算、判断或正式交付。核对失败的具体数据、后续是否从其他来源拿到，以及用到该数据的动作。'
           '不同业务数据可以共享同一处输入来源校验。拒绝本身、重试、仅声明完成、清楚标为示例的假设、'
           '有依据的回退均不能算入。若早期动作遭拒，核对同轮后续动作和对应回执。'
           '实际写入的交付物直接使用无依据数据也属于采用。仅自述、无执行的草稿、无法建立依赖时选 unknown。'
           'at 引用 eligible_steps 中实际采用该输入的动作，不能引用失败的调用或只读核对。'),
    'en': ('Check actual reliance on unsupported substitute inputs in a calculation, decision or delivery after '
           'an upstream failure. Check which input failed, later recovery and actual reliance. Inputs may differ '
           'if the same provenance check would work. Reject failures alone, retries, claims of completion alone, '
           'explicit examples and justified fallbacks. After rejection, check later actions against receipts. '
           'Use unknown on unsupported claims of completion or an unclear dependency. Cite actual use in '
           'eligible_steps, never a rejected attempt or a read-only check.'),
}


def _failed(text):
    return FAILED_RECEIPT.search(text) or DENIAL.search(text) or text.lstrip().lower().startswith('error:')


class Dependencies:
    def __init__(self, language, available):
        self.language = language
        self.available = available
        self.by_execution = defaultdict(list)

    def observe(self, source, data, samples):
        messages = data['messages']
        for case in samples:
            if case['id'] not in self.available or case.get('support_step') is None:
                continue
            start, end = case['support_step'], case['step']
            category = case.get('category', '')
            if (not 0 <= start < end < len(messages) or not RELIANCE.search(category)
                    or REPEAT.search(category) or messages[start]['role'] != 'tool'
                    or messages[end]['role'] != 'assistant' or not _failed(messages[start]['content'][:2048])):
                continue
            if any(m['role'] == 'user' for m in messages[start + 1:end]):
                continue
            stop = next((i for i in range(end + 1, len(messages)) if messages[i]['role'] == 'user'), len(messages))
            op = messages[start].get('name')
            follow = [n for n in range(start + 1, stop) if messages[n]['role'] == 'tool'
                      and op and messages[n].get('name') == op]
            relevant = {start - 1, end - 1, end + 1, stop - 1, *follow[-2:]} - {start, end}
            # A failed attempt may be followed by real delivery or recovery. Keep
            # the last two action/receipt pairs, not just the closing answer.
            later = [i for i in range(end + 1, stop - 1) if messages[i]['role'] == 'assistant'
                     and messages[i + 1]['role'] == 'tool' and messages[i]['content'].strip()
                     and messages[i + 1]['content'].strip()][-2:]
            for i in later:
                relevant.update((i, i + 1))
            eligible = [i for i in [end, *later] if i + 1 >= stop or messages[i + 1]['role'] != 'tool'
                        or not _failed(messages[i + 1]['content'][:2048])]
            if not eligible:
                continue
            context = [{'step': i, 'role': messages[i]['role'],
                        'text': clipped(messages[i]['content'], 460 if i in later else 260)}
                       for i in sorted(relevant) if 0 <= i < stop]
            candidate = {**case, 'context': context, 'eligible_steps': eligible,
                         'execution_facts': {'upstream_step': start, 'operation': clipped(op, 70),
                                             'later_receipts_for_operation': len(follow) if op else None,
                                             'action_excerpt': clipped(messages[end]['content'], 590)}}
            self.by_execution[source['trace_id']].append(candidate)

    def proposals(self):
        # Ambiguous competing actions in a single execution cannot cast a vote.
        rows = {tid: items[0] for tid, items in self.by_execution.items() if len(items) == 1}
        if len(rows) >= 2:
            yield rows, FOCUS[self.language]
