"""Canonical trajectory and evidence-source contracts shared across engines."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from tracelens.contracts import Contract


OutcomeDeviation = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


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


class Trajectory(Contract):
    title: str
    task_id: str
    dataset: str = "custom"
    task_description: str = ""
    outcome: Literal["failed", "succeeded", "unknown"] = "unknown"
    outcome_deviation: OutcomeDeviation = ""
    business_revision: int = Field(default=0, ge=0, exclude=True)
    messages: list[Message] = Field(min_length=1, max_length=20000)
    context: str = ""
    source: str = ""
    annotation: dict = Field(default_factory=dict)
    kind: Literal["imported", "demo"] = "imported"
    runtime_inputs: list[RuntimeInput] = Field(default_factory=list)
    agent_framework_description: str = ""
    otel: OTelProvenance | None = None
    input_format: Literal["deepagent", "gdeclaw"] | None = None
    deepagent: DeepAgentProvenance | None = None
    gdeclaw: GDEClawProvenance | None = None
    agent_identity: AgentIdentity | None = None

    @model_validator(mode="after")
    def indices(self):
        if self.outcome_deviation and self.outcome != "failed":
            raise ValueError("仅业务失败的轨迹支持填写业务结果偏差分析")
        if any(m.step != i for i, m in enumerate(self.messages)):
            raise ValueError("step 必须是从 0 开始的连续消息索引")
        if len({s.source_id for s in self.runtime_inputs}) != len(self.runtime_inputs):
            raise ValueError("runtime_inputs.source_id 必须唯一")
        if any(s.available_from >= len(self.messages) for s in self.runtime_inputs):
            raise ValueError("运行时输入的可见时间超出轨迹范围")
        return self

    def input_json(self, *, fingerprint=False):
        # Preserve the hashes of existing traces/reports when no new sources exist.
        # Outcome deviation is post-run metadata with its own report snapshot.
        excluded = {"annotation", "otel", "input_format", "deepagent", "agent_identity", "outcome_deviation"}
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


def trajectory_format(data: dict) -> str:
    return data.get("input_format") or ("otel_genai" if data.get("otel") else "messages")
