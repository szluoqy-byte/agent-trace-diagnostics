"""Downloadable captures, independent of business results and diagnosis projections."""

from collections import defaultdict
from itertools import groupby
import json
import re

from .models import OriginalFile


def _json_file(records, jsonl=False):
    if jsonl:
        body = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records)
        return OriginalFile(extension="jsonl", content=body.encode())
    body = json.dumps(records[0] if len(records) == 1 else records, ensure_ascii=False, separators=(",", ":"))
    return OriginalFile(extension="json", content=body.encode())


def _otel_documents(envelopes):
    """Split even within one scope. Non-GenAI traces can be skipped by the importer."""
    documents = defaultdict(list)
    for envelope in envelopes:
        resources = defaultdict(list)
        for resource in envelope["resourceSpans"]:
            scopes = defaultdict(list)
            for scope in resource.get("scopeSpans", []):
                spans = defaultdict(list)
                for span in scope.get("spans", []):
                    spans[span["traceId"].lower()].append(span)
                for key, items in spans.items():
                    scopes[key].append({**scope, "spans": items})
            for key, items in scopes.items():
                resources[key].append({**resource, "scopeSpans": items})
        for key, items in resources.items():
            documents[key].append({**envelope, "resourceSpans": items})
    return documents


def retain_json(traces, records, content, jsonl):
    """Keep file bytes only when this entire upload belongs to one trace."""
    if not traces:
        return
    if traces[0].otel:
        documents = _otel_documents(records)
        if len(documents) > 1:
            for trace in traces:
                trace.original_file = _json_file(documents[trace.otel.trace_id], jsonl)
            return
    # Multi-session AMS records and multi-trace DeepAgent exports are already
    # stored per trace. Never attach the whole input file to any of those rows.
    if len(traces) == 1:
        if content is not None:
            traces[0].original_file = OriginalFile(extension="jsonl" if jsonl else "json", content=content)
        else:
            traces[0].original_file = _json_file(records, jsonl)


def _stored_otlp(spans):
    """Restore envelope order from the locations saved before original files were retained."""
    positioned = []
    for index, item in enumerate(spans):
        indices = re.findall(r"\[(\d+)\]", item.get("location") or "")
        position = tuple(map(int, indices)) if len(indices) == 4 else (0, index, 0, 0)
        positioned.append((position, item))
    positioned.sort(key=lambda row: row[0])
    documents = []
    for _, document in groupby(positioned, key=lambda row: row[0][0]):
        resources = []
        for _, resource in groupby(document, key=lambda row: row[0][1]):
            rows = list(resource)
            scopes = []
            for _, scope in groupby(rows, key=lambda row: row[0][2]):
                entries = [item for _, item in scope]
                scopes.append({"scope": entries[0].get("scope", {}), "spans": [e.get("span", e) for e in entries]})
            resources.append({"resource": rows[0][1].get("resource", {}), "scopeSpans": scopes})
        documents.append({"resourceSpans": resources})
    return documents


def stored_original(data):
    """Use saved native records first. Historical message-only rows have no upload to recover."""
    jsonl = bool(re.search(r"\.jsonl(?::\d+)?$", data.get("source") or "", re.I))
    if source := data.get("deepagent"):
        meta = source.get("export_metadata") or {}
        return _json_file([{**meta, "result": {**meta.get("result", {}), "spans": source["spans"]}}], jsonl)
    if spans := (data.get("otel") or {}).get("spans"):
        return _json_file(_stored_otlp(spans), jsonl)
    records = (data.get("adapter_source") or {}).get("payload", {}).get("records")
    if isinstance(records, list) and records:
        return _json_file(records, jsonl)
    fields = ("input_format", "dataset", "task_id", "task_description", "context", "runtime_inputs",
              "messages", "adapter_source")
    return _json_file([{key: data[key] for key in fields if key in data}])
