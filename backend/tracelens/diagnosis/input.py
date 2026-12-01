"""Project the shared trajectory into the common message input for diagnosis."""

from tracelens._vendor.trajdebug.data_processing.schema import validate_unified
from tracelens.trajectories.models import Trajectory


def to_unified(trace: Trajectory):
    if trace.outcome == "unknown":
        raise ValueError("请在导入时明确轨迹运行结果（失败或成功），再运行 TrajDebug")
    messages = []
    for message in trace.messages:
        item = message.model_dump(exclude={"source_step", "source_refs"}, exclude_none=True)
        for source in trace.runtime_inputs:
            if source.available_from == message.step and source.available_from > 0:
                item["content"] += f"\n\n[可见运行时输入 {source.source_id}]\n{source.content}"
        messages.append(item)
    task = trace.task_description
    for source in trace.runtime_inputs:
        if source.available_from == 0:
            task += f"\n\n[可见运行时输入 {source.source_id}]\n{source.content}"
    unified = {"messages": messages, "metadata": {
        "dataset": trace.dataset, "task_id": trace.task_id, "task_description": task,
        "reward": int(trace.outcome == "succeeded"), "annotation": {},
        "extra": {"agent_framework_description": trace.agent_framework_description}}}
    if trace.otel is not None or trace.input_format in {"deepagent", "gdeclaw"}:
        validate_unified(unified)
    return unified
