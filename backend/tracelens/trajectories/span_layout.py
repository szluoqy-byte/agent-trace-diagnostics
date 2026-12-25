"""Order spans for both import and display without assuming a particular wire format."""

from graphlib import CycleError, TopologicalSorter
from heapq import heappop, heappush


def span_timeline(spans_by_id):
    """Order ready events by timestamp after honoring known span dependencies."""
    graph = TopologicalSorter()
    for span_id, span in spans_by_id.items():
        start = span_id, "start"
        end = span_id, "end"
        graph.add(end, start)
        parent_id = span.get("parent_id")
        if parent_id not in spans_by_id:
            continue
        graph.add(start, (parent_id, "start"))
        if span["end_time"] == spans_by_id[parent_id]["end_time"]:
            graph.add((parent_id, "end"), end)
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError("span 的父子关系包含循环") from exc

    ready = []

    def enqueue(available_at=None):
        for span_id, phase in graph.get_ready():
            span = spans_by_id[span_id]
            time = span[f"{phase}_time"]
            if available_at is not None:
                time = max(time, available_at)
            # Unrelated completions are already observable at the next call's start.
            heappush(ready, (time, phase == "start", span["end_time"], span_id, phase))

    timeline = {}
    enqueue()
    while ready:
        time, _, _, span_id, phase = heappop(ready)
        event = span_id, phase
        timeline[event] = len(timeline)
        graph.done(event)
        enqueue(time)
    return timeline


def span_display_layout(spans):
    by_id = {span["span_id"]: span for span in spans}
    try:
        ordered_ids = [span_id for span_id, event in span_timeline(by_id) if event == "start"]
    except ValueError:
        # Historical imports can contain cycles accepted by older converters.
        ordered_ids = sorted(by_id, key=lambda span_id: (by_id[span_id]["start_time"], span_id))
    origin = min((span["start_time"] for span in by_id.values()), default=0)
    depths = {}
    for span_id in ordered_ids:
        span = by_id[span_id]
        depth = depths.get(span.get("parent_id"), -1) + 1
        depths[span_id] = depth
        yield span, span["start_time"] - origin, span["end_time"] - origin, depth
