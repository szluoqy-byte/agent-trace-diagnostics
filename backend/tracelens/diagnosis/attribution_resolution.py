"""Verify what a second candidate contributes to a *fixed* synthesis, using execution records."""

from dataclasses import dataclass
import json
import re

from tracelens.trajectories.deepagent_observations import observed_empty_result
from tracelens.trajectories.diagnostic_content import obj

from .review_evidence import (_delegated_link, _error, _quotes_failure, _same_failure,
                              anchored, matches)


@dataclass(frozen=True)
class Relation:
    reason: str
    effect: str


SAME_EVENT = Relation("两处记录可核对到同一次执行或同一请求的重复失败。", "记录了同一故障的另一次表现。")
SAVED_CHAIN = Relation("综合分析的因果链同时引用了两个步骤的原文。", "已列入同一条因果链。")
_CANCEL = re.compile(r"\b(?:abort(?:ed)?|cancell?ed)\b|中断|取消", re.I)


def _receipt(messages, step, other, selected, alternative):
    """One structured call and its failed receipt. Reject re-used IDs and parallel calls."""
    action, result = sorted((step, other))
    request, response = messages[action], messages[result]
    if (request.get("role") != "assistant" or response.get("role") != "tool"
            or '"tool_calls"' not in request["content"] or '"tool_call_id"' not in response["content"]):
        return
    calls = obj(request["content"]).get("tool_calls")
    body = obj(response["content"])
    key = body.get("tool_call_id")
    if not (isinstance(key, str) and key.strip() and isinstance(calls, list) and len(calls) == 1
            and obj(calls[0]).get("id") == key):
        return
    name = obj(obj(calls[0]).get("function")).get("name")
    if name and response.get("name") and name != response["name"]:
        return
    if (body.get("success") is True or body.get("status") in ("ok", "success", "completed")
            or not (body.get("error") or body.get("success") is False
                    or body.get("status") in ("failed", "error", "aborted", "timeout"))):
        return
    refs = {step: selected, other: alternative}
    # A plan in the assistant text is not evidence of the submitted call.
    literal = re.escape(json.dumps(key, ensure_ascii=False))
    if not (any(re.search(r'"id"\s*:\s*' + literal, ref["quote"]) for ref in refs[action])
            and any(re.search(r'"tool_call_id"\s*:\s*' + literal, ref["quote"])
                    and re.search(r'"(?:error|success|status)"\s*:', ref["quote"]) for ref in refs[result])):
        return
    for i, message in enumerate(messages):
        if action < i < result and message.get("role") in ("user", "assistant", "system"):
            return
        if i in (action, result) or key not in message["content"]:
            continue
        payload = obj(message["content"])
        others = payload.get("tool_calls")
        if (payload.get("tool_call_id") == key or
                isinstance(others, list) and any(obj(call).get("id") == key for call in others)):
            return
    if step == action:
        return Relation("调用编号将本步请求和失败回执一一对应。", "工具返回了这次调用的失败结果。")
    return Relation("本步回执直接记录了这次调用失败。", "发起了对应的工具请求。")


def _error_excerpt(content, refs):
    """Candidate or support must point inside this call's error, never inside its prompt."""
    start = content.rfind("\n\n[Error]\n")
    end = content.find("\n\n[Attributes]\n", start)
    if start < 0:
        return False
    for ref in refs:
        pos = ref.get("start", content.find(ref["quote"]))
        if (start <= pos and pos + len(ref["quote"]) <= (end if end >= 0 else len(content))
                and re.search(r"\w", re.sub(r'\[Error\]|"[^"]+"\s*:', '', ref["quote"]))):
            return True
    return False


def _http_status(span):
    return span.attributes.get("http.response.status_code", span.attributes.get("http.status_code"))


