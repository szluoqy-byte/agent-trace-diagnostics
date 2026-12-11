"""Resolve captured GDEClaw references against an archive-local blob directory."""

from collections import defaultdict
from gzip import GzipFile
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
from zipfile import ZipFile
from zlib import error as CompressionError


MAX_BLOB_BYTES = 20 * 1024 * 1024
MAX_BLOB_TOTAL = 40 * 1024 * 1024
BODY = "_trajectory_blob_ref"
BLOCK = "_trajectory_block_ref"
FIELDS = {"toolset_ref": "toolset", "model_config_ref": "model_config"}
MESSAGE_LISTS = {"removed_message_refs": "removed_messages", "after_message_refs": "after_messages"}
UNAVAILABLE = "_gdeclaw_unavailable"
CAPTURED_FIELDS = "_gdeclaw_captured_fields"
TEMPLATE_NAMES = {"system-prompt": "system_template.json", "model-config": "model_template.json",
                  "skill-text": "skill_template.json", "toolset": "toolset_template.json"}
DIGESTED_NAME = re.compile(r"^([a-z][a-z-]*)-([a-f0-9]{32,64})(?:\.|$)")
TRUNCATED = "...<truncated>"


def unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("GDEClaw JSON 含有重复字段名")
    return value


def invalid_constant(_value):
    raise ValueError("GDEClaw JSON 含有非标准数值")


JSON_OPTIONS = {"object_pairs_hook": unique_object, "parse_constant": invalid_constant}


class ArchiveBodyLimit(ValueError):
    pass


def reference_name(value):
    if isinstance(value, dict):
        value = next((value[key] for key in ("path", "filename", "key", "ref", "sha256")
                      if isinstance(value.get(key), str) and value[key]), None)
    return value if isinstance(value, str) and value else None


def merge_fields(original, replacement):
    collisions = {key: original[key] for key, value in replacement.items() if key in original and original[key] != value}
    merged = {**original, **replacement}
    if collisions:
        if CAPTURED_FIELDS in merged:
            collisions[CAPTURED_FIELDS] = merged[CAPTURED_FIELDS]
        merged[CAPTURED_FIELDS] = collisions
    return merged


def template_body_matches(member, value):
    kind = PurePosixPath(member).name
    if kind == "system_template.json":
        return isinstance(value, dict) and value.get("role") == "system" and "content" in value
    if kind == "model_template.json":
        return isinstance(value, dict) and "parameters" in value
    if kind == "skill_template.json":
        return isinstance(value, str)
    return kind == "toolset_template.json" and isinstance(value, list)


