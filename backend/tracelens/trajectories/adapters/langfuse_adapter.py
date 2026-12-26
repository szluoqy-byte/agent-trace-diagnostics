"""Langfuse trace, session, and observation exports. One capture per trace ID."""

import csv
import io
import json
from collections import defaultdict
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from threading import Lock

from ..conversation_view import excerpt, output_excerpt, turn, turn_page
from ..diagnosis_sources import DiagnosisSource
from ..diagnostic_content import chat_body, model_choice, text
from ..execution_model import portable_view
from ..models import (
    AdapterSource,
    AgentIdentity,
    CapturedCall,
    Message,
    OriginalFile,
    Trajectory,
)
from ..originals import json_file
from ..protocols.otlp import otel_chat_message
from ..quality_delivery import Delivery
from ..quality_evidence import QualitySource
from ..registry import TrajectoryAdapter, UploadTemplate
from ..replay import ReplaySource
from ..span_layout import span_timeline

FORMAT = "langfuse"
TYPES = {"AGENT", "GENERATION", "TOOL", "SPAN", "EVENT", "CHAIN", "RETRIEVER",
         "EMBEDDING", "GUARDRAIL", "EVALUATOR"}
# Only read export columns. Arbitrary metadata, comments, scores and user identifiers
# belong in the original attachment, never in a request or a diagnosis.
COLUMNS = {
    key.lower(): key for key in (
        "id", "traceId", "projectId", "name", "traceName", "type", "parentObservationId",
        "startTime", "endTime", "timestamp", "level", "model", "providedModelName",
        "modelParameters", "toolDefinitions", "toolCalls", "toolCallId", "usage", "usageDetails", "input", "output",
    )
}
CSV_LOCK = Lock()


def _string(value):
    return value.strip() if isinstance(value, str) else ""


def _columns(row):
    # Python SDK dumps use snake_case. Table exports and the UI use camelCase.
    return {field: value for key, value in row.items()
            if (field := COLUMNS.get(key.replace("_", "").replace(" ", "").lower()))}


def _observation(row):
    return "traceId" in row and _string(row.get("type")).upper() in TYPES


def _trace_row(row):
    return ("id" in row and "timestamp" in row and ("input" in row or "output" in row)
            and bool(row.keys() & {"sessionId", "session_id", "userId", "user_id", "projectId", "project_id",
                                   "bookmarked", "public", "scores", "tags", "environment"}))


def _matches_row(row):
    if not isinstance(row, dict):
        return False
    if isinstance(row.get("trace"), dict) and ("observations" in row or "observations" in row["trace"]
                                                or _trace_row(row["trace"])):
        return True
    if "observations" in row:
        items = row["observations"]
        return ("id" in row or "traceId" in _columns(row) or "scores" in row or
                isinstance(items, list) and any(isinstance(item, dict) and _observation(_columns(item))
                                                for item in items))
    return _observation(_columns(row)) or _trace_row(row)


def matches(row):
    if _matches_row(row):
        return True
    for key in ("data", "traces"):
        rows = row.get(key)
        if isinstance(rows, list) and any(_matches_row(item) for item in rows):
            return True
    return (isinstance(row.get("traces"), list) and "id" in row
            and bool(row.keys() & {"comments", "projectId", "sessionId", "createdAt"}))


def _id(value, field):
    result = _string(value)
    if not result or len(result) > 500:
        raise ValueError(f"Langfuse 缺少有效的 {field}")
    return result


def _fragments(row):
    """Split only at trace boundaries. Do not copy session-wide comments or paging data."""
    if not isinstance(row, dict):
        raise ValueError("Langfuse 导出记录必须是对象")
    if _observation(fields := _columns(row)):
        yield _id(fields["traceId"], "traceId"), row
        return
    header = row.get("trace", row)
    if not isinstance(header, dict):
        raise ValueError("Langfuse trace 必须是对象")
    if header is not row or "id" in header or "traceId" in fields:
        key = _columns(header)
        yield _id(key.get("id") or key.get("traceId"), "trace.id"), row
        return
    # Current downloads can consist solely of observations and scores.
    groups = defaultdict(list)
    items = row.get("observations")
    if not isinstance(items, list) or not items:
        raise ValueError("Langfuse 缺少 trace 或可归组的 observations")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Langfuse observation 必须是对象")
        groups[_id(_columns(item).get("traceId"), "observation.traceId")].append(item)
    scores = defaultdict(list)
    if isinstance(row.get("scores"), list):
        for score in row["scores"]:
            if isinstance(score, dict):
                scores[_string(_columns(score).get("traceId"))].append(score)
    for key, items in groups.items():
        yield key, {"observations": items, "scores": scores[key]} if len(groups) > 1 else row


