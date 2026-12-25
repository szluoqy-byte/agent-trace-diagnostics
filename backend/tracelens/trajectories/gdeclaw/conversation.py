"""Index GDEClaw turns first, then read only the selected page of archived events."""

from dataclasses import dataclass

from ..conversation_view import excerpt, normalize_status, output_excerpt, single_choice, turn, turn_page, user_text
from ..diagnostic_content import failed_finish, obj
from .blobs import ArchiveBodyLimit
from .events import event_failed, ordered_records
from .preview import message_tail
from .reader import GDEClawReader, read_gdeclaw
from .replay import stream_response

TERMINAL = {"stop", "end_turn", "stop_sequence", "complete", "completed", "success", "finished"}


@dataclass
class ArchiveTurn:
    start: int | None = None
    user: int | None = None
    end: int | None = None
    model: int | None = None
    assistant: int | None = None
    last_tool: int = -1
    activity: bool = False


def archive_turns(records):
    """Use raw lifecycle boundaries, even if an exporter reuses a trace ID."""
    children = {row["trace"] for row in records if isinstance(row.get("trace"), str) and row.get("parent_trace")
                and row.get("parent_trace") != row.get("trace")}
    active, starts, turns = {}, {}, []
    for order, (number, row) in enumerate(ordered_records(records)):
        scope = GDEClawReader.scope(row)
        if scope in children:
            continue
        event = row["type"]
        current = active.get(scope)
        role = obj(obj(row.get("data")).get("message")).get("role") if event == "message.observed" else None
        if event == "trace.started":
            if current is None or current.start is not None or current.activity:
                current = ArchiveTurn()
                turns.append(current)
                active[scope] = current
            current.start = number
        elif role == "user":
            if current is None or current.user is not None or current.activity:
                current = ArchiveTurn()
                turns.append(current)
                active[scope] = current
            current.user = number
        elif event in ("trace.completed", "trace.failed", "trace.error", "trace.cancelled", "trace.timeout"):
            if current is None:
                current = ArchiveTurn()
                turns.append(current)
            current.end = number
            active.pop(scope, None)
        elif current is not None:
            if role == "assistant":
                current.assistant = number
                current.activity = True
            elif event == "model.call.started":
                current.activity = True
                if isinstance(row.get("call"), str) and row["call"]:
                    starts[scope, row["call"]] = current
            elif event in ("model.call.completed", "model.call.error"):
                if isinstance(row.get("call"), str) and starts.get((scope, row["call"])) is current:
                    current.model = number
            elif event.startswith("tool."):
                current.last_tool = order
                current.activity = True
    return turns


def archive_turn(reader, row):
    def read(number, fields):
        try:
            event, links = reader.event(number, fields, follow_messages=False)
        except ArchiveBodyLimit:
            return {}, True
        return obj(event.get("data")), any(link["status"] != "resolved" for link in links)

    input_ = None
    if number := row.user:
        data, missing = read(number, {"message"})
        input_ = excerpt(user_text(data.get("message")), step=reader.order[number],
                         status="unavailable" if missing else "recorded")
    if row.start and (not input_ or not input_["text"]):
        data, missing = read(row.start, {"input"})
        text = user_text(data.get("input"))
        if text or not input_:
            input_ = excerpt(text, step=reader.order[row.start], status="unavailable" if missing else "recorded")

    output = None
    if number := row.end:
        raw = reader.raw(number)
        data, missing = read(number, {"output", "structured_output", "response", "result", "status", "error"})
        value = next((data[key] for key in ("output", "structured_output", "response", "result") if data.get(key) is not None), None)
        failed = (raw["type"] != "trace.completed" or event_failed(raw)
                  or event_failed({**raw, "data": data}))
        output = output_excerpt(value, "agent", step=reader.order[number], finish=data.get("status"), failed=failed)
        if not output["text"] and not failed:
            references, missing_refs = read(number, {"messages"})
            missing |= missing_refs
            boundary = reader.order[row.user or row.start] if row.user or row.start else -1
            refs = references.get("messages")
            for ref in reversed(refs if isinstance(refs, list) else []):
                reference = obj(ref).get("message_event_id")
                if not isinstance(reference, str) or not reference:
                    continue
                matches = reader.earlier_messages(raw, reference, number)
                if len(matches) != 1:
                    missing = True
                    break
                if reader.order[matches[0]] < boundary:
                    continue
                try:
                    message, partial = message_tail(reader, matches[0])
                except ArchiveBodyLimit:
                    missing = True
                    break
                if message.get("role") == "assistant":
                    missing |= partial
                    if not partial:
                        output = output_excerpt(message, "agent", step=reader.order[matches[0]])
                    break
            if not output["text"] and missing:
                output["status"] = "unavailable"

    if row.assistant and reader.order[row.assistant] > row.last_tool and (not output or output["status"] == "missing"):
        try:
            message, missing = message_tail(reader, row.assistant)
        except ArchiveBodyLimit:
            message, missing = {}, True
        finish = message.get("finish_reason") or message.get("finished_reason")
        if not missing and (message.get("is_last") is True or normalize_status(finish) in TERMINAL):
            output = output_excerpt(message, "agent", step=reader.order[row.assistant])

    if row.model and reader.order[row.model] > row.last_tool and (not output or output["status"] in {"missing", "unavailable"}):
        data, missing = read(row.model, {"response", "output"})
        response = data.get("response") or data.get("output")
        raw = reader.raw(row.model)
        if not response:
            response = stream_response(obj(raw.get("data")))
        choice = single_choice(response)
        message = choice.get("message") if choice else response
        finish = choice.get("finish_reason") or obj(message).get("finished_reason") or obj(message).get("finish_reason")
        later_assistant = row.assistant and reader.order[row.assistant] > reader.order[row.model]
        if (not later_assistant or (output and output["status"] == "unavailable")) and not missing and (
                            normalize_status(finish) in TERMINAL or failed_finish(finish)
                            or obj(message).get("refusal") or normalize_status(finish) in {"length", "max_tokens"}):
            output = output_excerpt(message, "model", step=reader.order[row.model], finish=finish, failed=event_failed(raw))
    if not output and not row.end and row.activity:
        output = excerpt("", status="incomplete", origin="agent")
    return turn(input_, output)


def archive_conversation(data, offset):
    source = data["gdeclaw"]

    def resolve(selected):
        with read_gdeclaw(source) as reader:
            return [archive_turn(reader, row) for row in selected]

    return turn_page(data, archive_turns(source["records"]), offset, resolve=resolve)
