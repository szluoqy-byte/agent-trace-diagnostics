"""Build conversation turns from normalized span links and recorded replies."""

from collections import defaultdict

from .conversation_view import (
    FILES,
    excerpt,
    kind,
    normalize_status,
    output_excerpt,
    render_content,
    single_choice,
    turn,
    user_text,
)
from .diagnostic_content import decoded, obj
from .execution_model import execution_trace, execution_view
from .protocols.deepagent import agent_parts, agent_text, call_scope, chat_message, task_prompt
from .protocols.otlp import INPUT, OUTPUT, projected_reply, structured_value
from .span_quality import branch_delivery

AGENTS = {"agent", "invoke_agent", "invoke_workflow"}


def scoped_calls(calls):
    """Assign calls to their nearest Agent, preserving distinct root executions."""
    index = {call["span_id"]: call for call in calls}
    owners = {}
    for call in calls:
        path = []
        parent = call.get("parent_id")
        owner = None
        while parent in index and parent not in path:
            ancestor = index[parent]
            if kind(ancestor) in AGENTS:
                owner = parent
                break
            if parent in owners:
                owner = owners[parent]
                break
            path.append(parent)
            parent = ancestor.get("parent_id")
        for span_id in path:
            owners[span_id] = owner
        owners[call["span_id"]] = owner
    return index, owners


def deepagent_turns(data):
    calls = execution_view(data)["calls"]
    index, owners = scoped_calls(calls)
    roots = [call for call in calls if kind(call) == "agent" and not call["subagent"] and not owners[call["span_id"]]]
    by_owner = defaultdict(list)
    for call in calls:
        by_owner[owners[call["span_id"]]].append(call)
    spans = {key: call["raw"] for key, call in index.items()}
    kinds = {key: call["kind"] for key, call in index.items()}

    def execution_turns(root, members, prompt, source):
        rows = []
        current = turn(excerpt(prompt, span_id=source) if prompt else None)
        latest_model = None
        prior = []
        prior_input = []
        prior_end = None
        has_steps = any(kind(call) == "step" for call in members)
        for call in members:
            span_id = call["span_id"]
            if kind(call).startswith("tool"):
                latest_model = None
            if kind(call) != "llm" or (has_steps and not call_scope(call["raw"], spans, kinds)[1]):
                continue
            request = obj(call["input"]).get("messages")
            if isinstance(request, list):
                history = [message for raw in request if (message := chat_message(raw))]
                # Require the previously observed reply and a new message in a growing
                # history. Retries, compacted snapshots and parallel calls add no turns.
                start = call["start_offset_us"]
                sequential = start is not None and prior_end is not None and prior_end <= start
                extension = bool(prior and sequential and history[:len(prior)] == prior)
                incoming = history[len(prior):] if extension else history if not prior and not prompt else []
                users = [message for message in incoming if message[0] == "user"]
                if users:
                    if current["input"] and extension:
                        current["output"] = latest_model
                        rows.append(current)
                        latest_model = None
                        current = turn()
                    if current["input"] is None:
                        current["input"] = excerpt(users[-1][1], span_id=span_id)
                result = obj(call["output"])
                choice = single_choice(result)
                message = obj(choice.get("message"))
                candidate = output_excerpt(message, "model", span_id=span_id,
                                           finish=choice.get("finish_reason") or call["finish_reason"],
                                           failed=call["deepagent_error"])
                # A context rewrite cannot establish which observed user turn a
                # later model belongs to. Wait for a root result or a verified continuation.
                if not prior or extension or (sequential and history == prior_input):
                    latest_model = candidate
                    prior_input = history
                    reply = chat_message(message)
                    prior = [*history, reply] if reply else history
                    prior_end = call["end_offset_us"]
        if root:
            raw = decoded(root["output"])
            files = [part for part in agent_parts(obj(raw)) if normalize_status(part.get("type")) in FILES]
            text = "\n".join(filter(None, [agent_text(raw), render_content(files)]))
            explicit = output_excerpt(raw, "agent", span_id=root["span_id"], finish=root["finish_reason"],
                                      failed=root["deepagent_error"], text=text)
            if explicit["text"] or explicit["status"] == "incomplete":
                latest_model = explicit
        current["output"] = latest_model
        if current["input"] or current["output"]:
            rows.append(current)
        return rows

    turns = []
    for root in roots:
        span_id = root["span_id"]
        prompt = task_prompt(root["raw"])
        if not prompt:
            request = obj(root["input"])
            prompt = next((text for key in ("message", "query", "task", "input", "messages")
                           if (text := user_text(request.get(key)))), "")
        turns.extend(execution_turns(root, by_owner[span_id], prompt, span_id))
    if not roots:
        api = [call for call in calls if kind(call) == "api" and obj(call["input"]).get("AGENT_USER_QUESTION")]
        if len(api) == 1:
            # Missing ancestry cannot prove the relation to arbitrary model output.
            call = api[0]
            turns.append(turn(excerpt(user_text(obj(call["input"])["AGENT_USER_QUESTION"]), span_id=call["span_id"])))
    return turns


