"""Bind archive import, lazy evidence selection and source views to GDEClaw."""

from .gdeclaw import is_gdeclaw
from .gdeclaw_archive import archive_import_bytes, parse_gdeclaw_archive
from .gdeclaw_input import project_failure_trace
from ..conversation_view import archive_turns, turn_page
from ..diagnosis_sources import DiagnosisSource, EventType
from ..models import Trajectory
from ..gdeclaw_quality import GDECLAW_TOOL_EVIDENCE_VERSION, gdeclaw_quality
from ..gdeclaw_view import build_gdeclaw_view, gdeclaw_sources
from ..registry import TrajectoryAdapter


GDECLAW_ZIP_REQUIRED = "GDEClaw 轨迹仅支持 ZIP 导入，请上传包含事件文件及相关正文的 ZIP 归档"


def reject_loose_records(data, filename):
    raise ValueError(GDECLAW_ZIP_REQUIRED)


def validate_import(trace):
    if not trace.gdeclaw or not trace.gdeclaw.archive:
        raise ValueError(GDECLAW_ZIP_REQUIRED)


def matches_zip(content, filename):
    return filename.lower().endswith(".zip") or content.startswith((b"PK\x03\x04", b"PK\x05\x06"))


_GDECLAW_EVENTS: dict[str, EventType] = {
    "trace.started": "agent_step",
    "trace.completed": "agent_step",
    "model.call.started": "model_input",
    "model.call.completed": "model_output",
    "tool.queued": "tool_request",
    "tool.started": "tool_request",
    "tool.completed": "tool_response",
    "tool.error": "error",
    "approval.resolved": "human_feedback",
}


def gdeclaw_diagnosis_sources(trace: Trajectory) -> dict[int, DiagnosisSource]:
    if not trace.gdeclaw:
        return {}
    spans = gdeclaw_sources(trace)
    types = {f"gdeclaw:{index}": row["type"] for index, row in enumerate(trace.gdeclaw.records, 1)}
    sources = {}
    for message in trace.messages:
        span_id, kind, owner, parent = spans.get(message.step, (None, None, None, None))
        native_type = types.get(message.source_step)
        sources[message.step] = DiagnosisSource(
            span_id=span_id, span_kind=kind, agent_name=owner, parent_step=parent,
            event_type=_GDECLAW_EVENTS.get(native_type, "observation") if native_type else None,
            metadata={"gdeclaw_type": native_type} if native_type else {},
        )
    return sources


ADAPTER = TrajectoryAdapter(
    id="gdeclaw", label="GDEClaw", extensions=(".zip",),
    matches=lambda row: is_gdeclaw([row]), convert_batch=reject_loose_records,
    matches_file=matches_zip, file_fallback=True, parse_file=lambda content, name, limit: parse_gdeclaw_archive(
        content, name, expanded_limit=limit),
    expanded_bytes=archive_import_bytes, validate_import=validate_import,
    prepare_failure=project_failure_trace, diagnosis_sources=gdeclaw_diagnosis_sources,
    execution=build_gdeclaw_view,
    conversation=lambda data, offset: turn_page(data, archive_turns(data["gdeclaw"]["records"]), offset),
    quality=gdeclaw_quality, quality_profile=GDECLAW_TOOL_EVIDENCE_VERSION,
)