def _groups(rows):
    groups = defaultdict(list)
    for row in rows:
        if isinstance(row.get("traces"), list):
            # Session exports can contain just the trace-level I/O and comments.
            entries = [{"trace": item, "observations": []} if isinstance(item, dict) and not _matches_row(item)
                       else item for item in row["traces"]]
            if row.get("observations"):
                entries.append({"observations": row["observations"], "scores": row.get("scores", [])})
        elif isinstance(row.get("data"), list) and not _matches_row(row):
            entries = row["data"]
        else:
            entries = [row]
        if not entries:
            raise ValueError("Langfuse 导出中没有轨迹")
        for entry in entries:
            if not _matches_row(entry):
                raise ValueError("Langfuse 批次含无法识别的轨迹或观测记录")
            for trace_id, part in _fragments(entry):
                groups[trace_id].append(part)
    return groups


def partition_records(rows):
    groups = _groups(rows)
    if len(groups) == 1:
        return {next(iter(groups)): rows}
    return groups


def _decoded(value):
    # ClickHouse and the legacy UI may serialize the I/O column itself as JSON.
    for _ in range(2):
        if value == "null":
            return None
        if not isinstance(value, str) or not value.lstrip().startswith(("{", "[", '"')):
            break
        try:
            value = json.loads(value)
        except ValueError:
            break
    return value


def _read(trace_id, rows):
    header, observations, projects = {}, {}, set()

    def merge(target, row):
        if project := _string(row.get("projectId")):
            projects.add(project)
        for key, value in row.items():
            if value is None or value == "":
                continue
            if key in {"input", "output", "modelParameters", "toolDefinitions", "toolCalls", "usage", "usageDetails"}:
                value = _decoded(value)
                if value is None:
                    continue
            if key in target and value != target[key] and key in {
                    "traceId", "parentObservationId", "type", "startTime", "endTime", "input", "output"}:
                raise ValueError(f"Langfuse 同一 ID 的 {key} 记录冲突")
            target[key] = value

    for row in rows:
        if _observation(_columns(row)):
            items = [row]
        else:
            trace = row.get("trace", row)
            merge(header, _columns(trace))
            if header.get("traceId") and header["traceId"] != trace_id:
                raise ValueError("Langfuse traceId 与 trace.id 不一致")
            items = []
            # Older UI downloads include both lists, sometimes with IDs only in the trace.
            for source in ([trace, row] if trace is not row else [trace]):
                values = source.get("observations")
                if values is None:
                    continue
                if not isinstance(values, list):
                    raise ValueError("Langfuse observations 必须是数组")
                items.extend(values)
        for item in items:
            if isinstance(item, str):  # The traces API can return observation references.
                continue
            if not isinstance(item, dict):
                raise ValueError("Langfuse observation 必须是对象")
            fields = _columns(item)
            if fields.get("traceId") and _string(fields["traceId"]) != trace_id:
                raise ValueError("Langfuse observation.traceId 与所属轨迹不一致")
            key = _id(fields.get("id"), "observation.id")
            if fields.get("parentObservationId") not in (None, ""):
                fields["parentObservationId"] = _id(fields["parentObservationId"], "parentObservationId")
            fields["type"] = _string(fields.get("type")).upper()
            if fields["type"] not in TYPES:
                raise ValueError("Langfuse observation.type 缺失或不支持")
            merge(observations.setdefault(key, {}), fields)
    if len(projects) > 1:
        raise ValueError("Langfuse 同一 traceId 来自不同项目，请分开导入")
    return header, observations, next(iter(projects), "")


def _csv_header(header):
    columns = _columns(dict.fromkeys(header))
    # Recognize the exported schema, not a .csv filename or arbitrary task data.
    return ({"id", "traceId", "type"} <= columns.keys() or _trace_row(dict.fromkeys(header)))


def matches_csv(content, filename):
    first = content[:8192].split(b"\n", 1)[0].strip()
    if not first or first.startswith((b"[", b"{", b"PK")) or b"," not in first:
        return False
    try:
        return _csv_header(next(csv.reader([first.decode("utf-8-sig")])))
    except (UnicodeError, csv.Error, StopIteration):
        return False


