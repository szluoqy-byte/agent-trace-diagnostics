"""Convert the visible trajectory into TrajDebug's native Unified schema."""

from tracelens._vendor.trajdebug.data_processing.schema import validate_unified
from tracelens.diagnosis.input import diagnosis_input
from tracelens.trajectories.models import Trajectory


MESSAGE_FIELDS = {"step", "role", "content", "name", "judgable", "compress_role"}


def to_unified(trace: Trajectory) -> dict:
    visible = diagnosis_input(trace)
    unified = {
        "messages": [
            message.model_dump(include=MESSAGE_FIELDS, exclude_none=True)
            for message in visible.messages
        ],
        "metadata": {
            "dataset": trace.dataset,
            "task_id": trace.task_id,
            "task_description": visible.task_description,
            "reward": int(trace.outcome == "succeeded"),
            "annotation": {},
            "extra": {"agent_framework_description": trace.agent_framework_description},
        },
    }
    # Legacy evaluation data may omit the dataset and task identifiers.
    if trace.format_id != "messages":
        validate_unified(unified)
    return unified
