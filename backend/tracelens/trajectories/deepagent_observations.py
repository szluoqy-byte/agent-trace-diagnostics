"""Link tool results observed in DeepAgent chat requests without inventing execution spans."""

from collections import defaultdict
import json

from .protocols.deepagent import call_scope
from .diagnostic_content import decoded, model_choice, obj, payload


def functions(message):
    calls = obj(message).get("tool_calls")
    for call in calls if isinstance(calls, list) else ():
        function = obj(obj(call).get("function"))
        name, key = function.get("name"), obj(call).get("id")
        if isinstance(name, str) and name and isinstance(key, str) and key and "arguments" in function:
            yield key, (name, decoded(function["arguments"]))


def same(left, right):
    return json.dumps(left, sort_keys=True, ensure_ascii=False) == json.dumps(right, sort_keys=True, ensure_ascii=False)


def observed_tools(calls):
    """Require unique, earlier model output and matching declaration in the observed context."""
    by_id = {call["span_id"]: call for call in calls}
    kinds = {key: call["kind"] for key, call in by_id.items()}
    explicit, generated = set(), defaultdict(list)
    contexts = []
    for call in calls:
        kind = call["kind"]
        if kind != "LLM" and not kind.startswith("TOOL"):
            continue
        owner, in_step = call_scope(call, by_id, kinds)
        if kind.startswith("TOOL"):
            explicit.add(owner)
            continue
        messages = obj(call["input"]).get("messages")
        if not owner or not in_step or not isinstance(messages, list):
            continue
        contexts.append((call, owner, messages))
        choice = model_choice(obj(call["output"]))
        for key, function in functions(choice.get("message")):
            generated[owner, key].append((call, function))

    results, ambiguous = {}, set()
    for call, owner, messages in contexts:
        if owner in explicit:
            continue
        declared = defaultdict(list)
        for message in messages:
            if not isinstance(message, dict):
                continue
            if message.get("role") == "assistant":
                for key, function in functions(message):
                    declared[key].append(function)
            key = message.get("tool_call_id")
            if message.get("role") != "tool" or not isinstance(key, str) or not key:
                continue
            token = owner, key
            if len(generated[token]) != 1:
                continue
            origin, function = generated[token][0]
            end, start = origin["end_offset_us"], call["start_offset_us"]
            if end is None or start is None or start < end or call is origin:
                continue
            if len(declared[key]) != 1 or not same(function, declared[key][0]):
                ambiguous.add(token)
                continue
            value = decoded(message.get("content"))
            if value is None or value == "":
                continue
            if token in results:
                if not same(results[token]["result"], value):
                    ambiguous.add(token)
                continue
            results[token] = {"tool_call_id": key,
                              "name": function[0], "arguments": function[1], "result": value,
                              "request": origin, "observation": call, "owner": owner}
    return [row for token, row in results.items() if token not in ambiguous]


def observation_summary(row):
    def excerpt(value):
        value = payload(value)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
        return text[:800] + "…" if len(text) > 800 else text
    return {"name": row["name"], "arguments": excerpt(row["arguments"]), "result": excerpt(row["result"]),
            "request_span": row["request"]["span_id"]}