def parse_csv(content, filename, limit):
    # Keep original quoting, embedded newlines and line endings when partitioning.
    source = content.decode("utf-8-sig")
    stream = io.StringIO(source, newline="")
    rows, pieces = defaultdict(list), defaultdict(list)
    with CSV_LOCK:
        previous = csv.field_size_limit()
        try:
            csv.field_size_limit(max(previous, len(content)))
            reader = csv.reader(stream, strict=True)
            header = next(reader)
            end = stream.tell()
            prefix = source[:end]
            if len(set(header)) != len(header) or not _csv_header(header):
                raise ValueError("Langfuse CSV 表头存在重复列或缺少必要字段")
            for values in reader:
                start, end = end, stream.tell()
                if not values:
                    continue
                if len(values) != len(header):
                    raise ValueError(f"Langfuse CSV 第 {reader.line_num} 行列数与表头不符")
                row = {key: None if value in ("", r"\N", "null") else value for key, value in zip(header, values)}
                if not _matches_row(row):
                    raise ValueError(f"Langfuse CSV 第 {reader.line_num} 行无法识别")
                key, _ = next(_fragments(row))
                rows[key].append(row)
                pieces[key].append(source[start:end])
        except (csv.Error, StopIteration) as exc:
            raise ValueError("Langfuse CSV 格式无效，请检查字段引号和换行") from exc
        finally:
            csv.field_size_limit(previous)
    if not rows:
        raise ValueError("Langfuse CSV 缺少数据行")
    traces = []
    for key, records in rows.items():
        trace = _convert(key, records, filename)
        raw = content
        if len(rows) > 1:
            encoding = "utf-8-sig" if content.startswith(b"\xef\xbb\xbf") else "utf-8"
            raw = (prefix + "".join(pieces[key])).encode(encoding)
        trace.original_file = OriginalFile(extension="csv", content=raw)
        traces.append(trace)
    return traces


def _time(value):
    if value is None:
        return None
    try:
        if type(value) in (int, float) or _string(value).isdecimal():
            # SDK Unix timestamps may be in seconds, milliseconds, microseconds or nanoseconds.
            number = float(value)
            factor = 1e6 if number < 1e11 else 1e3 if number < 1e14 else 1 if number < 1e17 else 1e-3
            return round(number * factor)
        instant = datetime.fromisoformat(_string(value))
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)  # ClickHouse UTC exports.
        return round(instant.timestamp() * 1_000_000)
    except (ValueError, OSError, OverflowError) as exc:
        raise ValueError("Langfuse 调用时间无效，请检查 startTime 和 endTime") from exc


def _layout(observations):
    if len(observations) > 20000:
        raise ValueError("Langfuse 单条轨迹最多包含 20000 条观测记录")
    times = {}
    for key, row in observations.items():
        start, end = _time(row.get("startTime")), _time(row.get("endTime"))
        if start is not None and end is not None and start > end:
            raise ValueError("Langfuse 调用结束时间早于开始时间")
        times[key] = start, end
    origin = min((t for pair in times.values() for t in pair if t is not None), default=None)
    clock, hidden = {}, set()
    for index, (key, row) in enumerate(observations.items()):
        start, end = times[key]
        # A missing clock only gets a sorting key, never a fabricated capture time.
        if start is None:
            start = end if end is not None else (origin or 0) + index
        clock[key] = {"start_time": start, "end_time": end if end is not None else start,
                      "parent_id": _string(row.get("parentObservationId"))}
    timeline = span_timeline(clock)
    ordered = {}
    for key, phase in timeline:
        if phase == "start":
            row = observations[key]
            # Evaluator subtrees may contain a grader's LLM call and reference answers.
            if row["type"] == "EVALUATOR" or clock[key]["parent_id"] in hidden:
                hidden.add(key)
            else:
                ordered[key] = row
    # A grader's clock is not part of the run, including when it starts earlier.
    origin = min((t for key in ordered for t in times[key] if t is not None), default=None)
    return ordered, times, origin, timeline


# Strip annotations and connection/authentication fields before projecting any I/O.
PRIVATE = {"metadata", "meta", "scores", "comments", "expectedoutput", "groundtruth", "annotation",
           "headers", "authorization", "cookie", "apikey", "accesstoken", "password", "secret",
           "secretkey", "publickey", "baseurl", "xapikey"}
