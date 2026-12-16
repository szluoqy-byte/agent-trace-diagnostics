"""Convert the visible trajectory into TrajDebug's native Unified schema."""

from tracelens._vendor.trajdebug.data_processing.schema import validate_unified
from tracelens.diagnosis.input import diagnosis_input
from tracelens.trajectories.models import Trajectory


MESSAGE_FIELDS = {"step", "role", "content", "name", "judgable", "compress_role"}
TIERS = ("th1", "th2", "th3")


def can_attribute(role: str, judgable: bool | None) -> bool:
    """Apply the workbench's TrajDebug step constraint to reports and review."""
    return role != "user" and judgable is not False


def detector_tier(trace: Trajectory, pool: dict, step: int, focus: int) -> str | None:
    """Replay the same compression hints sent to Stage B when matching citations."""
    views = pool.get(str(step), {})
    if step == focus:
        order = TIERS
    else:
        distance = abs(step - focus)
        if trace.messages[step].compress_role == "compress":
            desired = "th3"
        else:
            desired = "th1" if distance <= 2 else "th2" if distance <= 5 else "th3"
        order = tuple(dict.fromkeys((desired, "th2", "th3", "th1")))
    return next((tier for tier in order if views.get(tier)), None)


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
