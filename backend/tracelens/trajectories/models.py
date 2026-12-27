"""Persisted source envelope and backwards-compatible diagnosis projections."""

from typing import Annotated, Literal

from pydantic import AfterValidator, ConfigDict, Field, JsonValue, StringConstraints, model_validator

from tracelens.contracts import Contract


def _version_label(name: str) -> str:
    if name == '未标注':
        raise ValueError('请填写实际版本名，未标注时请留空')
    return name


AgentVersion = Annotated[str, StringConstraints(strip_whitespace=True, max_length=80,
                                               pattern=r"^[^\x00-\x1f\x7f]*$"), AfterValidator(_version_label)]
OutcomeDeviation = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]
FORMAT_ID = r"^[a-z][a-z0-9_]{0,63}$"
FormatId = Annotated[str, StringConstraints(pattern=FORMAT_ID)]


class OTelSource(Contract):
    trace_id: str
    span_id: str
    attribute: str
    message_index: int | None = None


class OTelProvenance(Contract):
    trace_id: str
    adapter_version: str = "otel-genai-v1"
    spans: list[dict] = Field(max_length=20000)
    warnings: list[str] = Field(default_factory=list)


class DeepAgentProvenance(Contract):
    trace_id: str
    spans: list[dict] = Field(min_length=1)
    export_metadata: dict


class GDEClawArchive(Contract):
    content_base64: str | None = None
    sha256: str
    event_path: str
    file_count: int
    blob_count: int
    event_bytes: int = 0
    analysis_bytes: int = 0
    referenced_files: int = 0
    resolved_refs: int = 0
    unresolved_refs: int = 0
    template_refs: int = 0
    events_inlined: bool = False
    indexed: bool = False


class GDEClawProvenance(Contract):
    session_id: str
    records: list[dict] = Field(min_length=2, max_length=20000)
    warnings: list[str] = Field(default_factory=list)
    archive: GDEClawArchive | None = None


class Message(Contract):
    """Linear projection. Execution identity and topology live in execution_model."""
    step: int = Field(ge=0)
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    name: str = ""
    source_step: str = ""
    judgable: bool | None = None
    compress_role: Literal["compress", "preserve", "default"] = "default"
    source_refs: list[OTelSource] = Field(default_factory=list)
    evidence_fields: list[dict] = Field(default_factory=list, exclude=True)


class RuntimeInput(Contract):
    """Explicit importer attestation, never inferred from arbitrary metadata."""
    source_id: str = Field(min_length=1)
    kind: Literal["task", "policy", "tool_schema"]
    content: str = Field(min_length=1)
    provenance: str = Field(min_length=1)
    available_from: int = Field(ge=0)
    visibility: Literal["agent_visible"]


class AgentIdentity(Contract):
    name: str
    key: str
    agent_id: str | None = None
    span_id: str
    field: str


class CapturedCall(Contract):
    """Optional portable execution evidence. Steps are diagnosis indices, not display ordinals."""
    span_id: str = Field(min_length=1, max_length=500)
    parent_id: str | None = None
    title: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    # Container spans and observations without a body can have no message of their own.
    steps: list[int]
    start_offset_us: int | None = Field(default=None, ge=0)
    end_offset_us: int | None = Field(default=None, ge=0)
    status_code: int | str | None = None
    finish_reason: str | None = None
    input: JsonValue = None
    output: JsonValue = None
    raw: dict[str, JsonValue] = Field(default_factory=dict, exclude_if=lambda value: not value)


class AdapterSource(Contract):
    """Source-private JSON is kept apart from the model-visible message stream."""
    version: str = Field(default="1", min_length=1)
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    calls: list[CapturedCall] = Field(default_factory=list, max_length=20000)
    time_origin_unix_us: int | None = Field(default=None, ge=0)


class OriginalFile(Contract):
    """Import-only bytes. Only the server-side upload preview serializes them."""
    model_config = ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")

    extension: Literal["json", "jsonl", "csv", "zip", "bin"]
    content: bytes = Field(repr=False)


