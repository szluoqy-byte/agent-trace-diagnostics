"""Small, reproducible observations over the same visible evidence as the inspector."""

import re
import unicodedata
from collections import defaultdict

from .protocol import EMPTY_PAYLOAD, result_fragment


FAILED_STATUS = re.compile(r"^\[Error\]\n\S|^\[Span status code\]\n(?:1|2|failed|error|timeout)\s*$", re.I | re.M)


def reply_size(message, row):
    """Measure a complete generated reply, never a tool artifact, envelope or clipped body."""
    if row["evidence_kind"] != "final_candidate" or row.get("child_call") or message.evidence_fields:
        return None
    if "output_end" in row:
        start, end = row["output_start"], row["output_end"]
        if not (0 <= start < end <= len(message.content)):
            return None
        if row.get("truncated") and not ("tail_start" in row and row["tail_start"] <= start):
            return None
    elif row.get("truncated") or "input_start" in row or "output_start" in row:
        return None
    else:
        start, end = 0, len(message.content)
    body = message.content[start:end].strip()
    if not body or body.startswith(("{", "[")):
        return None
    return {"step": row["step"], "characters": len(body), "nonspace": sum(not c.isspace() for c in body),
            "han": sum(unicodedata.name(c, "").startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))
                       for c in body)}


def ancestors(row, rows):
    seen = {row["step"]}
    while (parent := row.get("parent_step")) in rows and parent not in seen:
        seen.add(parent)
        row = rows[parent]
        yield row


def failed_envelope(final, rows, parts):
    """A recorded error on the actual enclosing request, not an arbitrary failed sibling."""
    output = next((p["id"] for p in parts[final["step"]] if p.get("region") == "output"), None)
    if not output:
        return None
    for parent in ancestors(final, rows):
        if parent.get("child_call"):
            break
        if parent.get("layer") != "outer" or parent["evidence_kind"] != "error":
            continue
        # Require visible status evidence. A span header alone is not a failure receipt.
        status = next((p["id"] for p in parts[parent["step"]] if not p.get("region")
                       and FAILED_STATUS.search(p["text"])), None)
        if status:
            return {"error": status, "generated": output}
    return None


# These are navigation hints, never an assessment of the claim. Link only a
# visible argument to a statement about a matching subject in the current reply.
KEY = re.compile(r'"([a-zA-Z_][a-zA-Z_0-9.-]*)"\s*:')
SELECTORS = {"path", "directory", "folder", "include", "exclude", "includepattern", "excludepattern", "glob",
             "filter", "filters", "where", "region", "scope", "namespace", "tenant", "collection", "index",
             "limit", "offset", "page", "pagesize", "topk", "sample", "starttime", "endtime", "timerange"}
TERM = re.compile(r"[a-z][a-z0-9_]{2,}|[\u3400-\u9fff]{2,}", re.I)
BROAD = re.compile(r"所有|任何|整个|全部|全.{1,32}(?:未|无|都|均|仅|只有)|一律|从未|不存在|均未|没有|必然|唯一|"
                   r"\b(?:all|every\w*|none|never|no|only|entire|always|anywhere|nowhere)\b", re.I)


def terms(text):
    for token in TERM.findall(KEY.sub("", text).casefold()):
        if token[0].isascii():
            if token not in {"true", "false", "null", "and", "the", "for", "from", "with", "tool", "completed"}:
                yield token
        else:
            yield from (token[i:i+2] for i in range(len(token) - 1))


def scope_links(final, rows, parts, catalog):
    claims = []
    for p in parts[final["step"]]:
        if not result_fragment(catalog[p["id"]], final):
            continue
        for sentence in re.split(r"[\n。！？]|\\n", p["text"]):
            if BROAD.search(sentence):
                claims.append((p["id"], set(terms(sentence))))
    if not claims:
        return []
    receipts = defaultdict(list)
    for row in rows.values():
        if row["evidence_kind"] == "receipt" and not row.get("child_call") and "request_step" in row:
            receipts[row["request_step"]].append(row["step"])
    links = []
    for call in reversed(rows.values()):
        if call["evidence_kind"] != "action" or call.get("child_call"):
            continue
        source = call.get("arguments_step", call["step"])
        for p in parts.get(source, ()):
            if not catalog[p["id"]].action or p.get("region") == "receipt":
                continue
            text = p["text"].replace('\\"', '"')
            if text.startswith("[Span]") or not any(k.lower().replace("_", "") in SELECTORS for k in KEY.findall(text)):
                continue
            tokens = set(terms(text))
            for claim, subject in claims:
                if subject.isdisjoint(tokens):
                    continue
                pair = {"claim": claim, "parameters": p["id"], "call_step": call["step"],
                        "receipt_steps": receipts[call["step"]][:2]}
                alternatives = literal_alternatives(text, pair["receipt_steps"], rows, parts, catalog)
                if alternatives:
                    pair["alternative_mentions"] = alternatives
                if pair not in links:
                    links.append(pair)
                    if len(links) == 6:
                        return links
    return links


# Never evaluate user patterns. Only record where each literal actually occurs
# in a visible result, not whether a search matched it or covered every record.
SIMPLE_QUERY = re.compile(r'"(pattern|regex|query|q)"\s*:\s*"([^"\\\n]{3,192})"', re.I)
SIMPLE_TERM = re.compile(r'[\w-]{2,48}')


