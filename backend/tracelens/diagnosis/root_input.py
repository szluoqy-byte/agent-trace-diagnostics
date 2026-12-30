"""Read-only execution boundaries for root review. Keep all original offsets and step IDs."""

from pydantic import Field

from tracelens.trajectories.models import Message, Trajectory

from .input import is_root_action
from .inspection.layout import step_layout


class ReviewMessage(Message):
    # Only on the temporary review view. Never persisted in trajectories or engine inputs.
    action_start: int | None = Field(default=None, exclude=True)
    parent_step: int | None = Field(default=None, exclude=True)
    child_call: bool = Field(default=False, exclude=True)
    execution_error: bool = Field(default=False, exclude=True)
    tool_request: bool = Field(default=False, exclude=True)


def review_trace(trace: Trajectory) -> Trajectory:
    """Use the same source boundaries as inspection without reusing its verdict."""
    if not any(m.role == "tool" and is_root_action(m) for m in trace.messages):
        return trace

    messages = []
    for m, row in zip(trace.messages, step_layout(trace), strict=True):
        # A model request includes earlier prompts, tool definitions and quoted
        # results. Only the response and recorded status belong to this call.
        start = row.get("input_end")
        if start is None and "output_start" in row:
            start = row["output_start"]
        eligible = is_root_action(m) and not row.get("context_only") and bool(m.content[start:].strip())
        messages.append(ReviewMessage(
            **m.model_dump(exclude={"judgable"}), evidence_fields=m.evidence_fields,
            judgable=m.judgable if eligible else False, action_start=start,
            parent_step=row.get("parent_step"), child_call=bool(row.get("child_call")),
            execution_error=eligible and m.role == "tool" and row["evidence_kind"] == "error",
            tool_request=eligible and m.role == "assistant" and row["evidence_kind"] == "action",
        ))
    return trace.model_copy(update={"messages": messages})


def execution_error(message: Message) -> bool:
    return isinstance(message, ReviewMessage) and message.execution_error


def requires_action_quote(message: Message) -> bool:
    return isinstance(message, ReviewMessage) and (message.role == "tool" or message.action_start is not None)


def current_text(message: Message) -> str:
    return message.content[message.action_start:] if isinstance(message, ReviewMessage) else message.content


def action_reference(message: ReviewMessage, ref: dict) -> bool:
    step, start, quote = ref.get("step"), ref.get("start"), ref.get("quote")
    return (type(step) is int and step == message.step and ref.get("original_matched") is True
            and type(start) is int and start >= (message.action_start or 0)
            and isinstance(quote, str) and bool(quote.strip()) and message.content.startswith(quote, start))


def enclosed_by(trace: Trajectory, step: int, enclosing: int) -> bool:
    """An enclosing span can finish later than its children. Do not infer links from order."""
    visited = set()
    while type(step) is int and 0 <= step < len(trace.messages) and step not in visited:
        visited.add(step)
        message = trace.messages[step]
        if not isinstance(message, ReviewMessage):
            break
        step = message.parent_step
        if step == enclosing:
            return True
    return False
