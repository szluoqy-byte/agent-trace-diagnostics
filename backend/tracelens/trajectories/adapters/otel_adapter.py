"""OTLP envelopes from one file must be grouped before resolving trace and span IDs."""

from . import otel_genai
from ..conversation_view import otel_turns, turn_page
from ..diagnosis_sources import DiagnosisSource
from ..models import Trajectory
from ..execution_view import _otel_execution
from ..span_quality import otel_quality
from ..registry import TrajectoryAdapter
from ..snapshots import refresh_projection


def refresh(trace):
    source = trace.otel
    if not source or not source.spans or source.adapter_version == otel_genai.PROJECTION_VERSION:
        return trace, None
    updated = otel_genai.rebuild_import(source, trace.source)
    return refresh_projection(trace, updated, otel_genai.PROJECTION_VERSION,
                              otel=updated.otel, runtime_inputs=updated.runtime_inputs)


def otel_diagnosis_sources(trace: Trajectory) -> dict[int, DiagnosisSource]:
    # Tool names and span titles are not agent identities.
    return {
        message.step: DiagnosisSource(
            agent_name=message.name if message.role == "assistant" else None,
            metadata={"source_refs": [ref.model_dump() for ref in message.source_refs]} if message.source_refs else {},
        )
        for message in trace.messages
        if message.source_refs or (message.role == "assistant" and message.name)
    }


ADAPTER = TrajectoryAdapter(
    id="otel_genai", label="OTel GenAI", matches=otel_genai.is_otlp, convert_batch=otel_genai.convert_envelopes,
    prepare_failure=refresh, diagnosis_sources=otel_diagnosis_sources,
    execution=_otel_execution, conversation=lambda data, offset: turn_page(data, otel_turns(data), offset),
    quality=otel_quality, quality_profile="span-tool-evidence-v3",
)
