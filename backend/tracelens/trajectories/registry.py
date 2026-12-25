"""Discover trusted, installed source adapters. Uploads never supply module names."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, fields
from functools import cache
from importlib import import_module
from pkgutil import iter_modules
from types import MappingProxyType
from typing import TYPE_CHECKING

from . import adapters
from .diagnosis_sources import DiagnosisSource
from .models import FORMAT_ID, LEGACY_SOURCES, AdapterSource, OriginalFile, Trajectory, trajectory_format

if TYPE_CHECKING:
    from .execution_model import ExecutionTrace
    from .quality_evidence import QualitySource
    from .replay import ReplaySource


class ImportExpansionLimit(ValueError):
    """Expanded data exceeds the shared import budget."""

    label = "轨迹"

    def __init__(self, limit):
        mib = limit / (1024 * 1024)
        super().__init__(f"{self.label} 导入数据超过容量上限（{mib:g} MiB），可减少同批文件或调整服务端导入上限。")


@dataclass(frozen=True, slots=True)
class UploadTemplate:
    file: str
    label: str


def _hook(arguments: int):
    """Keep startup signature validation next to the callback it protects."""
    return field(default=None, metadata={"arguments": arguments})


@dataclass(frozen=True, slots=True, kw_only=True)
class TrajectoryAdapter:
    """One installed module owns the import and optional reading policies of a format."""
    id: str
    label: str
    extensions: tuple[str, ...] = (".json", ".jsonl")
    template: UploadTemplate | None = None

    matches: Callable[[dict], bool] | None = _hook(1)
    convert: Callable[[dict, str], list[Trajectory]] | None = _hook(2)
    convert_batch: Callable[[list[dict], str], list[Trajectory]] | None = _hook(2)
    matches_file: Callable[[bytes, str], bool] | None = _hook(2)
    parse_file: Callable[[bytes, str, int], list[Trajectory]] | None = _hook(3)
    file_fallback: bool = False  # Prefer a specific signature over a container signature.
    expanded_bytes: Callable[[list[Trajectory]], int] | None = _hook(1)
    validate_import: Callable[[Trajectory], None] | None = _hook(1)

    # A shared archive already retained by the source must not be stored again per trace.
    stores_file: bool = False
    partition_records: Callable[[list[dict]], dict[str, list[dict]]] | None = _hook(1)
    restore_original: Callable[[dict, bool], OriginalFile | None] | None = _hook(2)

    prepare_failure: Callable[[Trajectory], tuple[Trajectory, dict | None]] | None = _hook(1)
    diagnosis_sources: Callable[[Trajectory], dict[int, DiagnosisSource]] | None = _hook(1)
    quality: Callable[[Trajectory], AbstractContextManager[QualitySource]] | None = _hook(1)
    quality_profile: str | None = None
    normalize: Callable[[dict, bool], ExecutionTrace] | None = _hook(2)
    execution: Callable[[dict], dict] | None = _hook(1)
    present: Callable[[dict, ExecutionTrace, bool], dict] | None = _hook(3)
    conversation: Callable[[dict, int], dict] | None = _hook(2)
    replay: type[ReplaySource] | None = _hook(1)

    def bind(self, traces: list[Trajectory]) -> list[Trajectory]:
        """Attach a stable id and portable source to new formats. Keep legacy storage intact."""
        if not isinstance(traces, list) or not all(isinstance(trace, Trajectory) for trace in traces):
            raise ValueError(f"{self.label} 适配器必须返回 Trajectory 列表")
        for trace in traces:
            if trace.input_format not in (None, self.id) or trace.legacy_format not in ("messages", self.id):
                raise ValueError(f"{self.label} 适配器返回的轨迹来源不匹配")
            if trace.legacy_format == "messages":
                trace.input_format = self.id
                if trace.adapter_source is None:
                    trace.adapter_source = AdapterSource()
            if self.validate_import:
                self.validate_import(trace)
        return traces


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _validate(entry: TrajectoryAdapter, module: str):
    if not isinstance(entry.id, str) or not re.fullmatch(FORMAT_ID, entry.id) or entry.id in {"messages", "all"}:
        raise ValueError(f"{module} 的格式 ID 无效或保留：{entry.id}")
    extensions = entry.extensions
    if (not _nonempty(entry.label) or not isinstance(extensions, tuple) or not extensions
            or any(not isinstance(ext, str) or not re.fullmatch(r"\.[a-z0-9]+", ext) for ext in extensions)
            or len(set(extensions)) != len(extensions)):
        raise ValueError(f"{module} 缺少格式名称或合法的文件扩展名")
    template = entry.template
    if template is not None and (
        not isinstance(template, UploadTemplate) or not _nonempty(template.label)
        or not isinstance(template.file, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", template.file)
        or not template.file.endswith(extensions)
    ):
        raise ValueError(f"{module} 的上传模板名称或文件扩展名无效")

    _validate_hooks(entry, module)
    json_parsers = [handler for handler in (entry.convert, entry.convert_batch) if handler is not None]
    if len(json_parsers) != (1 if entry.matches is not None else 0) or (entry.partition_records and not entry.matches):
        raise ValueError(f"{module} 的 JSON 格式识别与解析方法不匹配")
    if (entry.matches_file is None) != (entry.parse_file is None) or not (entry.matches or entry.matches_file):
        raise ValueError(f"{module} 的格式识别与解析方法不匹配")
    file_options = entry.file_fallback or entry.stores_file or entry.expanded_bytes is not None
    if (type(entry.file_fallback) is not bool or type(entry.stores_file) is not bool
            or (file_options and entry.parse_file is None)):
        raise ValueError(f"{module} 的文件识别与解析选项不匹配")
    if entry.stores_file and not entry.restore_original:
        raise ValueError(f"{module} 自行保管原件时必须提供 restore_original")
    if entry.normalize and entry.execution:
        raise ValueError(f"{module} 不能同时声明 normalize 和 execution")
    if (entry.quality is None) != (entry.quality_profile is None) or (
            entry.quality is not None and not _nonempty(entry.quality_profile)):
        raise ValueError(f"{module} 的 quality 和 quality_profile 必须同时声明")


def _validate_hooks(entry: TrajectoryAdapter, module: str):
    if entry.replay is not None:
        from .replay import ReplaySource
        if not isinstance(entry.replay, type) or not issubclass(entry.replay, ReplaySource):
            raise ValueError(f"{module}.replay 必须是 ReplaySource 的子类")
    for spec in fields(entry):
        callback = getattr(entry, spec.name)
        if callback is None or "arguments" not in spec.metadata:
            continue
        count = spec.metadata["arguments"]
        error = f"{module}.{spec.name} 必须为接受 {count} 个位置参数的同步函数"
        if (inspect.iscoroutinefunction(callback) or inspect.isasyncgenfunction(callback)
                or inspect.isgeneratorfunction(callback)):
            raise ValueError(error)
        try:
            inspect.signature(callback).bind(*([None] * count))
        except (TypeError, ValueError) as exc:
            raise ValueError(error) from exc


@cache
def registered_adapters() -> Mapping[str, TrajectoryAdapter]:
    found, owners, modules = {}, {}, set()
    # iter_modules silently hides a second module of the same name across search paths.
    for path in adapters.__path__:
        for module in iter_modules([path]):
            name = module.name
            if module.ispkg or name.startswith("_") or not name.endswith("_adapter"):
                continue
            if name in modules:
                raise ValueError(f"轨迹适配器模块重名：{name}")
            modules.add(name)
            plugin = import_module(f"{adapters.__name__}.{name}")
            entry = getattr(plugin, "ADAPTER", None)
            if not isinstance(entry, TrajectoryAdapter):
                raise ValueError(f"{name} 缺少有效的 ADAPTER")
            if any(isinstance(value, TrajectoryAdapter) and value is not entry for value in vars(plugin).values()):
                raise ValueError(f"{name} 每个脚本只能声明一个轨迹适配器")
            _validate(entry, name)
            if entry.id in found:
                raise ValueError(f"{name} 与 {owners[entry.id]} 的格式 ID 重复：{entry.id}")
            owners[entry.id] = name
            found[entry.id] = entry
    return MappingProxyType(found)


def public_formats() -> list[dict]:
    result = []
    for entry in registered_adapters().values():
        item = {"id": entry.id, "label": entry.label, "extensions": list(entry.extensions)}
        if entry.template:
            item["template"] = {"file": entry.template.file, "label": entry.template.label}
        result.append(item)
    return result


def reader_for(data: dict) -> TrajectoryAdapter | None:
    """Historical captures remain readable through portable fallbacks after removal."""
    format_id = trajectory_format(data)
    # Some early imports kept a format id and messages without their native span records.
    if any(format_id == legacy and not data.get(key) for key, legacy in LEGACY_SOURCES):
        return None
    return registered_adapters().get(format_id)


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
    result = adapter.prepare_failure(trace)
    if (not isinstance(result, tuple) or len(result) != 2 or not isinstance(result[0], Trajectory)
            or (result[1] is not None and not isinstance(result[1], dict))):
        raise ValueError(f"{adapter.label} 适配器返回的诊断投影或快照类型无效")
    projected, snapshot = result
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
        if not isinstance(sources, dict) or not all(isinstance(item, DiagnosisSource) for item in sources.values()):
            raise ValueError(f"{adapter.label} 适配器必须按诊断步骤返回 DiagnosisSource")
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
