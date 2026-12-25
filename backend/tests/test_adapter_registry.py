"""Install single-file adapters without editing the model, router or engine dispatch."""

import ast
import json
import sys
from dataclasses import replace
from importlib.util import resolve_name
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from tracelens.config import ROOT, Settings
from tracelens.diagnosis.engines.agentdebugx.runner import to_agentdebugx
from tracelens.diagnosis.engines.chief.runner import to_chief
from tracelens.diagnosis.engines.trace.evidence import build_evidence
from tracelens.diagnosis.engines.trajdebug.input import to_unified
from tracelens.main import create_app
from tracelens.trajectories import adapters, registry
from tracelens.trajectories.ingest import expanded_bytes, fingerprint, parse_upload
from tracelens.trajectories.models import Trajectory

MODULE = """
from tracelens.trajectories.registry import TrajectoryAdapter
from tracelens.trajectories.models import AdapterSource, CapturedCall, Message, Trajectory


def convert(row, filename):
    task = row["case_id"]
    prompt = row["prompt"]
    answer = row["answer"]
    calls = [
        CapturedCall(span_id="root", title="Support", kind="AGENT", steps=[3], input=prompt, output=answer,
                     start_offset_us=0, end_offset_us=8),
        CapturedCall(span_id="lookup", title="lookup", parent_id="root", kind="TOOL", steps=[1],
                     input={"order": 1}, output={"state": "done"}, start_offset_us=1, end_offset_us=2),
        CapturedCall(span_id="chat", title="Reply", parent_id="root", kind="LLM", steps=[2],
                     input={"messages": [{"role": "user", "content": prompt}]},
                     output={"content": answer}, start_offset_us=3, end_offset_us=7),
    ]
    return [Trajectory(
        title=task, task_id=task, source=filename, task_description=prompt, outcome="failed",
        messages=[Message(step=i, role=role, content=text, source_step=str(i)) for i, (role, text) in enumerate(
            [("user", prompt), ("tool", "done"), ("assistant", answer), ("assistant", answer)])],
        adapter_source=AdapterSource(version="v1", calls=calls, payload={"note": row["capture_only"]}),
    )]


ADAPTER = TrajectoryAdapter(id="order_log", label="Order Log", matches=lambda row: "case_id" in row, convert=convert)
"""

RECORD = {"case_id": "order-1", "prompt": "订单如何？", "answer": "已完成。", "capture_only": "PRIVATE_SOURCE_ONLY"}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    # Simulate one file installed in the trusted package before service startup.
    directory = tmp_path / "adapters"
    directory.mkdir()
    (directory / "order_adapter.py").write_text(MODULE, encoding="utf8")
    monkeypatch.setattr(adapters, "__path__", [*adapters.__path__, str(directory)])
    discover = registry.registered_adapters
    discover.cache_clear()
    yield directory
    discover.cache_clear()
    for module in ("order_adapter", "other_adapter"):
        sys.modules.pop(f"{adapters.__name__}.{module}", None)


