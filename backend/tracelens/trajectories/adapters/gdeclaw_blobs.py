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
FIELDS = {"toolset_ref": "toolset", "model_config_ref": "model_config"}
MESSAGE_LISTS = {"removed_message_refs", "after_message_refs"}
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


def reference_name(value):
    if isinstance(value, dict):
        value = next((value[key] for key in ("path", "filename", "key", "ref", "sha256")
                      if isinstance(value.get(key), str) and value[key]), None)
    return value if isinstance(value, str) and value else None


def json_pointer(path):
    return "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in path)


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
    def __init__(self, archive, event_path, *, bounded_view=False):
        self.archive = archive
        self.template = PurePosixPath(event_path).name == "events_template.jsonl"
        folder = PurePosixPath(event_path).parent / "_blobs"
        files = [PurePosixPath(member.filename) for member in archive.infolist() if not member.is_dir()]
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
                raise ValueError("GDEClaw 压缩 blob 展开后超过大小上限")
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

    def expand(self, value, *, seen=None):
        """Return resolved data plus an occurrence map; never modify original records."""
        links = []
        expanded_bytes = 0

        def resolve(reference, path, stack):
            nonlocal expanded_bytes
            name = reference_name(reference)
            member, match = self.find(name)
            link = {"pointer": json_pointer(path), "reference": name, "status": match}
            links.append(link)
            if member is None:
                return False, None
            link.update(member=member, match=match)
            if member in stack or len(stack) >= 24:
                link["status"] = "nested_reference"
                return False, None
            blob, status = self.read(member)
            if status == "resolved" and match == "template" and not template_body_matches(member, blob):
                status = "template_mismatch"
            link["status"] = status
            if status != "resolved":
                return False, None
            if seen is not None and member in seen:
                link["first_step"] = seen[member]
                return False, None
            size = self.sizes[member]
            if self.view_remaining is not None:
                if size > self.view_remaining:
                    link["status"] = "deferred"
                    return False, None
                self.view_remaining -= size
            expanded_bytes += size
            if len(links) > 20000 or expanded_bytes > MAX_BLOB_TOTAL:
                raise ValueError("GDEClaw 单条事件展开后的引用数量或大小超过上限")
            nested = walk(blob, (*path, "$blob"), (*stack, member))
            return True, nested

        def walk(item, path, stack):
            if isinstance(item, list):
                return [walk(value, (*path, index), stack) for index, value in enumerate(item)]
            if not isinstance(item, dict):
                return item
            output = {key: walk(value, (*path, key), stack) for key, value in item.items()}
            if BODY in item:
                link_index = len(links)
                found, body = resolve(item[BODY], (*path, BODY), stack)
                if found:
                    output.pop(BODY)
                    if not output:
                        return body
                    if isinstance(body, dict):
                        if any(key in body and body[key] != value for key, value in output.items()):
                            links[link_index]["blob_fields"] = body
                        return {**body, **output}
                    if "content" in output and output["content"] != body:
                        links[link_index]["captured_content"] = output["content"]
                    return {**output, "content": body}
            for key, field in FIELDS.items():
                if key in item:
                    link_index = len(links)
                    found, body = resolve(item[key], (*path, key), stack)
                    if found:
                        if field in output and output[field] != body:
                            links[link_index]["blob_fields"] = body
                        output.setdefault(field, body)
            for key in MESSAGE_LISTS:
                values = item.get(key)
                if isinstance(values, list):
                    # Message event ids remain intact. Blob-shaped entries can
                    # carry newly observed input as well as a reference.
                    for index, reference in enumerate(values):
                        name = reference_name(reference) or ""
                        if name.endswith((".json", ".json.gz", TRUNCATED)) or name.startswith("_blobs/"):
                            found, body = resolve(reference, (*path, key, index), stack)
                            if found:
                                output.setdefault(key + "_resolved", {})[str(index)] = body
            return output

        return walk(value, (), ()), links


def open_archive(content):
    return ZipFile(BytesIO(content))
