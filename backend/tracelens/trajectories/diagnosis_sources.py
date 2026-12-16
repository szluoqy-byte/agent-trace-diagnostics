"""Optional per-step facts provided by ingestion adapters for diagnosis."""

from dataclasses import dataclass, field
from typing import Literal


EventType = Literal[
    "agent_step", "model_input", "model_output", "observation",
    "tool_request", "tool_response", "error", "human_feedback",
]


@dataclass(frozen=True, slots=True)
class DiagnosisSource:
    """Optional step facts. Only include model-safe identifiers in metadata."""

    span_id: str | None = None
    span_kind: str | None = None
    agent_name: str | None = None
    parent_step: int | None = None
    event_type: EventType | None = None
    actor_kind: str | None = None
    module: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)
