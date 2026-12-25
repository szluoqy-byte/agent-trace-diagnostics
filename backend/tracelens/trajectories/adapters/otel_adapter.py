"""OTLP envelopes from one file must be grouped before resolving trace and span IDs."""

from collections import defaultdict

from . import otel_genai
from ..conversation_view import otel_turns, turn_page
from ..diagnosis_sources import DiagnosisSource
from ..execution_model import execution_trace
from ..models import Trajectory
from ..span_execution import otel_execution
from ..span_quality import otel_quality
from ..registry import TrajectoryAdapter
from ..snapshots import refresh_projection


def refresh(trace):
    source = trace.otel
    if not source or not source.spans or source.adapter_version == otel_genai.PROJECTION_VERSION:
        return trace, None
    updated = otel_genai.rebuild_import(source, trace.source)
    if updated.linear_error:
        # Never substitute a display-only span index for an older message snapshot.
        raise ValueError(updated.linear_error)
    return refresh_projection(trace, updated, otel_genai.PROJECTION_VERSION,
                              otel=updated.otel, runtime_inputs=updated.runtime_inputs,
                              task_description=updated.task_description)


def otel_diagnosis_sources(trace: Trajectory) -> dict[int, DiagnosisSource]:
    refs = defaultdict(list)
    if trace.otel and trace.otel.spans:
        # Execution identifiers are normalized for joining spans. Preserve the
        # original ID spelling and trace association in the engine's contract.
        original = {(m.step, r.span_id.lower(), r.attribute, r.message_index): r
                    for m in trace.messages for r in m.source_refs}
        for edge in execution_trace(trace).step_sources:
            ref = original[edge.step, edge.span_id, edge.field, edge.message_index]
            refs[edge.step].append(ref.model_dump())
    else:
        # Older stored reports can retain message citations without the spans.
        for message in trace.messages:
            if message.source_refs:
                refs[message.step] = [ref.model_dump() for ref in message.source_refs]
    # Tool names and span titles are not agent identities.
    return {
        message.step: DiagnosisSource(
            agent_name=message.name if message.role == "assistant" else None,
            metadata={"source_refs": refs[message.step]} if message.step in refs else {},
        )
        for message in trace.messages
        if message.step in refs or (message.role == "assistant" and message.name)
    }


ADAPTER = TrajectoryAdapter(
    id="otel_genai", label="OTel GenAI", matches=otel_genai.is_otlp, convert_batch=otel_genai.convert_envelopes,
    prepare_failure=refresh, diagnosis_sources=otel_diagnosis_sources,
    normalize=otel_execution, conversation=lambda data, offset: turn_page(data, otel_turns(data), offset),
    quality=otel_quality, quality_profile="otel-tool-evidence-v4",
)
