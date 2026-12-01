"""Import GDEClaw session events without interpreting external references."""

import json
from pathlib import Path

from tracelens.trajectories.adapters.deepagent import payload
from tracelens.trajectories.models import AgentIdentity, GDEClawProvenance, Message, Trajectory


HEADER = "session.header"
FRAMEWORK = (
    "This GDEClaw export records one diagnostic step per captured event, ordered by session sequence. "
    "A tool or model invocation can have multiple lifecycle events. The same id may appear on many events. "
    "Sequence gaps only describe which events were exported. Blob references mark content unavailable here. "
    "Do not treat missing data as proof that an action did not occur. A trace lifecycle status is not a business outcome."
)


def object_value(value):
    return value if isinstance(value, dict) else {}


def is_gdeclaw(value):
    return isinstance(value, list) and any(
        isinstance(row, dict) and row.get("type") == HEADER and
        (row.get("sequence_scope") == "session" or "root_session_id" in row)
        for row in value
    )


def ordered_records(records):
    return sorted(enumerate(records, 1), key=lambda item: (item[1]["seq"], item[0]))


def event_failed(record):
    data = object_value(record.get("data"))
    execution = object_value(data.get("execution"))
    return (
        record["type"].endswith((".error", ".failed", ".timeout"))
        or any(str(status).lower() in {"error", "failed", "timeout", "timed_out"}
               for status in (data.get("status"), data.get("state"), execution.get("status")))
        or execution.get("timed_out") is True
        or (type(execution.get("exit_code")) is int and execution["exit_code"] != 0)
        or bool(data.get("error"))
    )


def message_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(block["text"] for block in content
                         if isinstance(block, dict) and isinstance(block.get("text"), str))
    return ""


def blob_count(value):
    if isinstance(value, dict):
        return ("_trajectory_blob_ref" in value) + sum(blob_count(item) for item in value.values())
    if isinstance(value, list):
        return sum(blob_count(item) for item in value)
    return 0


def event_message(record, record_number, step):
    kind = record["type"]
    data = object_value(record.get("data"))
    observed = object_value(data.get("message")) if kind == "message.observed" else {}
    role = observed.get("role")
    if role == "developer":
        role = "system"
    if role not in ("system", "user", "assistant", "tool"):
        role = "assistant" if kind in {"tool.queued", "model.call.completed"} else "tool"
    # Chat/user identifiers are retained in the source export.
    data_for_diagnosis = {key: value for key, value in record.items() if key not in {"chat_id", "user_id"}}
    content = json.dumps(payload(data_for_diagnosis), ensure_ascii=False, indent=2)
    operation = data.get("tool_name") or data.get("model") or kind
    return Message(step=step, role=role, content=content, name=str(operation),
                   source_step=f"gdeclaw:{record_number}",
                   judgable=role not in {"user", "system"} and (
                       role == "assistant" or event_failed(record) or kind.startswith(("approval.", "context.input_changed"))
                   ))


def task_goal(records):
    for _, record in ordered_records(records):
        data = object_value(record.get("data"))
        if record["type"] == "message.observed":
            candidates = [data.get("message")]
        elif record["type"] == "trace.started":
            candidates = data.get("input", [])
        else:
            continue
        if not isinstance(candidates, list):
            continue
        for message in candidates:
            if isinstance(message, dict) and message.get("role") == "user":
                if text := message_text(message.get("content")).strip():
                    return text
    return ""


def convert_session(records, filename, *, multiple):
    header = records[0]
    session = header.get("root_session_id")
    if not isinstance(session, str) or not session.strip():
        raise ValueError("GDEClaw session.header 缺少 root_session_id")
    if len(records) < 2:
        raise ValueError("GDEClaw 会话缺少执行事件")
    if len(records) > 20000:
        raise ValueError("每条 GDEClaw 轨迹最多支持 20000 条记录")
    ordered = ordered_records(records)
    warnings = []
    if any(b["seq"] > a["seq"] + 1 for (_, a), (_, b) in zip(ordered, ordered[1:])):
        warnings.append("原始序号存在间隔，已保留文件提供的全部记录。")
    if refs := sum(blob_count(record) for record in records):
        warnings.append(f"发现 {refs} 处外部正文引用，已保留引用标识。当前文件未内嵌这些正文。")
    agent = header.get("root_agent_id")
    identity = None
    if isinstance(agent, str) and agent.strip():
        agent = agent.strip()
        identity = AgentIdentity(name=agent, key=agent.casefold(), agent_id=agent,
                                 span_id=str(header.get("id") or "gdeclaw:1"), field="root_agent_id")
    base = Path(filename).stem
    return Trajectory(
        title=f"{base} · {session}" if multiple else base,
        task_id=session, dataset="gdeclaw", source=filename, input_format="gdeclaw",
        task_description=task_goal(records), agent_framework_description=FRAMEWORK, agent_identity=identity,
        messages=[event_message(record, index, step) for step, (index, record) in enumerate(ordered)],
        gdeclaw=GDEClawProvenance(session_id=session, records=records, warnings=warnings),
    )


def convert_gdeclaw(records, filename):
    sessions = []
    for number, record in enumerate(records, 1):
        if (not isinstance(record, dict) or not isinstance(record.get("type"), str) or not record["type"].strip()
                or type(record.get("seq")) is not int or record["seq"] < 0):
            raise ValueError(f"GDEClaw 第 {number} 条记录需要非空 type 和非负整数 seq")
        if record["type"] == HEADER:
            sessions.append([])
        if not sessions:
            raise ValueError("GDEClaw 文件须以 session.header 开始")
        sessions[-1].append(record)
    return [convert_session(session, filename, multiple=len(sessions) > 1) for session in sessions]