def test_new_format_import_task_views_and_engine_inputs(installed, tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    formats = client.get("/api/config").json()["trajectory_formats"]
    assert {"id": "order_log", "label": "Order Log", "extensions": [".json", ".jsonl"]} in formats
    files = {"files": ("orders.jsonl", json.dumps(RECORD) + "\n" + json.dumps(dict(RECORD, case_id="order-2")))}
    preview = client.post("/api/import/preview", files=files).json()
    assert [row["input_format"] for row in preview["rows"]] == ["order_log", "order_log"]
    task = client.post("/api/tasks", json={"name": "orders", "preview_id": preview["id"]})
    assert task.status_code == 200
    assert client.get("/api/tasks/" + task.json()["task_id"]).json()["formats"] == ["order_log"]
    trace_id, _ = client.post("/api/import", files=files).json()["trace_ids"]
    assert client.get("/api/trace-library?input_format=order_log").json()["total"] == 2
    assert client.get("/api/trace-library?input_format=invalid").status_code == 422
    path = f"/api/traces/{trace_id}"
    public = client.get(path).json()["data"]
    assert public["adapter_source"] == {"version": "v1", "has_calls": True}
    assert "PRIVATE_SOURCE_ONLY" not in str(public)
    assert client.get(path + "/original").json() == RECORD
    view = client.get(path + "/execution").json()
    assert view["calls"][2]["has_request"] and view["calls"][1]["depth"] == 1
    assert client.get(path + "/execution?summary=true").json()["calls"][2]["has_request"]
    assert client.get(path + "/conversation").json()["turns"][0]["output"]["text"] == RECORD["answer"]
    play = client.get(f"/api/playground/traces/{trace_id}?span_id=chat").json()
    assert play["parameters"]["messages"][0]["content"] == RECORD["prompt"]
    assert play["original_output"]["format"] == "order_log"
    trace = Trajectory.model_validate(app.state.store.trace(trace_id)["data"])
    assert trace.adapter_source.payload["note"] == "PRIVATE_SOURCE_ONLY"
    assert fingerprint(trace) != fingerprint(trace.model_copy(update={"input_format": "other_log"}))
    failure, snapshot = registry.prepare_failure_trace(trace)
    assert snapshot is None
    native, events, history = to_unified(failure), to_agentdebugx(failure), to_chief(failure)
    assert len(native["messages"]) == len(events["events"]) == len(history["history"]) == 4
    assert events["events"][1]["metadata"]["span_id"] == "lookup"
    assert history["history"][2]["parent_step"] == 3
    evidence, refs, stats = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert evidence["efficiency_candidates"] == ["T1"]
    assert refs["T1"]["step"] == 1 and stats["delivery"]["reason"] == "agent_output"
    assert "PRIVATE_SOURCE_ONLY" not in str([trace.input_json(), native, events, history, evidence])


@pytest.mark.parametrize("bad_id", ["deepagent", "messages", "all", "x/y"])
def test_registry_refuses_conflicting_or_reserved_ids(installed, bad_id):
    (installed / "other_adapter.py").write_text(MODULE.replace('id="order_log"', f'id="{bad_id}"'), encoding="utf8")
    with pytest.raises(ValueError, match="格式 ID"):
        registry.registered_adapters()


def test_competing_recognizers_do_not_depend_on_discovery_order(installed):
    (installed / "other_adapter.py").write_text(MODULE.replace('id="order_log"', 'id="other_log"'), encoding="utf8")
    with pytest.raises(ValueError, match="同时匹配"):
        parse_upload(json.dumps(RECORD).encode(), "order.json", workbench=True)


def test_rejects_changed_references_and_malformed_calls(installed, monkeypatch):
    trace, = parse_upload(json.dumps(RECORD).encode(), "order.json", workbench=True)
    data = trace.model_dump()
    data["adapter_source"]["calls"][1]["steps"] = [5]
    with pytest.raises(ValidationError, match="诊断步骤"):
        Trajectory.model_validate(data)
    adapter = registry.adapter_for(trace)

    def reorder(t):
        return t.model_copy(update={"messages": t.messages[::-1]}), {"messages": []}

    monkeypatch.setattr(registry, "registered_adapters", lambda: {adapter.id: replace(adapter, prepare_failure=reorder)})
    with pytest.raises(ValueError, match="步骤顺序"):
        registry.prepare_failure_trace(trace)


def test_single_file_with_only_messages_and_no_custom_source(installed, tmp_path):
    (installed / "other_adapter.py").write_text("""
from tracelens.trajectories.registry import TrajectoryAdapter
from tracelens.trajectories.models import Message, Trajectory


def convert(row, filename):
    return [Trajectory(title=filename, task_id=filename, outcome="failed", messages=[
        Message(step=0, role="user", content=row["ask"]), Message(step=1, role="assistant", content=row["reply"])
    ])]


ADAPTER = TrajectoryAdapter(id="chat", label="Chat", matches=lambda row: "ask" in row, convert=convert)
""", encoding="utf8")
    trace, = parse_upload(b'{"ask":"q","reply":"a"}', "chat.json", workbench=True)
    app = create_app(Settings(data_dir=tmp_path))
    trace_id = app.state.store.add_trace(trace)["id"]
    assert TestClient(app).get(f"/api/traces/{trace_id}/original").content == b'{"ask":"q","reply":"a"}'
    assert trace.input_format == "chat" and trace.adapter_source.calls == []
    assert registry.diagnosis_sources(trace) == {}
    assert to_chief(trace)["history"][0]["content"] == "q"
    assert to_agentdebugx(trace)["events"][1]["output"] == "a"
    assert to_unified(trace)["messages"][1]["content"] == "a"
    evidence, refs, stats = build_evidence(trace.model_copy(update={"outcome": "succeeded"}))
    assert not refs and not stats["tools"] and not evidence["efficiency_candidates"]


def test_specific_archive_signature_takes_precedence_over_generic_zip(installed):
    from io import BytesIO
    from zipfile import ZipFile

    (installed / "other_adapter.py").write_text(MODULE.split("ADAPTER =")[0] + """
from io import BytesIO
from zipfile import ZipFile
import json


def parse_file(content, name, limit):
    with ZipFile(BytesIO(content)) as archive:
        if archive.getinfo("order.json").file_size > limit:
            raise ValueError("oversize")
        return convert(json.loads(archive.read("order.json")), name)


ADAPTER = TrajectoryAdapter(id="order_bundle", label="Order Bundle", extensions=(".zip",),
    matches_file=lambda raw, name: raw.startswith(b"PK") and raw.endswith(b"ORDER-BUNDLE"),
    parse_file=parse_file)
""", encoding="utf8")
    content = BytesIO()
    with ZipFile(content, "w") as archive:
        archive.comment = b"ORDER-BUNDLE"
        archive.writestr("order.json", json.dumps(RECORD))
    trace, = parse_upload(content.getvalue(), "data.zip", workbench=True)
    assert trace.input_format == "order_bundle"
    assert trace.original_file.extension == "zip" and trace.original_file.content == content.getvalue()
    with pytest.raises(ValueError, match="oversize"):
        parse_upload(content.getvalue(), "data.zip", workbench=True, expanded_archive_limit=10)


def test_stale_snapshot_cannot_override_projected_text(installed, monkeypatch):
    trace, = parse_upload(json.dumps(RECORD).encode(), "order.json", workbench=True)
    adapter = registry.adapter_for(trace)

    def stale(t):
        rows = [m.model_dump() for m in t.messages]
        rows[1]["content"] = "a different run"
        return t.model_copy(), {"version": "v1", "messages": rows}

    monkeypatch.setattr(registry, "registered_adapters", lambda: {adapter.id: replace(adapter, prepare_failure=stale)})
    with pytest.raises(ValueError, match="消息快照"):
        registry.prepare_failure_trace(trace)


def test_invalid_parent_reference_fails_before_engine_input(installed, monkeypatch):
    trace, = parse_upload(json.dumps(RECORD).encode(), "order.json", workbench=True)
    adapter = replace(registry.adapter_for(trace), diagnosis_sources=lambda _: {
        1: registry.DiagnosisSource(parent_step=4)
    })
    monkeypatch.setattr(registry, "registered_adapters", lambda: {adapter.id: adapter})
    with pytest.raises(ValueError, match="父步骤越界"):
        to_agentdebugx(trace)


def test_one_module_per_builtin_and_no_imports_from_specific_adapters():
    """Keep the catalog navigable and prevent readers from bypassing discovery."""
    package = Path(adapters.__file__).parent
    paths = {path.stem for path in package.glob("*.py") if path.name != "__init__.py"}
    assert paths == {f"{entry.id}_adapter" for entry in registry.registered_adapters().values()}
    for path in package.parents[1].rglob("*.py"):
        if "_vendor" in path.parts:
            continue
        parent = ".".join(path.parent.relative_to(package.parents[2]).parts)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
            if isinstance(node, ast.ImportFrom):
                module = resolve_name("." * node.level + (node.module or ""), parent)
                imports = [f"{module}.{name.name}" for name in node.names]
            elif isinstance(node, ast.Import):
                imports = [name.name for name in node.names]
            else:
                continue
            for name in imports:
                assert not name.startswith(adapters.__name__ + "."), (path, name)
                if name == adapters.__name__:
                    assert path == Path(registry.__file__), path


def test_every_declared_template_imports_as_its_registered_format():
    for entry in registry.registered_adapters().values():
        if entry.template:
            file = ROOT / "frontend" / "public" / "templates" / entry.template.file
            traces = parse_upload(file.read_bytes(), file.name, workbench=True)
            assert {trace.format_id for trace in traces} == {entry.id}


@pytest.mark.parametrize(("declaration", "error"), [
    ('label=""', "格式名称"),
    ('extensions=(".json", ".json")', "扩展名"),
    ('template=UploadTemplate("../orders.json", "Orders")', "上传模板"),
    ('template=UploadTemplate("orders.zip", "Orders")', "上传模板"),
    ("matches=None", "识别与解析"),
    ("convert_batch=convert", "识别与解析"),
    ("file_fallback=True", "识别与解析"),
    ("stores_file=True", "识别与解析"),
    ("normalize=lambda data, hydrate: None, execution=lambda data: {}", "normalize"),
    ("quality=lambda trace: None", "quality_profile"),
    ('quality_profile="profile"', "quality_profile"),
    ("convert=True", "order_adapter.convert"),
    ("conversation=lambda data: {}", "order_adapter.conversation"),
    ("matches=async_match", "order_adapter.matches"),
    ("replay=lambda data: None", "ReplaySource"),
    ("restore_original=lambda data, *, jsonl: None", "order_adapter.restore_original"),
])
def test_startup_rejects_incomplete_registration(installed, declaration, error):
    extras = """
from dataclasses import replace
from tracelens.trajectories.registry import UploadTemplate

async def async_match(row):
    return True
"""
    (installed / "order_adapter.py").write_text(
        MODULE + extras + f"\nADAPTER = replace(ADAPTER, {declaration})\n", encoding="utf8")
    with pytest.raises(ValueError, match=error):
        create_app(Settings(data_dir=installed.parent))


def test_only_one_registration_per_script(installed):
    (installed / "order_adapter.py").write_text(MODULE + """
OTHER = TrajectoryAdapter(id="other", label="Other", matches=lambda row: False, convert=convert)
""", encoding="utf8")
    with pytest.raises(ValueError, match="每个脚本只能声明一个"):
        registry.registered_adapters()


def test_shadowed_module_name_is_not_silently_ignored(installed):
    (installed / "deepagent_adapter.py").write_text(MODULE, encoding="utf8")
    with pytest.raises(ValueError, match="模块重名.*deepagent_adapter"):
        registry.registered_adapters()


def test_invalid_conversion_and_expansion_fail_as_import_errors(installed):
    (installed / "order_adapter.py").write_text(MODULE + """
from dataclasses import replace
ADAPTER = replace(ADAPTER, matches_file=lambda raw, name: False,
                  parse_file=lambda raw, name, limit: [], expanded_bytes=lambda traces: -1)
""", encoding="utf8")
    adapter = registry.registered_adapters()["order_log"]
    for invalid in (None, {}, [RECORD]):
        with pytest.raises(ValueError, match="Trajectory 列表"):
            adapter.bind(invalid)
    trace, = parse_upload(json.dumps(RECORD).encode(), "orders.json", workbench=True)
    with pytest.raises(ValueError, match="来源不匹配"):
        adapter.bind([trace.model_copy(update={"input_format": "unrelated"})])
    with pytest.raises(ValueError, match="展开大小无效"):
        expanded_bytes([trace])


def test_single_script_registers_batch_download_and_replay_then_can_be_removed(installed, tmp_path, monkeypatch):
    plugin = MODULE.split("ADAPTER =")[0] + """
from tracelens.trajectories.originals import json_file
from tracelens.trajectories.registry import UploadTemplate
from tracelens.trajectories.replay import ReplaySource, ReplayCapture


def convert_batch(rows, name):
    return [convert(row, name)[0] for row in rows if row["answer"]]


class OrderReplay(ReplaySource):
    def capture(self, call, facts):
        capture = super().capture(call, facts)
        return ReplayCapture({**capture.request, "temperature": 0.25, "base_url": "private"},
                             capture.output, mode="reconstructed")


def restore(data, jsonl):
    return json_file([{"case_id": data["task_id"]}], jsonl)


ADAPTER = TrajectoryAdapter(
    id="order_log", label="Order Log", template=UploadTemplate("orders.json", "Orders"),
    matches=lambda row: "case_id" in row, convert_batch=convert_batch, replay=OrderReplay,
    partition_records=lambda rows: {row["case_id"]: [row] for row in rows if row["answer"]}, restore_original=restore,
)
"""
    (installed / "order_adapter.py").write_text(plugin, encoding="utf8")
    app = create_app(Settings(data_dir=tmp_path))
    client = TestClient(app)
    formats = client.get("/api/config").json()["trajectory_formats"]
    template = next(f["template"] for f in formats if f["id"] == "order_log")
    assert template == {"file": "orders.json", "label": "Orders"}
    # Even when one record was skipped, its bytes must not enter the retained trace.
    rows = [RECORD, dict(RECORD, case_id="ignored", answer="")]
    files = {"files": ("orders.json", json.dumps(rows))}
    trace_id, = client.post("/api/import", files=files).json()["trace_ids"]
    path = f"/api/traces/{trace_id}"
    assert client.get(path + "/original").json() == RECORD
    extra = dict(RECORD, case_id="second-order")
    multiple = {"files": ("orders.jsonl", "\n".join(map(json.dumps, [*rows, extra])))}
    replayed, second = client.post("/api/import", files=multiple).json()["trace_ids"]
    assert replayed == trace_id
    assert client.get(f"/api/traces/{second}/original").json() == extra
    play = client.get(f"/api/playground/traces/{trace_id}").json()
    assert play["capture"]["mode"] == "reconstructed"
    assert play["parameters"]["temperature"] == 0.25 and "base_url" not in play["parameters"]
    # Exercise historical rows with no retained upload.
    other, = parse_upload(json.dumps(dict(RECORD, case_id="older")).encode(), "other.json")
    old_id = app.state.store.add_trace(other)["id"]
    assert client.get(f"/api/traces/{old_id}/original").json() == {"case_id": "older"}

    monkeypatch.setattr(adapters, "__path__", [path for path in adapters.__path__ if path != str(installed)])
    registry.registered_adapters.cache_clear()
    restarted = TestClient(create_app(Settings(data_dir=tmp_path)))
    assert "order_log" not in {f["id"] for f in restarted.get("/api/config").json()["trajectory_formats"]}
    assert restarted.get(path + "/original").json() == RECORD
    assert restarted.get(path + "/execution").json()["calls"][2]["has_request"]
    with pytest.raises(ValueError, match="未安装轨迹适配器"):
        registry.prepare_failure_trace(other)
