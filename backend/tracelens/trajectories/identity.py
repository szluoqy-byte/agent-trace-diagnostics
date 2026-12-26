"""Content identity of one captured trajectory, independent of diagnosis and verdict."""

from hashlib import sha256
import json

from .models import Trajectory, trajectory_format


def legacy_fingerprint(trace: Trajectory) -> str:
    """Used by message-only imports and for restoring old DeepAgent rows without spans."""
    return sha256(trace.input_json(fingerprint=True).encode()).hexdigest()


def _fields(value) -> dict:
    # Avoid copying all projected messages or the original ZIP for a digest of its manifest.
    return value if isinstance(value, dict) else vars(value)


def has_source(trace: Trajectory | dict) -> bool:
    data = _fields(trace)
    return bool(data.get("deepagent") or data.get("gdeclaw") or data.get("adapter_source") is not None
                or (data.get("otel") and _fields(data["otel"]).get("spans")))


def _capture(data: dict):
    if data.get("deepagent"):
        source = _fields(data["deepagent"])
        # Export time, file-level outcome and span list order are not execution evidence.
        return source["trace_id"], sorted(source["spans"], key=lambda span: span["span_id"])
    if data.get("otel") and (source := _fields(data["otel"])).get("spans"):
        # Envelope positions can change when another trace is exported in the same batch.
        spans = [(item.get("span", item), item.get("resource", {}), item.get("scope", {}))
                 for item in source["spans"]]
        return source["trace_id"], sorted(spans, key=lambda row: row[0].get("spanId", ""))
    if data.get("gdeclaw"):
        source = _fields(data["gdeclaw"])
        if source.get("archive"):
            # A ZIP member can contain multiple sessions, even with the same root session ID.
            # Do not hash its derived event index, resolver statistics or inlined ZIP again.
            archive = _fields(source["archive"])
            header_offset = source["records"][0].get("_source_range", [0])[0]
            return archive["sha256"], archive["event_path"], source["session_id"], header_offset
        return source["session_id"], source["records"]

    # A portable payload can contain only exporter metadata. Keep task identity and
    # messages without a backing call, so shared metadata cannot collapse distinct runs.
    source = _fields(data.get("adapter_source") or {})
    calls = [_fields(call) for call in source.get("calls", [])]
    covered = {step for call in calls for step in call["steps"]}
    messages = [(m["role"], m.get("name", ""), m["content"]) for m in map(_fields, data["messages"])
                if m["step"] not in covered]
    # Older portable sources predate optional native fields. Empty raw data is
    # omitted on serialization and must likewise be absent from the in-memory key.
    captured = [{key: value for key, value in call.items() if key != "steps" and (key != "raw" or value)}
                for call in calls]
    return (data["task_id"], data.get("task_description", ""), messages, captured,
            source.get("payload", {}), source.get("time_origin_unix_us"))


def source_digest(trace: Trajectory | dict) -> str:
    data = _fields(trace)
    key = ["trace-source-v1", trajectory_format(data), _capture(data)]
    encoded = json.dumps(key, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(encoded.encode()).hexdigest()


def source_ref(trace: Trajectory | dict) -> str:
    """Opaque logical address, free of user paths and packet content."""
    return f"artifact://sha256/{source_digest(trace)}"


def fingerprint(trace: Trajectory) -> str:
    return source_digest(trace) if has_source(trace) else legacy_fingerprint(trace)
