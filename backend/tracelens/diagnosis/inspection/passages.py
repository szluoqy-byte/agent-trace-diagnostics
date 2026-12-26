"""Preserve potentially decisive passages that would otherwise fall between the head and tail."""

import re
from collections import Counter, deque

from tracelens.trajectories.gdeclaw.projection import projected_tool_results

from .fragments import message_packet


WINDOW = 192
MAX_PASSAGES = 4
MAX_FIELD = 256 * 1024
MAX_SCAN = 2 * 1024 * 1024
WORD = re.compile(r"[\w-]{2,64}")
BREAKS = re.compile(r"\\[nrt]")


def phrases(text):
    """Three distinct consecutive terms, independent of case and list separators."""
    words = deque(maxlen=3)
    for match in WORD.finditer(BREAKS.sub("  ", text)):
        if not any(c.isalnum() for c in match[0]):
            continue
        words.append((match.start(), match[0].casefold()))
        if len(words) < 3 or match.end() - words[0][0] > WINDOW // 2:
            continue
        phrase = tuple(word for _, word in words)
        if len(set(phrase)) == 3 and sum(map(len, phrase)) >= 12:
            yield phrase, words[0][0], match.end()


def best_passage(text, left, right, anchors):
    """Find the densest run of shared phrases entirely within an omitted interval."""
    hits = [(left + start, left + end, phrase) for phrase, start, end in phrases(text[left:right]) if phrase in anchors]
    if not hits:
        return None
    best, first = None, 0
    active = Counter()
    for _, end, phrase in hits:
        active[phrase] += 1
        while hits[first][0] < end - WINDOW // 2:
            old = hits[first][2]
            active[old] -= 1
            if not active[old]:
                del active[old]
            first += 1
        candidate = (len(active), hits[first][0] - end, -hits[first][0])
        if best is None or candidate > best:
            best = candidate
    count, density, offset = best
    start = max(left, min(right - WINDOW, -offset - (WINDOW + density) // 2))
    return count, density, start, min(start + WINDOW, right)


def answer_phrases(trace, rows):
    final = next((r for r in rows if r["evidence_kind"] == "final_candidate"), None)
    if not final:
        return set()
    parts = message_packet(trace.messages[final["step"]], final)["parts"]
    bounded = any(p.get("region") == "output" for p in parts)
    return {phrase for p in parts if p.get("region") == ("output" if bounded else None)
            for phrase, _, _ in phrases(p["text"])}


def archived_gap(message, path, text):
    fields = [field for field in message.evidence_fields if field["field"] == path]
    if len(fields) != 2:
        return None
    head, tail = fields
    for field in fields:
        piece = message.content[field["start"]:field["end"]]
        if not piece or not text.startswith(piece, field["source_start"]):
            return None
    left = head["source_start"] + head["end"] - head["start"]
    return left, tail["source_start"], head["end"]


def insert_passage(message, path, offset, start, text):
    """Keep the two original excerpts and map the new one back to the same normalized field."""
    marker = "\n[… omitted …]\n"
    prefix = marker + text
    content = message.content[:offset] + prefix + message.content[offset:]
    begin = offset + len(marker)
    field = {"field": path, "start": begin, "end": begin + len(text), "source_start": start}
    fields = [f if f["start"] < offset else {**f, "start": f["start"] + len(prefix), "end": f["end"] + len(prefix)}
              for f in message.evidence_fields]
    fields.append(field)
    fields.sort(key=lambda f: f["start"])
    return message.model_copy(update={"content": content, "evidence_fields": fields}), (field["start"], field["end"])


def receipt_passages(trace, snapshot, execution):
    """Use current visible answer terms only. Never widen the model's execution byte budget."""
    rows = execution["messages"]
    receipts = [r for r in reversed(rows) if r.get("truncated") and r["evidence_kind"] == "receipt"
                and r["role"] == "tool" and not r.get("child_call")]
    if not receipts or not (anchors := answer_phrases(trace, rows)):
        return trace, snapshot, {}
    remaining, matches = MAX_SCAN, []
    archived = []
    for row in receipts:
        step = row["step"]
        message = trace.messages[step]
        if message.evidence_fields:
            if snapshot and any(f["source_start"] for f in message.evidence_fields):
                archived.append(step)
        elif ("tail_start" in row and "input_start" not in row and not message.content.startswith("[Span]")
              and len(message.content) <= min(remaining, MAX_FIELD)):
            remaining -= len(message.content)
            if hit := best_passage(message.content, len(row["content"]), row["tail_start"], anchors):
                matches.append((hit, step, None, None, None))
    if archived:
        for step, path, text in projected_tool_results(trace, archived[:32]):
            if len(text) > min(remaining, MAX_FIELD):
                continue
            remaining -= len(text)
            if gap := archived_gap(trace.messages[step], path, text):
                left, right, offset = gap
                if hit := best_passage(text, left, right, anchors):
                    matches.append((hit, step, path, offset, text[hit[2]:hit[3]]))
    focus = {}
    updated = {}
    for hit, step, path, offset, text in sorted(matches, key=lambda m: m[0][:2], reverse=True):
        if step in focus or len(focus) == MAX_PASSAGES:
            continue
        if path:
            updated[step], focus[step] = insert_passage(trace.messages[step], path, offset, hit[2], text)
        else:
            focus[step] = hit[2:]
    if updated:
        messages = [updated.get(m.step, m) for m in trace.messages]
        trace = trace.model_copy(update={"messages": messages})
        snapshot = {**snapshot, "messages": [{**m, "content": messages[m["step"]].content} for m in snapshot["messages"]]}
    return trace, snapshot, focus