ROLES = {"human": "user", "ai": "assistant", "function": "tool"}
MESSAGE_FIELDS = {"content", "name", "tool_calls", "tool_call_id", "function_call", "refusal", "reasoning_content"}
REQUEST_FIELDS = {"tools", "tool_choice", "functions", "function_call", "parallel_tool_calls", "temperature",
                  "top_p", "max_tokens", "max_completion_tokens", "presence_penalty", "frequency_penalty",
                  "seed", "stop", "response_format", "reasoning_effort", "model"}


def _clean(value):
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if key.replace("_", "").replace("-", "").lower() in PRIVATE:
                continue
            if key in {"arguments", "messages"} and isinstance(item, str):
                decoded = _decoded(item)
                if isinstance(decoded, (dict, list)):
                    safe = _clean(decoded)
                    cleaned[key] = safe if key == "messages" else item if safe == decoded else text(safe)
                    continue
            cleaned[key] = _clean(item)
        return cleaned
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def _body(value, keys):
    if isinstance(value, dict):
        for key in keys:
            if value.get(key) is not None:
                return value[key]
    return value


def _message(value, default=""):
    """Read Chat Completions and LangChain messages without copying provider metadata."""
    if value in (None, {}, []):
        return None
    if isinstance(value, dict):
        role = _string(value.get("role") or value.get("type")).lower()
        role = ROLES.get(role, role)
        if role not in {"user", "system", "developer", "assistant", "tool"}:
            role = default
        if not role:
            return None
        if isinstance(value.get("data"), dict) and "content" in value["data"]:
            value = value["data"]
        fields = {k: v for k, v in value.items() if k in MESSAGE_FIELDS}
        if isinstance(extra := value.get("additional_kwargs"), dict) and extra.get("tool_calls"):
            fields["tool_calls"] = extra["tool_calls"]
        if fields.get("tool_calls") is not None:
            requests = _decoded(fields["tool_calls"])
            if not isinstance(requests, list) or not all(isinstance(item, dict) for item in requests):
                raise ValueError("Langfuse 消息中的 tool_calls 必须是对象数组")
            fields["tool_calls"] = _clean(requests)
        if not fields.keys() & {"content", "tool_calls", "function_call", "refusal"}:
            fields["content"] = _body(value, ("text", "answer", "reply", "response", "output", "result",
                                               "question", "query", "prompt", "input", "message"))
    elif value is not None and default:
        role, fields = default, {"content": value}
    else:
        return None
    body = fields.get("content")
    if body is not None and not (isinstance(body, str) or
                                 isinstance(body, list) and all(isinstance(item, dict) for item in body)):
        fields["content"] = text(body)
    return {"role": role, **fields}


def _content_blocks(item):
    """Translate AI SDK and Anthropic tool blocks; preserve their recorded IDs."""
    content, requests, results = [], [], []
    for block in item["content"]:
        kind = block.get("type")
        if kind in ("tool-call", "tool_use"):
            function = {"name": block.get("toolName") or block.get("name"),
                        "arguments": text(block.get("input", block.get("args", {})))}
            requests.append({"id": block.get("toolCallId") or block.get("id"),
                             "type": "function", "function": function})
        elif kind in ("tool-result", "tool_result"):
            output = _body(block, ("output", "result", "content"))
            if isinstance(output, dict) and output.get("type") in ("json", "text", "content") and "value" in output:
                output = output["value"]
            results.append({"role": "tool", "tool_call_id": block.get("toolCallId") or block.get("tool_use_id"),
                            "content": text(output)})
        elif kind not in ("reasoning", "thinking", "redacted_thinking"):
            content.append(block)
    yield from results
    if requests or content:
        yield {**item, "content": content or None, **({"tool_calls": requests} if requests else {})}


def _expand(items):
    """An OpenAI Responses item or an OTel parts array may encode tools without a role."""
    for item in items:
        if not isinstance(item, dict):
            yield item
            continue
        kind = item.get("type")
        if kind == "reasoning":
            continue
        if kind == "function_call":
            function = {"name": item.get("name"), "arguments": text(item.get("arguments", {}))}
            yield {"role": "assistant", "tool_calls": [
                {"type": "function", "id": item.get("call_id") or item.get("id"), "function": function}]}
        elif kind == "function_call_output":
            yield {"role": "tool", "tool_call_id": item.get("call_id"), "content": item.get("output")}
        elif isinstance(item.get("parts"), list) and item.get("role"):
            try:
                yield from otel_chat_message(item)
            except (KeyError, ValueError, TypeError, AttributeError) as exc:
                raise ValueError("Langfuse 消息的 parts 缺少可用的文本或工具调用信息") from exc
        elif (item.get("role") and isinstance(item.get("content"), list) and item["content"]
              and all(isinstance(block, dict) for block in item["content"])):
            yield from _content_blocks(item)
        else:
            yield item


