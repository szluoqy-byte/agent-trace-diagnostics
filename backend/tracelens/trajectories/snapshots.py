"""Bind a report to the exact message text seen during that run."""


def analysis_messages(data, report):
    snapshot = (report or {}).get("input_snapshot") or {}
    return snapshot.get("messages", data["messages"])


def trace_for_report(record, report):
    data = record["data"]
    messages = analysis_messages(data, report)
    return record if messages is data["messages"] else {**record, "data": {**data, "messages": messages}}


def refresh_projection(trace, updated, version, **extra):
    """Use new projection rules on a historical row only if evidence addresses are unchanged."""
    if [m.source_step for m in updated.messages] != [m.source_step for m in trace.messages]:
        return trace, None
    changes = {"messages": updated.messages, "agent_framework_description": updated.agent_framework_description, **extra}
    return trace.model_copy(update=changes), {"version": version, "messages": [m.model_dump() for m in updated.messages]}
