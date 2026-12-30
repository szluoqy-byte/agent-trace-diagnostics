"""Expose only the task and messages visible at execution time to failure engines."""

from dataclasses import dataclass

from tracelens.trajectories.models import Message, Trajectory


@dataclass(frozen=True, slots=True)
class DiagnosisInput:
    task_description: str
    messages: tuple[Message, ...]


def has_action_role(message: Message) -> bool:
    """Only adapters can opt an execution event into root-step selection.

    A plain tool reply is context. Some adapters also use the tool role for
    first-class executions, including calls that fail before an assistant turn.
    """
    return ((message.role == "assistant" and message.judgable is not False)
            or (message.role == "tool" and message.judgable is True))


def is_root_action(message: Message) -> bool:
    return has_action_role(message) and bool(message.content.strip())


def eligible_step(trace: Trajectory, step: int | None) -> bool:
    return (type(step) is int and 0 <= step < len(trace.messages)
            and is_root_action(trace.messages[step]))


def require_linear_diagnosis(trace: Trajectory) -> None:
    """Reject an ambiguous history before projection, cache lookup or model use."""
    if trace.outcome == "unknown":
        raise ValueError("请先明确轨迹运行结果（失败或成功），再运行诊断")
    if trace.linear_error:
        raise ValueError(trace.linear_error)


def diagnosis_input(trace: Trajectory) -> DiagnosisInput:
    """Preserve canonical ordering and IDs; never mutate stored or replay messages."""
    require_linear_diagnosis(trace)
    visible = {}
    for source in trace.runtime_inputs:
        visible.setdefault(source.available_from, []).append(
            f"\n\n[可见运行时输入 {source.source_id}]\n{source.content}"
        )
    # Step zero is global task context. Later inputs are visible only at
    # their recorded step, never in earlier messages or the task description.
    task = trace.task_description + "".join(visible.pop(0, ()))
    messages = []
    for message in trace.messages:
        if additions := visible.get(message.step):
            message = message.model_copy(update={"content": message.content + "".join(additions)})
        messages.append(message)
    return DiagnosisInput(task, tuple(messages))


def to_unified(trace: Trajectory):
    """Compatibility import for callers of the original TrajDebug adapter."""
    from .engines.trajdebug.input import to_unified as project_trajdebug

    return project_trajdebug(trace)