class Trajectory(Contract):
    title: str
    task_id: str
    dataset: str = "custom"
    task_description: str = ""
    outcome: Literal["failed", "succeeded", "unknown"] = "unknown"
    outcome_deviation: OutcomeDeviation = ""
    business_analysis: OutcomeDeviation = Field(default="", exclude_if=lambda v: not v)
    business_revision: int = Field(default=0, ge=0, exclude=True)
    messages: list[Message] = Field(min_length=1, max_length=20000)
    linear_error: str = Field(default="", exclude_if=lambda v: not v)
    context: str = ""
    source: str = ""
    annotation: dict = Field(default_factory=dict)
    kind: Literal["imported", "demo"] = "imported"
    runtime_inputs: list[RuntimeInput] = Field(default_factory=list)
    agent_framework_description: str = ""
    otel: OTelProvenance | None = None
    input_format: FormatId | None = None
    deepagent: DeepAgentProvenance | None = None
    gdeclaw: GDEClawProvenance | None = None
    agent_identity: AgentIdentity | None = None
    # Release labels are library metadata. They must never affect capture or engine identity.
    agent_version: AgentVersion = Field(default="", exclude_if=lambda v: not v)
    adapter_source: AdapterSource | None = Field(default=None, exclude_if=lambda v: v is None)
    original_file: OriginalFile | None = Field(default=None, exclude=True, repr=False)

    def preview_data(self):
        data = self.model_dump()
        if self.original_file is not None:
            data["original_file"] = self.original_file.model_dump(mode="json")
        return data

    @property
    def format_id(self) -> str:
        return self.input_format or self.legacy_format

    @property
    def legacy_format(self) -> str:
        return _legacy_format(vars(self))

    @model_validator(mode="after")
    def indices(self):
        if self.outcome_deviation and self.outcome != "failed":
            raise ValueError("仅业务失败的轨迹支持填写业务结果偏差分析")
        if self.business_analysis and self.outcome == "failed":
            raise ValueError("业务失败时请将分析填写在业务结果偏差分析中")
        if any(m.step != i for i, m in enumerate(self.messages)):
            raise ValueError("step 必须是从 0 开始的连续消息索引")
        if len({s.source_id for s in self.runtime_inputs}) != len(self.runtime_inputs):
            raise ValueError("runtime_inputs.source_id 必须唯一")
        if any(s.available_from >= len(self.messages) for s in self.runtime_inputs):
            raise ValueError("运行时输入的可见时间超出轨迹范围")
        if sum(s is not None for s in (self.otel, self.deepagent, self.gdeclaw, self.adapter_source)) > 1:
            raise ValueError("一条轨迹只能绑定一种原始来源")
        if self.adapter_source:
            seen = set()
            for call in self.adapter_source.calls:
                if call.span_id in seen or (call.parent_id is not None and call.parent_id not in seen):
                    raise ValueError("调用 ID 必须唯一，父调用必须排在子调用之前")
                if call.start_offset_us is not None and call.end_offset_us is not None and call.end_offset_us < call.start_offset_us:
                    raise ValueError("调用结束时间早于开始时间")
                seen.add(call.span_id)
                mapped = set()
                for step in call.steps:
                    if not 0 <= step < len(self.messages) or step in mapped:
                        raise ValueError("调用引用了重复或越界的诊断步骤")
                    mapped.add(step)
        return self

    def input_json(self, *, fingerprint=False):
        # Preserve the hashes of existing traces/reports when no new sources exist.
        # Outcome deviation is post-run metadata with its own report snapshot.
        excluded = {"annotation", "otel", "input_format", "deepagent", "agent_identity", "agent_version", "outcome_deviation", "business_analysis"}
        if fingerprint and self.adapter_source is not None:
            excluded.discard("input_format")
        else:
            excluded.add("adapter_source")
        if self.gdeclaw is None or not fingerprint:
            excluded.add("gdeclaw")
        if fingerprint:
            excluded |= {"title", "source"}
        if not self.runtime_inputs:
            excluded.add("runtime_inputs")
        if not self.agent_framework_description:
            excluded.add("agent_framework_description")
        excluded_fields = {key: True for key in excluded}
        if fingerprint and self.gdeclaw is not None:
            if self.gdeclaw.archive is None:
                excluded_fields["gdeclaw"] = {"archive"}
            elif self.gdeclaw.archive.indexed:
                excluded_fields["gdeclaw"] = {"archive": {"content_base64"}}
            elif not self.gdeclaw.archive.events_inlined:
                excluded_fields["gdeclaw"] = {"archive": {"events_inlined", "indexed"}}
            else:
                excluded_fields["gdeclaw"] = {"archive": {"indexed"}}
        message_fields = {}
        for i, message in enumerate(self.messages):
            fields = {"source_refs"}
            if message.judgable is None:
                fields.add("judgable")
            if message.compress_role == "default":
                fields.add("compress_role")
            if fields:
                message_fields[i] = fields
        if message_fields:
            excluded_fields["messages"] = message_fields
        return self.model_dump_json(exclude=excluded_fields)


# Fixed historical storage keys. All new formats use input_format and adapter_source.
LEGACY_SOURCES = (("otel", "otel_genai"), ("deepagent", "deepagent"), ("gdeclaw", "gdeclaw"))


def _legacy_format(data: dict) -> str:
    return next((format_id for field, format_id in LEGACY_SOURCES if data.get(field)), "messages")


def trajectory_format(data: dict) -> str:
    return data.get("input_format") or _legacy_format(data)