def _messages(value):
    if isinstance(value, dict) and "messages" in value:
        value = _decoded(value["messages"])
    elif isinstance(value, dict) and isinstance(value.get("input"), list):
        value = value["input"]
    if isinstance(value, list):
        messages = [_message(item) for item in _expand(value)]
        if all(messages):
            return messages
        if any(messages):
            raise ValueError("Langfuse 请求的 messages 包含无法识别的角色")
    item = _message(value, "user")
    return [item] if item else []


def _reply(value):
    if isinstance(value, dict):
        if "choices" in value:
            choices = value["choices"]
            if not isinstance(choices, list) or len(choices) != 1:
                return None
            value = model_choice(value)
        value = _body(value, ("message", "messages", "output"))
    if isinstance(value, dict) and ("role" in value or value.get("type") == "function_call"):
        value = [value]
    if isinstance(value, list):
        items = list(_expand(value))
        if not items:
            return None
        if items and all(isinstance(item, dict) and item.get("role") for item in items):
            value = items[-1]
            if len(items) > 1 and all(isinstance(item.get("tool_calls"), list) for item in items):
                value = {**value, "tool_calls": [call for item in items for call in item["tool_calls"]]}
    reply = _message(value, "assistant")
    return reply if reply and reply["role"] == "assistant" else None


def _request(record):
    value = record.get("input")
    messages = _messages(value)
    if not messages:
        return value
    params = {}
    for source in (record.get("modelParameters"), value):
        if isinstance(source, dict):
            params.update({key: item for key, item in source.items() if key in REQUEST_FIELDS})
    if model := record.get("model") or record.get("providedModelName"):
        params["model"] = model
    if tools := record.get("toolDefinitions"):
        if isinstance(tools, dict):
            tools = list(tools.values())
        if isinstance(tools, list):
            params.setdefault("tools", tools)
    if isinstance(params.get("tools"), list):
        params["tools"] = [_function_tool(tool) for tool in params["tools"]]
    return {"messages": messages, **params}


def _function_tool(tool):
    if not isinstance(tool, dict) or "function" in tool or not tool.get("name"):
        return tool
    function = {key: tool[key] for key in ("name", "description", "strict") if key in tool}
    schema = _body(tool, ("parameters", "inputSchema", "input_schema"))
    if schema is not tool:
        function["parameters"] = schema
    return {"type": "function", "function": function}


def _call(key, row, observations, times, origin):
    raw = _clean(row)
    kind = "LLM" if raw["type"] == "GENERATION" else raw["type"]
    value, output = raw.get("input"), raw.get("output")
    finish = None
    if kind == "LLM":
        value = _request(raw)
        if isinstance(output, dict):
            finish = _string(model_choice(output).get("finish_reason") or output.get("finish_reason"))
            if output.get("error") or output.get("success") is False:
                finish = "error"
        reply = _reply(output) or {}
        if isinstance(raw.get("toolCalls"), list) and raw["toolCalls"] and not reply.get("tool_calls"):
            reply["tool_calls"] = raw["toolCalls"]
        if reply.get("tool_calls") and not finish:
            finish = "tool_calls"
        if reply:
            output = reply
    start, end = times[key]
    parent = _string(raw.get("parentObservationId"))
    return CapturedCall(
        span_id=key, parent_id=parent if parent in observations else None,
        kind=kind, title=_string(raw.get("name")) or _string(raw.get("model")) or raw["type"], steps=[],
        start_offset_us=start - origin if start is not None else None,
        end_offset_us=end - origin if end is not None else None,
        status_code=_string(raw.get("level")).lower() or None, finish_reason=finish or None,
        input=value, output=output, raw=raw,
    )


def _content(message):
    value = message.get("content")
    if isinstance(value, list) and value and all(isinstance(part, dict) and part.get("type") in
                                                ("text", "input_text", "output_text") for part in value):
        return "\n".join(_string(part.get("text")) for part in value)
    return text(value) if value is not None else ""


def _tool_content(value):
    """MCP and a model's tool_call_response can wrap the same content differently."""
    result = _decoded(value)
    if isinstance(result, dict):
        if result.get("type") == "content" and "value" in result:
            result = result["value"]
        elif not result.get("isError") and "content" in result and result.keys() <= {"content", "isError"}:
            result = result["content"]
    return json.dumps(result, sort_keys=True, ensure_ascii=False)


