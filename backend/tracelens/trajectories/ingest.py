import json
from codecs import BOM_UTF16_BE, BOM_UTF16_LE
from collections import defaultdict

from tracelens.config import ARCHIVE_IMPORT_MAX_BYTES

from .agent_identity import reported_version
from .identity import fingerprint as fingerprint
from .models import Message, OriginalFile, Trajectory
from .originals import retain_json
from .registry import ImportExpansionLimit, registered_adapters, workbench_format_error


MAX_IMPORT_FILES = 50
MAX_IMPORT_TRACES = 50
MAX_FILE_BYTES = 10 * 1024**2
MAX_BATCH_BYTES = 20 * 1024**2


class UploadLimit(ValueError):
    """The request exceeds a shared import limit, including archive expansion."""


class UploadBatch:
    """Apply the same format allowlist and cumulative limits to each upload path."""

    def __init__(self, expanded_limit: int, *, max_traces: int = MAX_IMPORT_TRACES):
        self.expanded_limit = expanded_limit
        self.max_traces = max_traces
        self.total = self.expanded = self.count = self.file_count = 0

    def parse(self, content: bytes, filename: str, *, agent_version: str = "",
              outcome: str = "unknown") -> list[Trajectory]:
        self.file_count += 1
        self.total += len(content)
        if len(content) > MAX_FILE_BYTES or self.total > MAX_BATCH_BYTES:
            raise UploadLimit("单个输入最多 10 MiB，每次最多 20 MiB")
        try:
            traces = parse_upload(content, filename, workbench=True,
                                  expanded_archive_limit=self.expanded_limit - self.expanded)
        except ImportExpansionLimit as exc:
            raise UploadLimit(str(type(exc)(self.expanded_limit))) from exc
        self.expanded += expanded_bytes(traces)
        if self.expanded > self.expanded_limit:
            raise UploadLimit(str(ImportExpansionLimit(self.expanded_limit)))
        self.count += len(traces)
        if self.count > self.max_traces:
            raise UploadLimit(f"每次最多导入 {self.max_traces} 条轨迹")
        for trace in traces:
            trace.agent_version = trace.agent_version or agent_version
            if trace.outcome == "unknown" and outcome:
                trace.outcome = outcome
        return traces


def normalize(data: dict, filename: str = "trajectory.json") -> Trajectory:
    if not isinstance(data, dict):
        raise ValueError("每条轨迹必须是 JSON 对象")
    if "messages" in data and "metadata" in data:
        meta = data["metadata"]
        raw = data["messages"]
        if not isinstance(meta, dict):
            raise ValueError("metadata 必须是对象")
        if not isinstance(raw, list) or not raw:
            raise ValueError("messages 必须是非空数组")
        if any(not isinstance(m, dict) or type(m.get("step")) is not int or m["step"] != i for i, m in enumerate(raw)):
            raise ValueError("messages 中的 step 必须从 0 开始，并按消息顺序连续编号")
        dataset = meta.get("dataset", "trajdebug")
        task_id = str(meta.get("task_id", filename))
        task = meta.get("task_description", "")
        annotation = meta.get("annotation") or {}
        reward = meta.get("reward")
    else:
        raw = next((data[k] for k in ["messages", "traj", "events", "trajectory"] if k in data), None)
        meta = data.get("metadata", {})
        dataset = data.get("dataset", "agentrx-tau" if "traj" in data else "custom")
        task_id = str(data.get("task_id", data.get("trajectory_id", filename)))
        # AgentRx info.task.instruction describes hidden user simulation; never use it.
        task = data.get("task_description", data.get("instruction", ""))
        annotation = data.get("annotation", {})
        reward = data.get("reward")
        if reward is None and data.get("outcome") in {"failed", "succeeded"}:
            reward = 0 if data["outcome"] == "failed" else 1
    if not isinstance(raw, list) or not raw:
        raise ValueError("缺少非空 messages / traj / events 消息数组")
    messages = []
    for i, m in enumerate(raw):
        if not isinstance(m, dict):
            raise ValueError(f"消息 #{i} 必须是对象")
        role = m.get("role", m.get("source", ""))
        if role not in {"system", "user", "assistant", "tool"}:
            raise ValueError(f"消息 #{i} 的 role 不合法：{role}")
        content = m.get("content", "")
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        if m.get("tool_calls"):
            content += ("\n" if content else "") + json.dumps(m["tool_calls"], ensure_ascii=False, indent=2)
        messages.append(Message(step=i, role=role, content=content, name=str(m.get("name") or ""), source_step=str(m.get("step", m.get("index", i))),
                                judgable=m.get("judgable"), compress_role=m.get("compress_role", "default")))
    if not task:
        task = next((m.content for m in messages if m.role == "user"), "")
    # Allow only explicit domain context. Never pass arbitrary metadata to the model.
    context = data.get("context", "")
    if not isinstance(context, str):
        context = json.dumps(context, ensure_ascii=False)
    title = data.get("title") or filename.rsplit(".", 1)[0]
    extra = meta.get("extra") if isinstance(meta.get("extra"), dict) else {}
    return Trajectory(title=title, task_id=task_id, dataset=str(dataset), task_description=task,
                      outcome="failed" if reward == 0 else "succeeded" if reward == 1 else "unknown",
                      messages=messages, context=context, annotation=annotation,
                      source=str(data.get("source", filename)), runtime_inputs=data.get("runtime_inputs", []),
                      agent_framework_description=str(extra.get("agent_framework_description", "")))


