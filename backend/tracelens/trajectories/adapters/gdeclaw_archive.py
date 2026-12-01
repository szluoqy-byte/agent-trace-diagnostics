"""Read GDEClaw ZIP bundles in memory, retaining the original archive."""

import base64
import hashlib
import json
from pathlib import PurePosixPath
import stat
from zipfile import BadZipFile, LargeZipFile
from zlib import error as CompressionError

from tracelens.trajectories.models import GDEClawArchive

from .gdeclaw import convert_gdeclaw, is_gdeclaw
from .gdeclaw_blobs import BlobResolver, JSON_OPTIONS, open_archive


MAX_ARCHIVE_MEMBERS = 2000
MAX_UNPACKED_BYTES = 40 * 1024 * 1024
MAX_EXPANDED_ARCHIVES_BYTES = 80 * 1024 * 1024


def archive_import_bytes(trajectories):
    return sum(len(archive.content_base64) + archive.event_bytes + archive.analysis_bytes
               for trace in trajectories if trace.gdeclaw and (archive := trace.gdeclaw.archive))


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


def parse_gdeclaw_archive(content, filename):
    try:
        with open_archive(content) as archive:
            files = validate_members(archive)
            if archive.testzip() is not None:
                raise ValueError("GDEClaw ZIP 存在校验失败的文件")
            original = base64.b64encode(content).decode("ascii")
            digest = hashlib.sha256(content).hexdigest()
            trajectories = []
            expanded_size = 0
            for member in files:
                path = PurePosixPath(member.filename)
                if path.suffix.lower() != ".jsonl" or "_blobs" in path.parts:
                    continue
                try:
                    text = archive.read(member).decode("utf-8-sig")
                except UnicodeError:
                    if path.name.lower().startswith("events"):
                        raise
                    continue
                lines = [line for line in text.split("\n") if line.strip()]
                if not lines:
                    continue
                try:
                    header = json.loads(lines[0], **JSON_OPTIONS)
                except (ValueError, RecursionError):
                    if path.name.lower().startswith("events"):
                        raise
                    continue
                if not is_gdeclaw([header]):
                    if path.name.lower().startswith("events"):
                        raise ValueError("GDEClaw ZIP 的事件文件缺少 session.header")
                    continue
                records = [header, *(json.loads(line, **JSON_OPTIONS) for line in lines[1:])]
                resolver = BlobResolver(archive, member.filename)
                provenance = GDEClawArchive(
                    content_base64=original, sha256=digest, event_path=member.filename,
                    file_count=len(files), blob_count=len(resolver.members), event_bytes=member.file_size,
                )
                for trace in convert_gdeclaw(records, filename, archive=provenance, resolver=resolver):
                    if len(trajectories) >= 50:
                        raise ValueError("单个 GDEClaw ZIP 最多包含 50 条轨迹")
                    expanded_size += archive_import_bytes([trace])
                    if expanded_size > MAX_EXPANDED_ARCHIVES_BYTES:
                        raise ValueError("GDEClaw ZIP 转换后的轨迹与原始归档超过大小上限")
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
