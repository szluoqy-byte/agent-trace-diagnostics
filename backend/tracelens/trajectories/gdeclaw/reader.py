"""Read selected events from a GDEClaw archive without hydrating the session."""

import json
from base64 import b64decode
from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from threading import Lock

from ..body_references import BODY
from .blobs import JSON_OPTIONS, MAX_BLOB_TOTAL, ArchiveBodyLimit, BlobResolver, open_archive
from .events import object_value, ordered_records

EVENT_CACHE_BYTES = 32 * 1024 * 1024
_event_cache = OrderedDict()
_event_cache_lock = Lock()


def read_event_file(archive, key):
    with _event_cache_lock:
        if (cached := _event_cache.get(key)) is not None:
            _event_cache.move_to_end(key)
            return cached
    content = archive.read(key[1])
    if len(content) <= EVENT_CACHE_BYTES:
        with _event_cache_lock:
            _event_cache[key] = content
            _event_cache.move_to_end(key)
            total = sum(map(len, _event_cache.values()))
            while total > EVENT_CACHE_BYTES:
                _, removed = _event_cache.popitem(last=False)
                total -= len(removed)
    return content


class GDEClawReader:
    def __init__(self, source, archive=None, event_path=None):
        self.records = source["records"]
        self.archive = archive
        self.event_path = event_path
        self.key = ((source["archive"]["sha256"], event_path) if archive else None)
        self.resolver = BlobResolver(archive, event_path) if archive else None
        self._source = None
        self.order = {}
        self.observed = defaultdict(list)
        for step, (number, record) in enumerate(ordered_records(self.records)):
            self.order[number] = step
            if record["type"] == "message.observed" and isinstance(record.get("id"), str):
                self.observed[self.scope(record), record["id"]].append(number)

    @staticmethod
    def scope(record):
        trace = record.get("trace")
        return trace if isinstance(trace, str) else None

    def raw(self, number):
        record = self.records[number - 1]
        if self.archive and (location := record.get("_source_range")):
            if self._source is None:
                self._source = read_event_file(self.archive, self.key)
            offset, length = location
            return json.loads(self._source[offset:offset + length].decode("utf-8-sig"), **JSON_OPTIONS)
        return record

    def earlier_messages(self, record, reference, number):
        return [candidate for candidate in self.observed.get((self.scope(record), reference), [])
                if self.order[candidate] < self.order[number]]

    def event(self, number, fields=None, *, follow_messages=True, expand_blocks=True, record=None):
        record = self.raw(number) if record is None else record
        if fields is not None:
            data = object_value(record.get("data"))
            record = {**record, "data": {key: value for key, value in data.items() if key in fields or key == BODY}}
        if not follow_messages:
            return self.resolver.expand(record, expand_blocks=expand_blocks) if self.resolver else (record, [])

        resolver = self.resolver or BlobResolver()
        links = []
        messages = {}
        remaining = MAX_BLOB_TOTAL

        def lookup(reference):
            nonlocal remaining
            sources = self.earlier_messages(record, reference, number)
            if len(sources) != 1:
                return None, "ambiguous_event" if sources else "missing_event"
            if reference not in messages:
                source = object_value(self.raw(sources[0]).get("data"))
                expanded, nested = resolver.expand({key: value for key, value in source.items()
                                                    if key in {"message", BODY}}, expand_blocks=expand_blocks)
                links.extend(nested)
                message = object_value(expanded).get("message")
                messages[reference] = message, len(json.dumps(message, ensure_ascii=False).encode())
            message, size = messages[reference]
            if message is None:
                return None, "missing_event_body"
            remaining -= size
            if remaining < 0:
                raise ArchiveBodyLimit("GDEClaw 单条事件展开后的消息正文超过大小上限")
            return message, None

        expanded, direct = resolver.expand(record, message_lookup=lookup, expand_blocks=expand_blocks)
        return expanded, direct + links


@contextmanager
def read_gdeclaw(source):
    archive = source.get("archive")
    if archive and archive.get("content_base64"):
        with open_archive(b64decode(archive["content_base64"])) as bundle:
            yield GDEClawReader(source, bundle, archive["event_path"])
    elif archive and archive.get("indexed"):
        raise ValueError("GDEClaw 原始归档不可用")
    else:
        yield GDEClawReader(source)