def _tool_id(call, calls):
    # A tool observation ID is not the model's tool_call_id. Only a unique named
    # request on the actual parent can supply a missing one.
    for data in (call.raw, call.output):
        if isinstance(data, dict) and (key := _string(data.get("toolCallId") or data.get("tool_call_id"))):
            return key
    parent = calls.get(call.parent_id)
    if parent and parent.kind == "LLM" and isinstance(parent.output, dict):
        requests = parent.output.get("tool_calls")
        if isinstance(requests, list):
            matches = [_string(item.get("id")) for item in requests if isinstance(item, dict)
                       and isinstance(item.get("function"), dict) and item["function"].get("name") == call.title]
            if len(matches) == 1:
                return matches[0]
    return ""


class _History:
    """Use request snapshots to fill gaps. Only an actual completion adds a new action."""

    def __init__(self):
        self.messages = []
        self.seen = defaultdict(int)
        self.tool_ids = set()
        self.unmatched_results = defaultdict(int)
        self.previous_input = []

    def add(self, message, call, field, *, snapshot=None):
        role = message["role"]
        role = "system" if role == "developer" else role
        body = chat_body(message, _content(message))
        if not body.strip():
            return
        # Requests can repeat all previous responses, including a serialized tool result.
        # Count occurrences within each snapshot so a genuinely repeated turn survives.
        signature = (role, _tool_content(message.get("content")) if role == "tool" else body)
        if snapshot is not None:
            snapshot[signature] += 1
        if role == "tool" and (key := _string(message.get("tool_call_id"))):
            # Equal return values need not come from the same invocation. A result
            # captured without its call ID can explain only one later named result.
            if snapshot is not None and key in self.tool_ids:
                return
            self.tool_ids.add(key)
            if snapshot is not None and self.unmatched_results[signature]:
                self.unmatched_results[signature] -= 1
                return
        elif snapshot is not None and snapshot[signature] <= self.seen[signature]:
            return
        elif role == "tool":
            self.unmatched_results[signature] += 1
        self.seen[signature] += 1
        step = len(self.messages)
        source = f"{call.span_id}:{field}" if call else "trace"
        if call:
            call.steps.append(step)
        name = call.title if call and call.kind == "TOOL" else _string(message.get("name"))
        context = role in {"user", "system"} or snapshot is not None
        self.messages.append(Message(step=step, source_step=source, role=role, name=name,
                                     content=body, judgable=False if context else None))

    def inputs(self, rows, call):
        # Sliding windows can replace old images with placeholders. Match only the
        # unchanged prefix, and leave the actual request untouched for replay.
        rows = list(rows)
        for index, (previous, current) in enumerate(zip(self.previous_input, rows)):
            if current == previous:
                continue
            blocks = previous.get("content")
            if (current["role"] == previous["role"] == "user" and current.get("content") == "<image>"
                    and isinstance(blocks, list) and blocks
                    and all(part.get("type") in ("image", "image_url", "input_image") for part in blocks)):
                rows[index] = previous
            else:
                break
        self.previous_input = rows
        snapshot = defaultdict(int)
        for index, message in enumerate(rows):
            self.add(message, call, f"input/{index}", snapshot=snapshot)

    def finish(self, reply, call):
        if not reply:
            return
        # The trace, root span and final model often all record the same answer.
        previous = self.messages[-1] if self.messages else None
        if (previous and previous.role == "assistant" and previous.judgable is not False
                and previous.content == chat_body(reply, _content(reply))):
            if call and previous.step not in call.steps:
                call.steps.append(previous.step)
            return
        self.add(reply, call, "output")


def _last_user(rows):
    return next((_content(item) for item in reversed(rows) if item["role"] == "user"), "")


