"""AMS NOCCowork exports the final message list without workflow nodes."""

from collections import defaultdict

from ..protocols import ams
from ..registry import TrajectoryAdapter, UploadTemplate

FORMAT = "ams_noc_cowork"


def matches(row):
    if row.get("type") == "node" or "flow_id" in row:
        return False
    output = ams.mapping(row.get("outputs")).get("output")
    return isinstance(output, list) and any(
        isinstance(msg, dict) and "info" in msg and "parts" in msg for msg in output)


def convert_batch(rows, filename):
    groups = defaultdict(list)
    for row in rows:
        session = ams.session_id(row)
        if not session:
            raise ValueError("AMS_NOCCowork 缺少底层会话 session_id 或执行消息")
        groups[session].append(row)
    return [ams.project(records, ams.entries(records), session=session, filename=filename,
                        format_id=FORMAT, agent="NOCCowork") for session, records in groups.items()]


ADAPTER = TrajectoryAdapter(
    template=UploadTemplate("ams-noc-cowork-template.json", "AMS_NOCCowork JSON"),
    id=FORMAT, label="AMS_NOCCowork", matches=matches, convert_batch=convert_batch,
    normalize=ams.normalize, conversation=ams.conversation,
    diagnosis_sources=ams.diagnosis_sources, quality=ams.quality, quality_profile="ams-tool-evidence-v1",
)
