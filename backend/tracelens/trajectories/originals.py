"""Downloadable captures, independent of business results and diagnosis projections."""

import json
import re

from .models import LEGACY_SOURCES, OriginalFile
from .registry import reader_for


def json_file(records, jsonl=False):
    if jsonl:
        body = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records)
        return OriginalFile(extension="jsonl", content=body.encode())
    body = json.dumps(records[0] if len(records) == 1 else records, ensure_ascii=False, separators=(",", ":"))
    return OriginalFile(extension="json", content=body.encode())


def retain_json(adapter, traces, records, content, jsonl):
    """Never attach sibling records to a trace, even if the importer skipped them."""
    if not traces:
        return
    if adapter.partition_records:
        groups = adapter.partition_records(records)
        if not isinstance(groups, dict) or len({trace.task_id for trace in traces}) != len(traces):
            raise ValueError(f"{adapter.label} 原始记录必须按唯一的任务 ID 分组")
    elif len(traces) == 1:
        groups = {traces[0].task_id: records}
    else:
        # The adapter already keeps per-trace native records in its source.
        return
    for trace in traces:
        selected = groups.get(trace.task_id)
        if not isinstance(selected, list) or not selected or not all(isinstance(row, dict) for row in selected):
            raise ValueError(f"{adapter.label} 缺少对应轨迹的原始记录")
        # A converter may skip entire rows or select only part of one native envelope.
        if content is not None and len(groups) == 1 and selected == records:
            trace.original_file = OriginalFile(extension="jsonl" if jsonl else "json", content=content)
        else:
            trace.original_file = json_file(selected, jsonl)


def stored_original(data):
    """Prefer native records. Historical message-only rows have no upload to recover."""
    jsonl = bool(re.search(r"\.jsonl(?::\d+)?$", data.get("source") or "", re.I))
    adapter = reader_for(data)
    if adapter and adapter.restore_original:
        original = adapter.restore_original(data, jsonl)
        if original is not None:
            return original
    records = (data.get("adapter_source") or {}).get("payload", {}).get("records")
    if isinstance(records, list) and records:
        return json_file(records, jsonl)
    fields = ("input_format", "dataset", "task_id", "task_description", "context", "runtime_inputs",
              "messages", "adapter_source")
    # Do not lose retained native records if their original reader is no longer installed.
    fields += tuple(key for key, _ in LEGACY_SOURCES if data.get(key))
    return json_file([{key: data[key] for key in fields if key in data}])
