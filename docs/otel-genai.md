# OTel GenAI 数据接入

工作台可在一批中混合上传 OTel GenAI、DeepAgent 和 GDEClaw 轨迹。TrajDebug 统一 JSON 和标准消息日志用于离线评测，已入库的历史轨迹和诊断记录仍可查看。

## 使用

1. 导出 **OTLP JSON**：顶层 `resourceSpans`，其下 `scopeSpans[].spans[]`。JSONL 每行也必须是完整的 OTLP 批次对象。同文件按 `traceId` 合并批次，每个 GenAI trace 生成一条轨迹；不同文件应分别包含完整会话。
2. 在“导入轨迹”选择文件，声明业务运行成功或失败。Span 的 OK / ERROR 状态不会自动转换为任务结果。
3. 在“调用时序”查看各 span 的起止和重叠，点击调用查看输入和输出。在“诊断步骤”展开“OTel 来源”，查看 trace ID、span ID、属性和消息位置、原始 span、resource、scope 和源批次位置。
4. 启动诊断任务。系统按业务结果和诊断等级选择引擎，支持证据跳转、人工复核和报告导出。

可直接上传 [OTLP GenAI 示例](../examples/otel-genai.json)。它是合成格式示例，包含两次模型调用及一次工具调用，转换为四条消息；不是论文测试集，不会自动调用模型。

## 字段映射

| 来源 | 转换规则 |
|---|---|
| `gen_ai.input.messages` | 从完整输入快照还原历史；后续调用必须保留已有历史作为前缀，只追加新消息，不全局删除相同文本。 |
| `gen_ai.output.messages` | 追加一个已选中的 assistant 候选。先核对历史，随后标注 length、content_filter 等异常结束原因。 |
| `role`、`name` | 支持 system / user / assistant / tool；输出未指定 name 时使用 `gen_ai.agent.name`。 |
| `gen_ai.agent.name`、`gen_ai.agent.id` | 识别 Agent，优先使用入口 `invoke_agent` span。建议归属读取关键步骤的来源 span 或其父链。存在稳定 ID 时用于区分同名 Agent。`service.name` 保留为资源属性。 |
| `parts` | 支持 text、tool_call、tool_call_response；以确定性的 JSON 文本保留工具调用 ID、名称、参数和结果。也兼容文本 `content` 及同级的 `tool_calls`、`function_call`、`tool_call_id`、`refusal` 和 `structured_output`。 |
| `gen_ai.system_instructions` | 转为 system 消息，与输入中相同的首条 system 消息合并来源。 |
| `gen_ai.tool.definitions` | 通过已有 runtime_inputs 在该次模型决策步骤提供；后续才出现的定义不提升到全局任务描述。同一 Agent 连续使用相同定义时指回首次记录该定义的步骤。 |
| `execute_tool` span | 原样保存。只有结果已出现在后续模型输入中，且 ID、结果和时间匹配时，才附加工具 span 引用；不假设工具执行结果已经被 Agent 看见。 |
| 其他属性、状态、resource / scope | 保存供核对和导出。TRACE-S 可单独读取工具失败 HTTP 状态和错误类型，未将其拼入 Agent 对话。 |

支持 OTLP AnyValue 的 arrayValue / kvlistValue 结构，也兼容将消息属性编码为 JSON 字符串的 instrumentation。没有输出时仅保留真实输入并显示提示，不合成回答。

## 诊断输入与存储

OTel 适配器生成工作台轨迹与来源映射。失败引擎按各自契约转换运行时可见消息，成功轨迹由 TRACE-S 读取过程证据。

```text
OTLP JSON / JSONL → GenAI 转换器 → 工作台轨迹与来源映射
  ├─ 业务失败 → 可见任务与消息 → AgentDebugX-S 事件、CHIEF-S 执行历史或 TrajDebug-S Unified
  └─ 业务成功 → 调用与交付证据 → TRACE-S
```

只有 TrajDebug-S 适配器使用 `to_unified` 生成 `messages + metadata`，通过 `data_processing/schema.py::validate_unified` 校验[上游接入契约](https://github.com/THU-KEG/TrajDebug/blob/5b04f98b1995ec758d9aba70940d17bb7d2d169b/data_processing/README_zh.md#L73-L92)，随后按任务选定的提示词语言执行五阶段诊断。

`step` 从 0 连续编号。TrajDebug-S 仅将 assistant 消息作为错误归因候选，tool 使用 `compress_role=compress`。`annotation` 为空，业务结果映射为 `reward` 0/1。未知结果可暂存，须明确结果后才能诊断。

工作台单独保存原始 span 和 `source_refs`。TrajDebug-S 的原生输入不包含这两项，AgentDebugX-S 事件可携带 `source_refs`。完整 JSON 报告保留这些来源，Markdown 包含逐步骤的 span 映射。轨迹摘要处可以下载原始 span 来源包。

## 支持范围

- 支持有完整输入历史的串行文本与工具调用会话。按纳秒时间排序并验证历史连续性；外层 Agent 与内层调用都记录消息时使用叶级调用，保留外层 span。
- 并发模型分支、多个未选定候选、跨会话混合、截断或改写的历史、图片/音视频和不透明消息部分会明确拒绝导入。
- 仅有耗时、token、模型名或外部内容引用的 trace 无法诊断；需要实际消息。应在原采集系统开启内容采集；本项目没有新增业务 SDK、Protobuf 或在线 OTLP 接收端。
- 格式适配不扩展官方算法的并发因果建模能力，也不代表复现论文指标。

字段参考 [GenAI 输入模型](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/model/gen-ai/gen-ai-input-messages.json) 和 [输出模型](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/model/gen-ai/gen-ai-output-messages.json)。约定仍在发展，当前适配器版本为 `otel-evidence-v2`。
