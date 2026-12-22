"""Exercise both AMS envelopes through HTTP import, source links and offline engine inputs."""

import json

from fastapi.testclient import TestClient

from tracelens.config import Settings
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trace.evidence import build_evidence
from tracelens.diagnosis.engines.trajdebug.input import to_unified
from tracelens.diagnosis.evidence import locate_quote
from tracelens.main import create_app
from tracelens.trajectories import registry
from tracelens.trajectories.models import Trajectory


FORMATS = ("ams_noc_cowork", "ams_troubleshooting")
PROMPT = "请查一下图书馆有没有这本书。"
ANSWER = "这本书目前可以借阅。"


def capture(workflow):
    start = 1_750_000_000_000

    def message(key, offset, parts, finish=None):
        info = {"id": key, "session_id": "library", "role": "user", "time": {"created": start + offset}}
        if finish:
            info.update(role="assistant", parent_id="question", model_id="catalog", finish=finish)
            info["time"]["completed"] = start + offset + 90
        return {"info": info, "parts": parts}

    def tool(key, offset, **result):
        return {"id": key, "type": "tool", "tool": "lookup", "call_id": f"call-{key}",
                "state": {"input": {"book": "A-57"}, "status": "completed", **result,
                          "time": {"start": start + offset, "end": start + offset + 10}}}

    messages = [
        message("question", 0, [{"type": "text", "text": PROMPT}]),
        message("search", 100, [
            tool("offline", 110, status="error", error="CATALOG_UNAVAILABLE"),
            tool("retry", 130, output={"state": "AVAILABLE_ON_SHELF"}),
            tool("unrecorded", 150),
        ], "tool-calls"),
        message("reply", 200, [{"type": "text", "text": ANSWER}], "stop"),
    ]
    row = {"display_name": {"zh_CN": "图书检索", "en_US": "Library"}, "status": "succeeded",
           "outputs": {"output": messages, "reasoning_answers": ["ARCHIVE_ONLY"]}}
    if workflow:
        row.update(id="catalog-node", name="catalog", type="node", session_id="outer", flow_id="library-flow",
                   start_time=start, end_time=start + 300, inputs={"message": PROMPT},
                   process_data={"node_type": "deepagent", "process_type": "common"})
        row["outputs"]["session_id"] = "library"
    return json.dumps([row], ensure_ascii=False).encode()


def check_engine_inputs(trace, step):
    failure, _ = registry.prepare_failure_trace(trace.model_copy(update={"outcome": "failed"}))
    messages = [row["content"] for row in to_unified(failure)["messages"]]
    events = to_agentdebugx(failure)["events"]
    assert [row.get("input", row.get("output")) for row in events] == messages
    assert [row["content"] for row in to_chief(failure)["history"]] == messages
    assert events[step]["metadata"]["span_id"] == "retry"
    assert "AVAILABLE_ON_SHELF" in messages[step]
    assert locate_quote("AVAILABLE_ON_SHELF", failure, preferred=step, exact_step=True)["original_matched"]
    assert "CATALOG_UNAVAILABLE" in "\n".join(messages)
    evidence, refs, stats = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert stats["tools"] == 3 and stats["errors"] == 1
    assert stats["efficiency_coverage"]["missing_result"] == 1
    assert evidence["final_delivery"]["text"] == ANSWER
    assert "T2" in evidence["efficiency_candidates"] and "T3" not in evidence["efficiency_candidates"]
    assert refs["T2"]["span_id"] == "retry" and refs["T2"]["step"] == step
    assert "ARCHIVE_ONLY" not in str([messages, evidence])


def test_ams_mixed_import_library_detail_and_engine_links(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url="", model=""))
    client = TestClient(app)
    formats = client.get("/api/config").json()["trajectory_formats"]
    assert set(FORMATS) <= {fmt["id"] for fmt in formats}
    files = [("files", (f"capture-{i}.json", capture(workflow), "application/json"))
             for i, workflow in enumerate((False, True))]
    preview = client.post("/api/import/preview", files=files).json()
    assert [row["input_format"] for row in preview["rows"]] == list(FORMATS)
    ids = client.post("/api/import", files=files).json()["trace_ids"]
    assert len(set(ids)) == 2
    assert client.post("/api/import", files=files).json()["trace_ids"] == ids
    for fmt, trace_id in zip(FORMATS, ids, strict=True):
        page = client.get("/api/trace-library", params={"input_format": fmt}).json()
        assert page["total"] == 1 and page["items"][0]["id"] == trace_id
        path = f"/api/traces/{trace_id}"
        data = client.get(path).json()["data"]
        assert data["adapter_source"]["has_calls"] and "payload" not in data["adapter_source"]
        turn, = client.get(path + "/conversation").json()["turns"]
        assert turn["input"]["text"] == PROMPT and turn["output"]["text"] == ANSWER
        view = client.get(path + "/execution").json()
        calls = {call["span_id"]: call for call in view["calls"]}
        assert calls["question"]["kind"] == "USER"
        for key in ("search", "reply"):
            assert calls[key]["kind"] == "LLM" and not calls[key]["has_request"]
        assert calls["offline"]["status_code"] == "error" and calls["unrecorded"]["output"] is None
        retry = calls["retry"]
        assert retry["kind"] == "TOOL" and retry["parent_id"] == "search"
        assert retry["input"] == {"book": "A-57"} and retry["output"] == {"state": "AVAILABLE_ON_SHELF"}
        assert retry["raw"]["call_id"] == "call-retry" and retry["raw"]["state"]["output"] == retry["output"]
        assert retry["duration_us"] == 10_000
        step, = [edge["step"] for edge in view["message_sources"] if edge["span_id"] == "retry" and edge["primary"]]
        trace = Trajectory.model_validate(app.state.store.trace(trace_id)["data"])
        assert "ARCHIVE_ONLY" in str(trace.adapter_source.payload)
        check_engine_inputs(trace, step)