def unique_adapter(matches):
    if len(matches) > 1:
        raise ValueError("轨迹同时匹配多个格式：" + "、".join(sorted(a.label for a in matches)))
    return matches[0] if matches else None


def parse_upload(content: bytes, filename: str, *, workbench=False,
                 expanded_archive_limit=ARCHIVE_IMPORT_MAX_BYTES) -> list[Trajectory]:
    adapters = registered_adapters().values()
    files = [a for a in adapters if a.matches_file and a.matches_file(content, filename)]
    binary = unique_adapter([a for a in files if not a.file_fallback] or files)
    if binary:
        traces = binary.bind(binary.parse_file(content, filename, expanded_archive_limit))
        if workbench and len(traces) == 1 and not binary.stores_file and traces[0].original_file is None:
            extension = "zip" if ".zip" in binary.extensions and content.startswith(b"PK") else "bin"
            traces[0].original_file = OriginalFile(extension=extension, content=content)
        for trace in traces:
            trace.agent_version = trace.agent_version or reported_version(trace)
        return traces
    encoding = "utf-16" if content.startswith((BOM_UTF16_LE, BOM_UTF16_BE)) else "utf-8-sig"
    try:
        text = content.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ValueError("轨迹文件请保存为 UTF-8 或带 BOM 的 UTF-16 编码") from exc
    try:
        data = json.loads(text)
        jsonl = filename.lower().endswith(".jsonl") and not isinstance(data, list) and "\n" not in text.strip()
    except json.JSONDecodeError:
        jsonl = True
        try:
            data = [json.loads(line) for line in text.split("\n") if line.strip()]
        except json.JSONDecodeError as e:
            raise ValueError(f"无效 JSON / JSONL：第 {e.lineno} 行") from e
    records = data if isinstance(data, list) else [data]
    batches, singles = {}, []
    for record in records:
        adapter = unique_adapter([a for a in adapters if isinstance(record, dict) and a.matches and a.matches(record)])
        if adapter and adapter.convert_batch:
            batches.setdefault(adapter.id, []).append(record)
        else:
            singles.append((adapter, record))
    # A plain message array is accepted only by internal/offline callers. Never hide a matched adapter.
    if singles and not batches and all(not a and isinstance(row, dict) and "role" in row for a, row in singles):
        singles = [(None, {"messages": records})]
    traces = []
    for format_id, batch in batches.items():
        adapter = registered_adapters()[format_id]
        converted = adapter.bind(adapter.convert_batch(batch, filename))
        if workbench:
            retain_json(adapter, converted, batch, content if len(batch) == len(records) else None, jsonl)
        for trace in converted:
            trace.agent_version = trace.agent_version or reported_version(trace, batch[0] if len(batch) == 1 else None)
        traces.extend(converted)
    for index, (adapter, record) in enumerate(singles, 1):
        name = filename if len(records) == 1 else f"{filename}:{index}"
        if adapter:
            converted = adapter.bind(adapter.convert(record, name))
            if workbench:
                retain_json(adapter, converted, [record], content if len(records) == 1 else None, jsonl)
            for trace in converted:
                trace.agent_version = trace.agent_version or reported_version(trace, record)
            traces.extend(converted)
        elif workbench:
            raise ValueError(workbench_format_error())
        else:
            traces.append(normalize(record, name))
    return traces


def expanded_bytes(traces: list[Trajectory]) -> int:
    groups = defaultdict(list)
    for trace in traces:
        groups[trace.format_id].append(trace)
    total = 0
    adapters = registered_adapters()
    for format_id, group in groups.items():
        adapter = adapters.get(format_id)
        if adapter and adapter.expanded_bytes:
            size = adapter.expanded_bytes(group)
            if type(size) is not int or size < 0:
                raise ValueError(f"{adapter.label} 适配器返回的展开大小无效")
            total += size
    return total
