"""Offer stable choices to the inspector. Only the server constructs original quotes."""

from dataclasses import dataclass

from tracelens.diagnosis.evidence import evidence_field

from .layout import NON_ACTION_REGIONS, has_action


PART_CHARS = 360


@dataclass(frozen=True, slots=True)
class Fragment:
    step: int
    start: int
    end: int
    region: str
    action: bool

    def evidence(self, trace):
        message = trace.messages[self.step]
        return {"step": self.step, "quote": message.content[self.start:self.end],
                "start": self.start, "end": self.end, "matched": True, "original_matched": True,
                "source_kind": "original", **evidence_field(message, self.start, self.end)}


def _chunks(text, start, end):
    while start < end:
        stop = min(start + PART_CHARS, end)
        if stop < end:
            # Prefer a nearby line boundary without turning a JSON packet into hundreds of tiny parts.
            floor = start + PART_CHARS // 2
            for sep in ("\n", "。", " "):
                split = text.rfind(sep, floor, stop)
                if split >= 0:
                    stop = split + 1
                    break
        part = text[start:stop]
        if part.strip():
            yield start + len(part) - len(part.lstrip()), start + len(part.rstrip())
        start = stop


def _fragments(message, row):
    text = message.content
    actionable = has_action(row)
    boundaries = {offset for key in ("input_start", "input_end", "output_start", "output_end",
                                     "passage_start", "passage_end")
                  if (offset := row.get(key)) is not None}
    regions = {start: (end, kind) for start, end, kind in row.get("regions", ())}
    for start, (end, _) in regions.items():
        boundaries.update((start, end))
    for field in message.evidence_fields:
        boundaries.update((field["start"], field["end"]))
    visible = [(0, len(row["content"]))]
    if tail := row.get("tail"):
        if "passage_start" in row:
            visible.append((row["passage_start"], row["passage_end"]))
        offset = row.get("tail_start", len(text) - len(tail))
        visible.append((offset, offset + len(tail)))
    for left, right in visible:
        cuts = [left, *sorted(x for x in boundaries if left < x < right), right]
        active = next(((end, kind) for start, (end, kind) in regions.items() if start <= left < end), (0, ""))
        for a, b in zip(cuts, cuts[1:]):
            active = regions.get(a, active)
            region = "record"
            if a < active[0]:
                region = active[1]
            elif row.get("input_start", len(text)) <= a < row.get("input_end", len(text)):
                region = "input"
            elif row.get("output_start", len(text)) <= a < row.get("output_end", len(text)):
                region = "output"
            for start, end in _chunks(text, a, b):
                yield Fragment(message.step, start, end, region, actionable and region not in NON_ACTION_REGIONS)


def message_packet(message, row, catalog=None):
    """The byte budget and final prompt must use exactly the same wire format."""
    parts = []
    for n, part in enumerate(_fragments(message, row), start=1):
        key = f"E{part.step}.{n}"
        if catalog is not None:
            catalog[key] = part
        entry = {"id": key, "text": message.content[part.start:part.end]}
        if part.region != "record":
            entry["region"] = part.region
        if "passage_start" in row and row["passage_start"] <= part.start < row["passage_end"]:
            entry["answer_overlap"] = True
        parts.append(entry)
    hidden = {"content", "tail", "tail_start", "input_start", "input_end", "output_start", "output_end", "regions"}
    hidden.update(("passage_start", "passage_end", "speech_end", "call_locations"))
    # "context_only" is an internal action guard. On a governing request or
    # system record it can be mistaken for an obsolete turn by the reviewer.
    if row["evidence_kind"] in {"request", "system"} or any(
            p.get("region") in {"system", "request"} for p in parts):
        hidden.add("context_only")
    return {**{k: v for k, v in row.items() if k not in hidden}, "parts": parts}


def packet(trace, execution):
    """Never concatenate omitted text or expose raw capture metadata to construct a quote."""
    catalog = {}
    messages = [message_packet(trace.messages[row["step"]], row, catalog) for row in execution["messages"]]
    return {**execution, "messages": messages}, catalog