def _project(header, calls, timeline):
    roots = [call for call in calls.values() if call.parent_id is None and call.kind in {"AGENT", "SPAN", "CHAIN"}]
    root = roots[0] if len(roots) == 1 else None
    root_input = _messages(root.input) if root else []
    initial = _messages(header.get("input")) or root_input
    goal = _last_user(initial)
    first = next((call for call in calls.values() if call.kind == "LLM" and isinstance(call.input, dict)
                  and call.input.get("messages")), None)
    # Prefer a richer captured first request when it contains the same entry question.
    history = _History()
    if first and (not initial or len(initial) == 1 and goal and _last_user(first.input["messages"]) == goal):
        goal = goal or _last_user(first.input["messages"])
    else:
        history.inputs(initial, root if root_input == initial else None)

    problem, last_end = "", None
    for key, phase in timeline:
        call = calls.get(key)
        if not call:
            continue
        if phase == "start":
            if call.kind == "LLM":
                if call.start_offset_us is not None and last_end is not None and call.start_offset_us < last_end:
                    problem = "Langfuse 轨迹存在并行模型调用，无法可靠还原串行历史。可查看调用记录或单独回放请求。"
                if call.end_offset_us is not None:
                    last_end = max(last_end or 0, call.end_offset_us)
                if isinstance(call.input, dict) and isinstance(call.input.get("messages"), list):
                    history.inputs(call.input["messages"], call)
                    if call is first and root and not root.steps and goal and _last_user(root_input) == goal:
                        question = next((m for m in reversed(history.messages)
                                         if m.role == "user" and m.content == goal), None)
                        if question:
                            root.steps.append(question.step)
            continue
        if call.kind == "LLM":
            if isinstance(call.output, dict) and isinstance(call.output.get("choices"), list) and len(call.output["choices"]) > 1:
                problem = "Langfuse 模型调用包含多个候选回复，无法确定实际采用的回复。"
            if reply := _reply(call.output):
                history.add(reply, call, "output")
        elif call.kind == "TOOL" and call.output is not None:
            result = call.output
            if isinstance(result, dict) and result.get("role") == "tool" and "content" in result:
                result = result["content"]
            history.add({"role": "tool", "content": result, "tool_call_id": _tool_id(call, calls)}, call, "output")

    if root:
        history.finish(_reply(root.output), root)
    history.finish(_reply(header.get("output")), None)
    if not history.messages:
        if not calls:
            raise ValueError("Langfuse 轨迹缺少可用的输入、输出或观测记录")
        problem = "Langfuse 导出未包含可用的输入输出，请导出含 input 和 output 的调用明细。"
        history.messages.append(Message(step=0, role="system", content=problem, source_step="trace", judgable=False))
    elif not any(m.role in {"assistant", "tool"} and m.judgable is not False for m in history.messages):
        problem = problem or "Langfuse 轨迹缺少模型回复或工具返回，无法进行失败归因。"
    return history.messages, goal, problem


def _agent(calls, project):
    # Langfuse can wrap the entry agent in a trace-level SPAN or one or more chains.
    nested, entries = set(), []
    for call in calls.values():
        if call.parent_id in nested:
            nested.add(call.span_id)
        elif call.kind == "AGENT":
            nested.add(call.span_id)
            entries.append(call)
    if len(entries) == 1 and _string(entries[0].raw.get("name")):
        agent = entries[0]
        return AgentIdentity(name=agent.title, key=text([FORMAT, project, agent.title]),
                             span_id=agent.span_id, field="name")


def _convert(trace_id, rows, filename):
    header, observations, project = _read(trace_id, rows)
    ordered, times, origin, timeline = _layout(observations)
    calls = {key: _call(key, row, ordered, times, origin) for key, row in ordered.items()}
    header = _clean({**header, "id": trace_id})
    messages, goal, problem = _project(header, calls, timeline)
    identity = _agent(calls, project)
    name = _string(header.get("name")) or next((_string(row["traceName"]) for row in ordered.values()
                                                if _string(row.get("traceName"))), "")
    source = AdapterSource(version="langfuse-v1", calls=list(calls.values()), time_origin_unix_us=origin,
                           payload={"projectId": project, "trace": header})
    return Trajectory(title=name or (identity.name if identity else f"Langfuse · {trace_id}"),
                      task_id=trace_id, dataset=FORMAT, source=filename, task_description=goal,
                      messages=messages, linear_error=problem, adapter_source=source, agent_identity=identity)


def convert_batch(rows, filename):
    return [_convert(key, group, filename) for key, group in _groups(rows).items()]


def restore_original(data, jsonl):
    # Imports made through the workbench already have a byte-preserving attachment.
    source = data["adapter_source"]
    return json_file([{"trace": source["payload"]["trace"],
                       "observations": [call["raw"] for call in source["calls"]]}], jsonl)


def execution(data):
    view = portable_view(data)
    for edge in view["message_sources"]:
        # When the root records the same question or answer, link both captures
        # but keep the originating model observation as the default target.
        source, _, field = data["messages"][edge["step"]]["source_step"].rpartition(":")
        edge["primary"] = source == edge["span_id"]
        edge["field"] = field.partition("/")[0]
    return view


