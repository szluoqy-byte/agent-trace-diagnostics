"""AMS TroubleshootingAgent emits workflow start, interrupt and resume snapshots."""

from collections import defaultdict

from ..protocols import ams
from ..registry import TrajectoryAdapter, UploadTemplate

FORMAT = "ams_troubleshooting"


def matches(row):
    return (row.get("type") == "node"
            and ams.mapping(row.get("process_data")).get("node_type") == "deepagent")


def flow_key(row):
    return ams.identifier(row.get("session_id")), ams.identifier(row.get("flow_id"))


def sessions(rows):
    # An initial node has only the workflow IDs. Link it to the same flow's result,
    # never to an arbitrary session on the same outer conversation.
    links = defaultdict(set)
    indexed = []
    for row in rows:
        inputs = ams.mapping(row.get("inputs"))
        session = (ams.session_id(row) or ams.identifier(inputs.get("deep_agent_session_id"))
                   or ams.identifier(ams.mapping(row.get("process_data")).get("session_id"))
                   or ams.identifier(inputs.get("session_id")))
        key = flow_key(row)
        if session:
            links[key].add(session)
        indexed.append((row, key, session))
    groups = defaultdict(list)
    for row, key, session in indexed:
        if not session:
            if not key[1] or len(links[key]) != 1:
                raise ValueError("AMS_TroubleshootingAgent 无法唯一关联工作流节点，请导出完整会话")
            session = next(iter(links[key]))
        groups[session].append(row)
    return groups


def workflow_entries(records):
    messages = ams.entries(records)
    prompts = {}
    for number, row in ams.record_order(records):
        prompt = ams.mapping(row.get("inputs")).get("message")
        if isinstance(prompt, str) and prompt.strip():
            prompts.setdefault(flow_key(row), (number, row, prompt))

    # On resume, the output may contain only assistant messages. Their parent
    # names the omitted user message. A question/answer is already a tool result.
    for message in list(messages.values()):
        if message.info["role"] != "assistant":
            continue
        parent = ams.identifier(message.info.get("parent_id"))
        key = flow_key(records[message.record - 1])
        if not parent or parent in messages or key not in prompts:
            continue
        number, row, prompt = prompts[key]
        start = ams.timestamp(row.get("start_time"))
        if message.created and (not start or start > message.created):
            start = message.created
        messages[parent] = ams.Entry(number, None, {"id": parent, "role": "user", "time": {"created": start}},
                                     [{"type": "text", "text": prompt}])
    return messages


def convert_batch(rows, filename):
    result = []
    for session, records in sessions(rows).items():
        result.append(ams.project(records, workflow_entries(records), session=session, filename=filename,
                                  format_id=FORMAT, agent="TroubleshootingAgent"))
    return result


ADAPTER = TrajectoryAdapter(
    template=UploadTemplate("ams-troubleshooting-template.json", "AMS_TroubleshootingAgent JSON"),
    id=FORMAT, label="AMS_TroubleshootingAgent", matches=matches, convert_batch=convert_batch,
    normalize=ams.normalize, conversation=ams.conversation,
    diagnosis_sources=ams.diagnosis_sources, quality=ams.quality, quality_profile="ams-tool-evidence-v1",
)
