"""DeepAgent workbench registration."""

from . import deepagent
from ..conversation_view import deepagent_turns, turn_page
from ..diagnosis_sources import DiagnosisSource
from ..models import Trajectory
from ..sources import deepagent_sources
from ..execution_view import _deepagent_execution
from ..span_quality import deepagent_quality
from ..registry import TrajectoryAdapter
from ..snapshots import refresh_projection


def refresh(trace):
    source = trace.deepagent
    if not source or trace.agent_framework_description == deepagent.FRAMEWORK:
        return trace, None
    updated = deepagent.convert_trace(source.trace_id, source.spans, trace.source, trace.outcome)
    return refresh_projection(trace, updated, deepagent.PROJECTION_VERSION)


def deepagent_diagnosis_sources(trace: Trajectory) -> dict[int, DiagnosisSource]:
    sources = {}
    for step, (span_id, kind, owner, parent) in deepagent_sources(trace).items():
        # A capture-only observation can have the same message role as a tool.
        if kind in {"AGENT", "STEP"}:
            event_type, actor = "agent_step", "agent"
        elif kind == "LLM":
            event_type, actor = "model_output", "agent"
        elif kind.startswith("TOOL") or kind == "EXECUTE_TOOL":
            event_type, actor = None, None
        else:
            event_type, actor = "observation", "observation"
        sources[step] = DiagnosisSource(
            span_id=span_id, span_kind=kind, agent_name=owner, parent_step=parent,
            event_type=event_type, actor_kind=actor, module=None if event_type == "agent_step" else kind.lower(),
        )
    return sources


ADAPTER = TrajectoryAdapter(
    id="deepagent", label="DeepAgent", matches=deepagent.is_deepagent, convert=deepagent.convert_deepagent,
    prepare_failure=refresh, diagnosis_sources=deepagent_diagnosis_sources,
    execution=_deepagent_execution, conversation=lambda data, offset: turn_page(data, deepagent_turns(data), offset),
    quality=deepagent_quality, quality_profile="span-tool-evidence-v3",
)