def literal_alternatives(text, receipts, rows, parts, catalog):
    queries = SIMPLE_QUERY.findall(text)
    if len(queries) != 1 or not receipts:
        return []
    name, query = queries[0]
    if name.lower() in {"query", "q"}:
        choices = re.split(r"\s+OR\s+", query)
    else:
        if re.search(r'"(?:is_?regex|regex|use_?regex)"\s*:\s*false\b', text, re.I):
            return []
        choices = query.split("|")
    if not 2 <= len(choices) <= 8 or not all(SIMPLE_TERM.fullmatch(c) for c in choices):
        return []
    words = dict.fromkeys(choices)
    if len(words) < 2:
        return []
    available = []
    for step in receipts:
        result = [p for p in parts[step] if result_fragment(catalog[p["id"]], rows[step])]
        bounded = any(p.get("region") in {"output", "receipt"} for p in result)
        available.extend(p for p in result if not bounded or p.get("region") in {"output", "receipt"})
    if not available:
        return []
    return [{"literal": word, "parts": [p["id"] for p in available if word in p["text"]][:3]}
            for word in words]


EMPTY_COLLECTION = re.compile(r'(?<!\\)"(?:data|rows|items|records|results|hits|matches)"\s*:\s*(?:null\b|\[\s*\])', re.I)
TOOL_RETURN = re.compile(r'^tool(?: \([^\n]*\))?: tool_call_id: ([\w.:-]{1,128})\n(.+)$', re.S)


def next_statement(receipt, request, rows, parts, catalog):
    """Point to the next explanation under the same owner, not a parallel branch."""
    end = receipt.get("end_offset_us")
    if end is None or not request or request.get("parent_step") is None:
        return None
    later = [r for r in rows.values() if not r.get("child_call") and r["role"] == "assistant"
             and r["evidence_kind"] in {"action", "output", "final_candidate"}
             and r.get("start_offset_us") is not None and r["start_offset_us"] >= end
             and r["step"] != request["step"] and r.get("parent_step") == request["parent_step"]]
    if not later:
        return None
    row = min(later, key=lambda r: r["start_offset_us"])
    for p in parts[row["step"]]:
        if catalog[p["id"]].action and ("output_start" not in row or p.get("region") == "output"):
            return None if p["text"].startswith(("[", "{")) else p["id"]
    return None


def context_links(rows, parts, catalog):
    """Match an echoed tool return to a unique visible call. Keep it input-only."""
    calls = defaultdict(list)
    for row in rows.values():
        if row.get("child_call") or row["evidence_kind"] != "action":
            continue
        for p in parts[row["step"]]:
            frag = catalog[p["id"]]
            if frag.region != "output" or not frag.action:
                continue
            for left, right in row.get("call_locations", ()):
                if frag.start <= left < right <= frag.end:
                    identifier = p["text"][left - frag.start:right - frag.start]
                    calls[identifier].append((row, p["id"]))
    empty, supplied, seen = [], [], set()
    for row in rows.values():
        if row.get("child_call") or row.get("start_offset_us") is None:
            continue
        # Only the start of a native field carries its own ID. An embedded
        # header in the middle or tail of another tool's reply cannot bind.
        fields = {a: b for a, b, kind in row.get("regions", ()) if kind == "tool_context"}
        for p in parts[row["step"]]:
            frag = catalog[p["id"]]
            if frag.region != "tool_context" or frag.start not in fields:
                continue
            match = TOOL_RETURN.fullmatch(p["text"])
            if not match or len(calls[match[1]]) != 1 or match[1] in seen:
                continue
            call, action = calls[match[1]][0]
            if call.get("end_offset_us") is None or call["end_offset_us"] > row["start_offset_us"]:
                continue
            pair = {"requested": action, "context_return": p["id"]}
            if match[2].strip() in ("null", "[]", "{}", '""'):
                if frag.end != fields[frag.start]:
                    continue
                empty.append(pair)
            else:
                supplied.append(pair)
            seen.add(match[1])
    return empty[:6], supplied[:6]


def empty_links(rows, parts, catalog, context_empty):
    """Index visible empty fields without assuming the operation failed or data is absent."""
    linked = list(context_empty)
    for row in reversed(rows.values()):
        if row.get("child_call") or row["evidence_kind"] != "receipt":
            continue
        for p in parts[row["step"]]:
            if len(linked) >= 6:
                return linked
            key, text = p["id"], p["text"]
            if result_fragment(catalog[key], row) and (EMPTY_PAYLOAD.search(text) or EMPTY_COLLECTION.search(text)):
                request = rows.get(row.get("request_step", row.get("parent_step")))
                pair = {"empty_field": key}
                if statement := next_statement(row, request, rows, parts, catalog):
                    pair["next_statement"] = statement
                linked.append(pair)
    return linked


def observations(trace, wire, rows, catalog):
    parts = {r["step"]: r["parts"] for r in wire["messages"]}
    facts = {}
    context_empty, supplied = context_links(rows, parts, catalog)
    if supplied:
        facts["context_returns"] = supplied
    if any(r["evidence_kind"] == "error" for r in rows.values()):
        # Give the inspector a chance to distinguish a child's output from
        # the parent's return, without inferring a link from timing alone.
        child_outputs = []
        for row in reversed(rows.values()):
            if row["evidence_kind"] != "child" or row.get("layer") != "generation":
                continue
            output = next((p["id"] for p in parts[row["step"]] if p.get("region") == "output"), None)
            if output:
                child_outputs.append(output)
                if len(child_outputs) >= 3:
                    break
        if child_outputs:
            facts["child_outputs"] = child_outputs
    if empty := empty_links(rows, parts, catalog, context_empty):
        facts["empty_results"] = empty
    final = next((r for r in rows.values() if r["evidence_kind"] == "final_candidate"), None)
    if not final:
        return facts
    if size := reply_size(trace.messages[final["step"]], final):
        facts["generated_reply_size"] = size
    if pair := failed_envelope(final, rows, parts):
        facts["enclosing_request"] = pair
    if links := scope_links(final, rows, parts, catalog):
        facts["scope_comparisons"] = links
    return facts
