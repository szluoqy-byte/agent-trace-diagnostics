"""Read GDEClaw ZIP bundles in memory, retaining the original archive."""

import base64
import hashlib
from io import BytesIO
import json
from pathlib import PurePosixPath
import stat
from zipfile import BadZipFile, LargeZipFile
from zlib import error as CompressionError

from tracelens.config import GDECLAW_IMPORT_MAX_BYTES
from tracelens.trajectories.models import GDEClawArchive

from ..gdeclaw_performance import capture_performance
from .gdeclaw import ArchiveExpansionBudget, convert_gdeclaw, is_gdeclaw, object_value, task_goal
from .gdeclaw_blobs import BODY, BlobResolver, JSON_OPTIONS, open_archive


MAX_ARCHIVE_MEMBERS = 2000
MAX_UNPACKED_BYTES = 40 * 1024 * 1024


def event_index(event, offset, length, resolver):
    keys = ("type", "seq", "id", "trace", "parent_trace", "call", "time", "agent",
            "root_session_id", "root_agent_id", "sequence_scope")
    indexed = {key: event[key] for key in keys if key in event}
    data = object_value(event.get("data"))
    data_keys = ("tool_name", "model", "agent_id", "tool_call_id", "request_id", "compaction_id", "status",
                 "state", "decision", "duration_ms", "reason", "trigger", "changed", "before_count", "after_count",
                 "error")
    preview = {key: value[:512] if isinstance(value, str) else value for key in data_keys
               if isinstance(value := data.get(key), (str, int, float, bool))}
    if data.get("error") and "error" not in preview:
        preview["error"] = True
    for name, fields in (
        ("message", ("role",)),
        ("response", ("role", "finished_reason", "finish_reason", "is_last", "success", "isError", "error")),
        ("execution", ("status", "timed_out", "exit_code")),
    ):
        if value := object_value(data.get(name)):
            preview[name] = {field: value[field] for field in fields
                             if isinstance(value.get(field), (str, bool, int))}
    indexed["data"] = preview
    indexed["_source_range"] = (offset, length)
    indexed["_has_input"] = any(data.get(key) is not None for key in ("input", "arguments", "messages"))
    indexed["_has_output"] = any(data.get(key) is not None for key in ("response", "output", "result", "message", "summary"))
    indexed["_has_request"] = (
        any(key in data for key in ("messages", "request", "input")) or BODY in data
    )
    indexed["_has_performance"] = bool(capture_performance(data) or BODY in data)
    if references := resolver.index(event):
        indexed["_content_refs"] = references
    return indexed


def goal_from_event(indexed, source, resolver):
    kind = indexed["type"]
    if kind not in {"trace.started", "message.observed"}:
        return ""
    if kind == "message.observed" and object_value(indexed["data"].get("message")).get("role") not in (None, "user"):
        return ""
    offset, length = indexed["_source_range"]
    record = json.loads(source[offset:offset + length].decode("utf-8-sig"), **JSON_OPTIONS)
    data = object_value(record.get("data"))
    field = "message" if kind == "message.observed" else "input"
    selected, _ = resolver.expand({key: value for key, value in data.items()
                                   if key in (field, "_trajectory_blob_ref")})
    return task_goal([{**record, "data": object_value(selected)}])


def archive_import_bytes(trajectories):
    archives, members = {}, {}
    index_bytes = 0
    for trace in trajectories:
        if trace.gdeclaw and (archive := trace.gdeclaw.archive):
            archives[archive.sha256] = len(archive.content_base64 or "")
            members[archive.sha256, archive.event_path] = archive.event_bytes
            index_bytes += archive.analysis_bytes
    return sum(archives.values()) + sum(members.values()) + index_bytes


def validate_members(archive):
    entries = archive.infolist()
    if len(entries) > MAX_ARCHIVE_MEMBERS or sum(item.file_size for item in entries) > MAX_UNPACKED_BYTES:
        raise ValueError("GDEClaw ZIP 最多包含 2000 个条目，解压总大小不超过 40 MiB")
    paths = set()
    for item in entries:
        name = item.filename.rstrip("/")
        path = PurePosixPath(name)
        kind = stat.S_IFMT(item.external_attr >> 16)
        if (not name or path.is_absolute() or path.as_posix() != name or ".." in path.parts
                or "\\" in name or ":" in name or any(ord(char) < 32 for char in name)
                or item.orig_filename != item.filename or name in paths
                or kind not in (0, stat.S_IFREG, stat.S_IFDIR) or item.flag_bits & 1):
            raise ValueError("GDEClaw ZIP 含有不受支持、重复或不安全的文件条目")
        paths.add(name)
    return [item for item in entries if not item.is_dir()]


def parse_gdeclaw_archive(content, filename, *, expanded_limit=GDECLAW_IMPORT_MAX_BYTES):
    try:
        with open_archive(content) as archive:
            files = validate_members(archive)
            if archive.testzip() is not None:
                raise ValueError("GDEClaw ZIP 存在校验失败的文件")
            original = base64.b64encode(content).decode("ascii")
            digest = hashlib.sha256(content).hexdigest()
            trajectories = []
            budget = ArchiveExpansionBudget(expanded_limit)
            budget.consume(len(original))
            for member in files:
                path = PurePosixPath(member.filename)
                if path.suffix.lower() != ".jsonl" or "_blobs" in path.parts:
                    continue
                source = archive.read(member)
                records = []
                resolver = BlobResolver(archive, member.filename)
                stream = BytesIO(source)
                while line := stream.readline():
                    offset = stream.tell() - len(line)
                    if not line.strip():
                        continue
                    if not records:
                        try:
                            header = json.loads(line.decode("utf-8-sig"), **JSON_OPTIONS)
                        except (ValueError, RecursionError):
                            if path.name.lower().startswith("events"):
                                raise
                            break
                        if not is_gdeclaw([header]):
                            if path.name.lower().startswith("events"):
                                raise ValueError("GDEClaw ZIP 的事件文件缺少 session.header")
                            break
                        record = header
                    else:
                        record = json.loads(line.decode("utf-8"), **JSON_OPTIONS)
                    if not isinstance(record, dict):
                        raise ValueError("GDEClaw 事件须为 JSON 对象")
                    records.append(event_index(record, offset, len(line), resolver))
                if not records:
                    continue
                budget.consume(member.file_size)
                provenance = GDEClawArchive(
                    content_base64=original, sha256=digest, event_path=member.filename,
                    file_count=len(files), blob_count=len(resolver.members), event_bytes=member.file_size,
                    indexed=True,
                )
                def goal_lookup(event):
                    return goal_from_event(event, source, resolver)

                for trace in convert_gdeclaw(records, filename, archive=provenance, budget=budget, goal_lookup=goal_lookup):
                    if len(trajectories) >= 50:
                        raise ValueError("单个 GDEClaw ZIP 最多包含 50 条轨迹")
                    trajectories.append(trace)
            if not trajectories:
                raise ValueError("GDEClaw ZIP 中没有找到带 session.header 的事件 JSONL")
            if len({trace.gdeclaw.archive.event_path for trace in trajectories}) > 1:
                for trace in trajectories:
                    trace.title += f" · {trace.gdeclaw.archive.event_path}"
            return trajectories
    except (BadZipFile, LargeZipFile, UnicodeError, OSError, RuntimeError, NotImplementedError,
            RecursionError, EOFError, CompressionError) as exc:
        raise ValueError("无法读取 GDEClaw ZIP，请检查压缩包和文件编码") from exc