def diagnosis_sources(trace):
    calls, owners, sources = {}, {}, {}
    for call in trace.adapter_source.calls:
        calls[call.span_id] = call
        owners[call.span_id] = (call.title if call.kind == "AGENT" and _string(call.raw.get("name"))
                               else owners.get(call.parent_id))
    for message in trace.messages:
        span_id, _, field = message.source_step.rpartition(":")
        if not (call := calls.get(span_id)):
            continue
        parent = calls.get(call.parent_id)
        # A container with only an output cannot identify an earlier parent step.
        parent_step = parent.steps[0] if parent and parent.steps and parent.steps[0] < message.step else None
        sources[message.step] = DiagnosisSource(
            span_id=span_id, span_kind=call.kind, parent_step=parent_step,
            agent_name=owners[span_id] if message.role == "assistant" and field == "output" else None,
            event_type="agent_step" if call.kind == "AGENT" and field == "output" else None,
        )
    return sources


def conversation(data, offset):
    calls = {call["span_id"]: call for call in data["adapter_source"]["calls"]}
    if data.get("linear_error"):
        # The last finishing branch need not be the one that was delivered.
        reply = _reply(data["adapter_source"]["payload"]["trace"].get("output"))
        roots = [c for c in calls.values() if not c["parent_id"] and c["kind"] == "AGENT"]
        if reply:
            output = output_excerpt(reply, "agent")
        elif len(roots) == 1:
            root = roots[0]
            output = output_excerpt(_reply(root["output"]), "agent", span_id=root["span_id"],
                                    failed=root["status_code"] == "error")
        else:
            output = None
        return turn_page(data, [turn(output=output)], offset)
    turns = []
    for message in data["messages"]:
        source, _, field = message["source_step"].rpartition(":")
        call = calls.get(source)
        location = {"step": message["step"], "span_id": source if call else None}
        if message["role"] == "user":
            turns.append(turn(excerpt(message["content"], **location)))
        elif turns and message["role"] == "assistant":
            if call and call["kind"] == "LLM" and field == "output":
                turns[-1]["output"] = output_excerpt(_reply(call["output"]), "model", **location,
                                                    finish=call["finish_reason"], failed=call["status_code"] == "error")
            else:
                turns[-1]["output"] = output_excerpt(message["content"], "agent", **location)
        elif turns and message["role"] == "tool":
            turns[-1]["output"] = None
    return turn_page(data, turns, offset)


class LangfuseReplay(ReplaySource):
    allow_task_fallback = False

    def select_call(self, facts, span_id):
        choices, selected = super().select_call(facts, span_id)
        if span_id is None and self.data.get("linear_error") and len(choices) > 1:
            return choices, None
        return choices, selected

    def output_message(self, value):
        if isinstance(value, dict) and isinstance(value.get("choices"), list) and len(value["choices"]) > 1:
            return {}  # Preserve all candidates in the packet. No selected answer was recorded.
        return super().output_message(value)

    def capture(self, call, facts):
        capture = super().capture(call, facts)
        # The payload combines the recorded input and separate Langfuse model parameters.
        if model := _string(capture.request.get("model")):
            capture.details["original_model"] = model
        return replace(capture, mode="reconstructed")


class LangfuseQuality(QualitySource):
    def model_delivery(self, owner):
        # A parallel branch's last completion is not evidence of selection by the agent.
        if self.trace.linear_error:
            return Delivery()
        return super().model_delivery(owner)

    def root_output(self, root):
        output = root["output"]
        if isinstance(output, dict) and "reply" in output:
            return _reply(output)
        return super().root_output(root)


def quality(trace):
    view = execution(trace.model_dump())
    source = LangfuseQuality(trace, view)
    for edge in view["message_sources"]:
        if edge["field"] == "output":
            source.locations[edge["span_id"]]["step"] = edge["step"]
    return nullcontext(source)


ADAPTER = TrajectoryAdapter(
    id=FORMAT, label="Langfuse", extensions=(".json", ".jsonl", ".csv"),
    template=UploadTemplate("langfuse-template.json", "Langfuse JSON"),
    matches=matches, convert_batch=convert_batch, partition_records=partition_records,
    restore_original=restore_original, quality=quality, quality_profile="langfuse-tool-evidence-v1",
    matches_file=matches_csv, parse_file=parse_csv,
    execution=execution, diagnosis_sources=diagnosis_sources, conversation=conversation, replay=LangfuseReplay,
)