def _gateway(trace, spans, messages, step, other, selected, alternative, evidence):
    """A single failed HTTP operation, its upstream error and any identical retry."""
    gateway, rival = spans[step], spans[other]
    if gateway.as_call().get("kind") != "LLM_GATEWAY":
        return
    parents = [n for n, span in spans.items() if span and span.span_id == gateway.parent_span_id]
    if len(parents) != 1:
        return
    parent, = parents
    call = spans[parent]
    err = _error(call)
    if (call.operation != "chat" or not isinstance(err, dict) or err.get("source") != "upstream"
            or not _error_excerpt(messages[other]["content"], alternative)):
        return
    status = _http_status(gateway)
    if type(status) not in (int, float) or not 400 <= status < 600 or int(status) != status:
        return
    status = int(status)
    if not any(re.search(r'"http\.(?:response\.)?status_code"\s*:\s*' + str(status) + r'\b', r["quote"])
               for r in selected):
        return
    support = messages[parent]["content"]
    if not _error_excerpt(support, [r for r in evidence if r.get("role") == "support"
                                    and anchored(r, parent, support)]):
        return
    if other != parent and not _same_failure(call, rival):
        return
    for owner in {call.span_id, rival.span_id}:
        statuses = [_http_status(s) for s in trace.spans
                    if s.parent_span_id == owner and s.as_call().get("kind") == "LLM_GATEWAY"]
        if statuses != [status]:
            return
    effect = ("调用方记录了同一次上游请求失败。" if other == parent
              else "相同请求返回了相同的上游错误。")
    return Relation(f"网关返回 HTTP {status}，所属模型调用也记录了上游错误。", effect)


def _interrupted_reply(trace, messages, step, other, agent, reply, selected, alternative, evidence):
    """A failed continuation is a factor only if synthesis explicitly used the empty hand-off."""
    if (agent.operation != "invoke_agent" or reply.operation != "chat" or reply.output
            or not all(_CANCEL.search(str(_error(s))) for s in (agent, reply))
            or not any(_quotes_failure(agent, messages[step]["content"], r) for r in selected)):
        return
    content = messages[other]["content"]
    if not _error_excerpt(content, alternative) or not observed_empty_result(trace, agent, reply, content):
        return
    # The empty hand-off belongs to the input. It can prove the relationship,
    # never substitute for either candidate's separately verified failure.
    if not any(r.get("role") == "support" and matches(r, other, content)
               and re.fullmatch(r"<task_result>\s*</task_result>", r["quote"].strip())
               and content.count(r["quote"]) == 1
               and r.get("start") == content.find(r["quote"])
               and r.get("end") == r["start"] + len(r["quote"])
               and r["end"] <= content.rfind("\n\n[Span status code]\n") for r in evidence):
        return
    # The exporter may supply only offsets, without an absolute clock.
    start = reply.as_call().get("start_offset_us")
    if start is None or any(m.get("role") == "assistant" for m in messages[other + 1:]):
        return
    for call in trace.spans:
        if call.operation == "chat" and call.span_id != reply.span_id:
            other_start = call.as_call().get("start_offset_us")
            if other_start is None or other_start >= start:
                return
    return Relation("子任务已经中断，主流程接收的对应结果为空。", "主流程收到空结果后也发生异常，未能完成交付。")


def resolve(trace, spans, messages, step, other, refs, citations, evidence):
    """Only explicit links count. Engine votes, route and distance cannot resolve a conflict."""
    def direct(items, n):
        return [r for r in items if r.get("role") in (None, "candidate")
                and anchored(r, n, messages[n]["content"])]

    selected, alternative = direct(refs, step), direct(citations, other)
    if not trace:
        return _receipt(messages, step, other, selected, alternative)
    if not spans.get(step) or not spans.get(other):
        return
    chain = _delegated_link(trace, messages, {"root": selected, "rival": alternative},
                            {"root": step, "rival": other})
    if chain:
        if chain[0]["evidence"]["step"] == step:
            return Relation("子任务中断后，主流程收到的对应结果为空。", "主流程收到空结果后直接答复，未再次委派该任务。")
        return Relation("主流程已收到空结果，本步记录了最终如何向用户答复。", "被委派的子任务中断，未返回有效结果。")
    return (_gateway(trace, spans, messages, step, other, selected, alternative, evidence)
            or _interrupted_reply(trace, messages, step, other, spans[step], spans[other],
                                  selected, alternative, evidence))