def otel_turns(data):
    facts = execution_trace(data)
    calls = facts.as_view()["calls"]
    index, owners = scoped_calls(calls)
    if data.get("linear_error"):
        delivery = branch_delivery(calls, owners, {span.span_id: span.attributes for span in facts.spans})
        if delivery.text:
            return [turn(output=excerpt(delivery.text, origin="agent", span_id=delivery.source["span_id"]))]
        return [turn(output=excerpt("", origin="agent", status="unconfirmed"))]
    turns = []
    current = None
    last_by_root = {}
    packet_cache = {}
    for message in data["messages"]:
        role = message["role"]
        step = message["step"]
        refs = message.get("source_refs") or []
        field = INPUT if role == "user" else OUTPUT
        source = next((ref for ref in refs if ref["attribute"] == field), None)
        call = index.get(source["span_id"].lower()) if source else None
        if role == "user" and call:
            owner = owners[call["span_id"]]
            if owner and owners[owner]:
                continue
            span_id = call["span_id"]
            # A single model request can contain a preloaded conversation.
            # Only its latest user message is the request being answered.
            inputs = structured_value(call["input"], INPUT)
            last_user = max((i for i, item in enumerate(inputs or []) if obj(item).get("role") == "user"), default=-1)
            if source.get("message_index") != last_user:
                continue
            current = turn(excerpt(message["content"], span_id=span_id, step=step))
            turns.append(current)
            last_by_root[owner] = current
        elif current is not None and role == "tool":
            current["output"] = None
        elif current is not None and role == "assistant" and call:
            owner = owners[call["span_id"]]
            if last_by_root.get(owner) is not current:
                continue
            span_id = call["span_id"]
            if span_id not in packet_cache:
                packet_cache[span_id] = structured_value(call["output"], OUTPUT)
            messages = packet_cache[span_id]
            position = source.get("message_index")
            if isinstance(messages, list) and type(position) is int and 0 <= position < len(messages):
                current["output"] = output_excerpt(projected_reply(messages[position]), "model", span_id=span_id, step=step,
                                                    finish=obj(messages[position]).get("finish_reason") or call["finish_reason"],
                                                    failed=call["status_code"] == 2)
    for owner, root in index.items():
        if kind(root) not in AGENTS or owners[owner] is not None:
            continue
        output = decoded(root["output"])
        if isinstance(output, list) and len(output) == 1:
            result = output_excerpt(output[0], "agent", span_id=owner, finish=root["finish_reason"],
                                    failed=root["status_code"] == 2)
            if result["text"] or result["status"] == "incomplete":
                if owner in last_by_root:
                    last_by_root[owner]["output"] = result
                else:
                    turns.append(turn(output=result))
    return turns