class BlobResolver:
    def __init__(self, archive=None, event_path="", *, bounded_view=False):
        self.archive = archive
        self.template = PurePosixPath(event_path).name == "events_template.jsonl"
        folder = PurePosixPath(event_path).parent / "_blobs"
        files = [PurePosixPath(member.filename) for member in archive.infolist() if not member.is_dir()] if archive else []
        if not any(path.is_relative_to(folder) for path in files):
            folder = PurePosixPath("_blobs")
        self.members = {path.relative_to(folder).as_posix(): path.as_posix() for path in files if path.is_relative_to(folder)}
        self.aliases = defaultdict(list)
        for relative in self.members:
            name = PurePosixPath(relative).name
            self.aliases[name].append(relative)
            if name.endswith((".json", ".json.gz")):
                self.aliases[name.removesuffix(".gz").removesuffix(".json")].append(relative)
            if digest := DIGESTED_NAME.match(name):
                self.aliases[digest.group(2)].append(relative)
        self.cache = {}
        self.sizes = {}
        self.inflated = 0
        self.view_remaining = MAX_BLOB_TOTAL if bounded_view else None

    def find(self, reference):
        if not reference or "://" in reference or "\\" in reference:
            return None, "missing"
        truncated = reference.endswith(TRUNCATED)
        token = reference.removesuffix(TRUNCATED)
        path = PurePosixPath(token)
        if path.is_absolute() or ".." in path.parts:
            return None, "missing"
        if "_blobs" in path.parts:
            token = "/".join(path.parts[path.parts.index("_blobs") + 1:])
        if token in self.members:
            return self.members[token], "exact"
        name = PurePosixPath(token).name
        if name != token:
            return None, "missing"
        canonical = name.removesuffix(".gz").removesuffix(".json")
        matches = list(dict.fromkeys(self.aliases.get(name) or self.aliases.get(canonical, [])))
        if truncated and DIGESTED_NAME.match(name):
            matches = [key for key in self.members if PurePosixPath(key).name.startswith(name)]
        if len(matches) == 1:
            return self.members[matches[0]], "prefix" if truncated else "alias"
        if matches:
            return None, "ambiguous"
        pattern = DIGESTED_NAME.match(name)
        if self.template and pattern:
            alias = TEMPLATE_NAMES.get(pattern.group(1))
            if alias in self.members:
                return self.members[alias], "template"
        return None, "missing"

    def is_blob_reference(self, reference):
        name = reference_name(reference) or ""
        return bool(name.endswith((".json", ".json.gz", TRUNCATED))
                    or "_blobs" in PurePosixPath(name).parts or self.find(name)[0])

    def index(self, record):
        """Locate archive members without decompressing any referenced body."""
        refs = []

        def append(value, path):
            member, status = self.find(reference_name(value))
            refs.append({"path": path, "member": member, "status": status})

        def walk(value, path):
            if isinstance(value, dict):
                for key, child in value.items():
                    location = path + [key]
                    if key in {BODY, BLOCK} or key in FIELDS:
                        append(child, location)
                    elif key in MESSAGE_LISTS and isinstance(child, list):
                        for index, reference in enumerate(child):
                            if self.is_blob_reference(reference):
                                append(reference, location + [index])
                    else:
                        walk(child, location)
            elif isinstance(value, list):
                for index, child in enumerate(value):
                    walk(child, path + [index])

        walk(record, [])
        return refs

    def read(self, member):
        if member in self.cache:
            return self.cache[member]
        if not member.endswith((".json", ".json.gz")):
            self.cache[member] = (None, "binary")
            return self.cache[member]
        raw = self.archive.read(member)
        if member.endswith(".gz"):
            limit = min(MAX_BLOB_BYTES, MAX_BLOB_TOTAL - self.inflated)
            try:
                with GzipFile(fileobj=BytesIO(raw)) as stream:
                    raw = stream.read(limit + 1)
            except (OSError, EOFError, CompressionError):
                self.cache[member] = (None, "invalid_gzip")
                return self.cache[member]
            if len(raw) > limit:
                raise ArchiveBodyLimit("GDEClaw 压缩 blob 展开后超过大小上限")
            self.inflated += len(raw)
        self.sizes[member] = len(raw)
        try:
            value = json.loads(raw, **JSON_OPTIONS)
        except (ValueError, UnicodeError, RecursionError):
            result = (None, "invalid_json")
        else:
            result = (value, "resolved")
        self.cache[member] = result
        return result

    def expand(self, value, *, message_lookup=None, expand_blocks=True, stop_at=None):
        """Expand archive locators, optionally walking a list tail to a resolved boundary."""
        links = []
        expanded_bytes = 0

        def resolve(reference, stack):
            nonlocal expanded_bytes
            name = reference_name(reference)
            member, match = self.find(name)
            link = {"status": match}
            links.append(link)
            if len(links) > 20000:
                raise ArchiveBodyLimit("GDEClaw 单条事件展开后的引用数量超过上限")
            if member is None:
                return False, {UNAVAILABLE: match}
            link.update(member=member, match=match)
            if member in stack or len(stack) >= 24:
                link["status"] = "nested_reference"
                return False, {UNAVAILABLE: link["status"]}
            blob, status = self.read(member)
            if status == "resolved" and match == "template" and not template_body_matches(member, blob):
                status = "template_mismatch"
            link["status"] = status
            if status != "resolved":
                return False, {UNAVAILABLE: status}
            size = self.sizes[member]
            if self.view_remaining is not None:
                if size > self.view_remaining:
                    link["status"] = "deferred"
                    return False, {UNAVAILABLE: link["status"]}
                self.view_remaining -= size
            expanded_bytes += size
            if expanded_bytes > MAX_BLOB_TOTAL:
                raise ArchiveBodyLimit("GDEClaw 单条事件展开后的引用数量或大小超过上限")
            nested = walk(blob, (*stack, member))
            return True, nested

        def message_body(reference):
            body, reason = message_lookup(reference)
            if reason is None:
                return body
            links.append({"status": reason})
            return {UNAVAILABLE: reason}

        def walk(item, stack):
            if isinstance(item, list):
                return [walk(value, stack) for value in item]
            if not isinstance(item, dict):
                return item
            if BLOCK in item:
                if not expand_blocks:
                    return item
                link_index = len(links)
                found, block = resolve(item[BLOCK], stack)
                if not found or isinstance(block, dict) and UNAVAILABLE in block:
                    return block
                if isinstance(block, str):
                    block = {"type": "text", "text": block}
                if isinstance(block, dict):
                    if isinstance(block.get("type"), str) and block["type"]:
                        return merge_fields({key: child for key, child in item.items() if key != BLOCK}, block)
                    if isinstance(text := block.get("text", block.get("content")), str):
                        return merge_fields({key: child for key, child in item.items() if key != BLOCK},
                                            {**block, "type": "text", "text": text})
                links[link_index]["status"] = "invalid_block"
                return {UNAVAILABLE: "invalid_block"}
            output = {key: walk(value, stack) for key, value in item.items()
                      if key != BODY and key not in FIELDS}
            for key, field in MESSAGE_LISTS.items():
                if not isinstance(item.get(key), list):
                    continue
                values = output.pop(key)
                for index, reference in enumerate(item[key]):
                    if self.is_blob_reference(reference):
                        _, values[index] = resolve(reference, stack)
                    elif message_lookup is not None and isinstance(reference, str) and reference:
                        values[index] = message_body(reference)
                output = merge_fields(output, {field: values})
            if message_lookup is not None and isinstance(ref := item.get("message_event_id"), str) and ref:
                del output["message_event_id"]
                output = merge_fields(output, {"message": message_body(ref)})
            if BODY in item:
                _, body = resolve(item[BODY], stack)
                if not output and not item.keys() & FIELDS.keys():
                    return body
                if isinstance(body, dict):
                    # The exporter may keep a short preview beside the reference.
                    output = merge_fields(output, body)
                else:
                    output = merge_fields(output, {"content": body})
            for key, field in FIELDS.items():
                if key in item:
                    found, body = resolve(item[key], stack)
                    if found:
                        output = merge_fields(output, {field: body})
                    else:
                        output.setdefault(field, body)
            return output

        if stop_at is not None:
            tail = []
            for item in reversed(value):
                block = walk(item, ())
                tail.append(block)
                if stop_at(block):
                    break
            return list(reversed(tail)), links
        return walk(value, ()), links


def open_archive(content):
    return ZipFile(BytesIO(content))
