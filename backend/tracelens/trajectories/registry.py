"""Discover trusted, installed source adapters. Uploads never supply module names."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import cache
from importlib import import_module
from pkgutil import iter_modules
import re
from types import MappingProxyType
from typing import TYPE_CHECKING

from . import adapters
from .diagnosis_sources import DiagnosisSource
from .models import FORMAT_ID, AdapterSource, Trajectory

if TYPE_CHECKING:
    from .execution_model import ExecutionTrace
    from .quality_evidence import QualitySource


@dataclass(frozen=True, slots=True, kw_only=True)
class TrajectoryAdapter:
    """JSON records are independent unless a converter explicitly groups a file's records."""
    id: str
    label: str
    extensions: tuple[str, ...] = (".json", ".jsonl")
    matches: Callable[[dict], bool] | None = None
    convert: Callable[[dict, str], list[Trajectory]] | None = None
    convert_batch: Callable[[list[dict], str], list[Trajectory]] | None = None
    matches_file: Callable[[bytes, str], bool] | None = None
    parse_file: Callable[[bytes, str, int], list[Trajectory]] | None = None
    file_fallback: bool = False  # Recognizes a container only. Prefer a specific signature when available.
    expanded_bytes: Callable[[list[Trajectory]], int] | None = None
    validate_import: Callable[[Trajectory], None] | None = None
    prepare_failure: Callable[[Trajectory], tuple[Trajectory, dict | None]] | None = None
    diagnosis_sources: Callable[[Trajectory], dict[int, DiagnosisSource]] | None = None
    quality: Callable[[Trajectory], AbstractContextManager[QualitySource]] | None = None
    quality_profile: str | None = None
    normalize: Callable[[dict, bool], ExecutionTrace] | None = None
    execution: Callable[[dict], dict] | None = None
    conversation: Callable[[dict, int], dict] | None = None

    def bind(self, traces: list[Trajectory]) -> list[Trajectory]:
        """Attach a stable id and portable source to new formats. Keep legacy storage intact."""
        for trace in traces:
            if trace.legacy_format == "messages":
                if not trace.input_format:
                    trace.input_format = self.id
                if trace.adapter_source is None:
                    trace.adapter_source = AdapterSource()
            if trace.format_id != self.id or trace.legacy_format not in ("messages", self.id):
                raise ValueError(f"{self.label} 适配器返回的轨迹来源不匹配")
            if self.validate_import:
                self.validate_import(trace)
        return traces


@cache
def registered_adapters() -> Mapping[str, TrajectoryAdapter]:
    found = {}
    for module in iter_modules(adapters.__path__):
        if module.ispkg or module.name.startswith("_") or not module.name.endswith("_adapter"):
            continue
        entry = getattr(import_module(f"{adapters.__name__}.{module.name}"), "ADAPTER", None)
        if not isinstance(entry, TrajectoryAdapter):
            raise ValueError(f"{module.name} 缺少有效的 ADAPTER")
        if not re.fullmatch(FORMAT_ID, entry.id) or entry.id in {"messages", "all"} or entry.id in found:
            raise ValueError(f"{module.name} 的格式 ID 无效、保留或重复：{entry.id}")
        if not entry.label.strip() or not entry.extensions or any(
                not re.fullmatch(r"\.[a-z0-9]+", ext) for ext in entry.extensions):
            raise ValueError(f"{entry.id} 缺少格式名称或合法的文件扩展名")
        if (bool(entry.matches) != bool(entry.convert or entry.convert_batch)
                or (entry.convert and entry.convert_batch)
                or bool(entry.matches_file) != bool(entry.parse_file)
                or (entry.file_fallback and not entry.matches_file)
                or not (entry.matches or entry.matches_file)):
            raise ValueError(f"{entry.id} 的格式识别与解析方法不匹配")
        found[entry.id] = entry
    return MappingProxyType(found)


def public_formats() -> list[dict]:
    return [{"id": entry.id, "label": entry.label, "extensions": list(entry.extensions)}
            for entry in registered_adapters().values()]


def workbench_format_error() -> str:
    supported = [f"{a.label}（{' / '.join(e[1:].upper() for e in a.extensions)}）"
                 for a in registered_adapters().values()]
    return "工作台仅支持 " + "、".join(supported) + " 轨迹"


def adapter_for(trace: Trajectory) -> TrajectoryAdapter | None:
    if trace.format_id == "messages":
        return None
    adapter = registered_adapters().get(trace.format_id)
    if adapter is None:
        raise ValueError(f"未安装轨迹适配器：{trace.format_id}")
    return adapter


def prepare_failure_trace(trace: Trajectory) -> tuple[Trajectory, dict | None]:
    """Run a source-specific projection once, before fan-out. References must remain stable."""
    if trace.linear_error:
        raise ValueError(trace.linear_error)
    adapter = adapter_for(trace)
    if not adapter or not adapter.prepare_failure:
        return trace, None
    # Keep the addresses independently of the callback, even if it mutates the list in place.
    original = [(m.step, m.source_step, m.content) for m in trace.messages]
    projected, snapshot = adapter.prepare_failure(trace)
    if (projected.format_id != adapter.id or len(projected.messages) != len(original)
            or any((step, source) != (m.step, m.source_step)
                   for (step, source, _), m in zip(original, projected.messages))):
        raise ValueError("诊断投影不能改变轨迹来源、步骤顺序或引用")
    if projected is trace and snapshot is None and all(
            text == m.content for (_, _, text), m in zip(original, projected.messages)):
        return trace, None
    rows = (snapshot or {}).get("messages")
    if (not isinstance(rows, list) or len(rows) != len(original)
            or any(not isinstance(row, dict) or row.get("step") != m.step
                   or row.get("source_step") != m.source_step or row.get("content") != m.content
                   for row, m in zip(rows, projected.messages))):
        raise ValueError("诊断投影缺少与正文和步骤一致的消息快照")
    return projected, snapshot


def diagnosis_sources(trace: Trajectory) -> dict[int, DiagnosisSource]:
    adapter = adapter_for(trace)
    if adapter and adapter.diagnosis_sources:
        sources = adapter.diagnosis_sources(trace)
        for step, source in sources.items():
            parent = source.parent_step
            if (type(step) is not int or not 0 <= step < len(trace.messages)
                    or (parent is not None and (type(parent) is not int or not 0 <= parent < len(trace.messages)))):
                raise ValueError("诊断来源引用的步骤或父步骤越界")
        return sources
    if not trace.adapter_source:
        return {}
    from .execution_model import execution_trace
    facts = execution_trace(trace)
    spans = {span.span_id: span for span in facts.spans}
    steps = {}
    for edge in facts.step_sources:
        steps[edge.span_id] = min(edge.step, steps.get(edge.span_id, edge.step))
    sources = {}
    for edge in facts.step_sources:
        if edge.primary and (span := spans.get(edge.span_id)):
            parent = steps.get(span.parent_span_id)
            sources[edge.step] = DiagnosisSource(span_id=span.span_id, span_kind=span.as_call()["kind"],
                                                  parent_step=parent if parent != edge.step else None)
    return sources
