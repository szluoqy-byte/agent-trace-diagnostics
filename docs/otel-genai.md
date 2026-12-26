# OTel GenAI 数据接入

OTel GenAI 轨迹可以和其他[已注册的轨迹格式](trajectory-adapters.md#文件职责与注册校验)混合上传。**OTel 可以先入库，再根据实际采集到的内容决定能否分析。** 并发分支的开始、结束时间只描述调用区间，无法证明某次调用看到了另一条分支的结果。

## 导入与查看

1. 导出 **OTLP JSON**，每个批次包含 `resourceSpans`，其下为 `scopeSpans[].spans[]`。可以上传单个批次对象或批次数组。JSONL 每行必须是完整的 OTLP 批次对象。同一个文件按 `traceId` 合并不同批次，每个 GenAI trace 生成一条轨迹。跨文件不会拼接会话。
2. 在轨迹库导入文件。业务结果可以稍后补充，Span 的 OK / ERROR 状态不会替代业务验收。
3. 在调用列表和调用时序中核对各 span 的输入、输出、父子关系、起止时间及重叠区间。导出原始跨度包可查看原始 span、resource、scope 及其在源文件中的位置。
4. 对已采集模型请求的调用，可在 Playground 选择对应调用调试。系统只带入该调用实际记录的请求，不会把其他分支的消息拼进来。多个输出候选全部保留用于核对。没有请求正文时不会用调用索引补写提示词。

[工作台下载模板](../frontend/public/templates/otel-genai-template.json) 中，根调用 `invoke_agent` 省略 `parentSpanId`。两次模型调用和一次工具调用的 `parentSpanId` 都指向该根调用的 `spanId`。导入后可查看四个 span，串行还原为四条消息。导入本身不会调用模型。

## 采集内容与可用能力

| 采集情况 | 业务失败 | 业务成功 |
|---|---|---|
| 串行调用，输入历史连续且输出候选唯一 | 按诊断等级执行失败归因 | TRACE-S 核对交付、执行效率和异常恢复 |
| 外层和模型重复记录同一问答，符合下方核验条件 | 按一轮还原，保留两处来源 | 从模型原始输出核验交付 |
| 并发模型分支、历史被截断或改写、多个输出候选、输入缺失或为空 | 可查阅调用，阻止依赖单一消息历史的失败归因 | TRACE-S 仅使用可核验的过程证据 |
| 仅有工具、操作名、耗时或 token 等信息 | 可查阅已采集的跨度和属性，无法据此归因 | 可检查已记录的工具异常，缺少证据的维度标为证据不足 |

**非线性轨迹的评估边界**

- 用户任务优先从入口 Agent 的实际输入中提取。没有 Agent 输入跨度时，仅在相关模型快照的最后一条用户请求一致且内容非空时采用。请求有冲突或缺失时不猜测。
- 交付必须来自唯一入口 Agent 的单一、明确输出，且能覆盖相关模型和工具调用。没有明确的交付时不从最晚完成的分支或首个候选中选答案，也不评估工具调用是否冗余。
- 只有具备同一直接父级、时间上先后分离的工具调用，才会成为可能的后续恢复动作。符合条件只代表可以评估，实际是否恢复仍需核对证据。

## 重复采集与输出角色

某些导出器在外层只记录本轮问题，在内层模型调用中记录带历史的完整请求，还会把两处回复都标为 `user`。在轨迹详情的「导入提示」中可查看核对结果及缺少的采集字段。原始 span、角色、时间、父级和 Playground 原始输出报文保持不变。

1. 有父子关系时优先按记录选叶调用。只有一个叶调用时，可沿实际父链核对外层问答。没有父级时，只有孤立的一对重叠调用可以合并。外层未声明操作，内层明确为模型操作，外层时间严格包住内层。两个模型调用、第三个重叠的消息调用、跨作用域或有冲突的身份信息均不合并。
2. 外层请求必须更短、以非空的用户问题结束，且逐条等于内层输入末尾。两处唯一输出必须是相同的非空纯文本消息，允许角色标记不同。回显用户输入、工具结果和工具请求不能用于证明回复。历史中出现过的同一句助手回答仍可在本轮再次出现。
3. 通过核验后，诊断消息将误标的 `user` 回复按 `assistant` 读取。内层模型是主要引用，外层为补充引用。Playground 提供完整的内层请求。缺少角色时，仅明确的模型输出可以补作 `assistant`，工具结果除外。无法确认回复角色时保留原始调用和受限原因，停止串行归因。
4. 诊断目标取首次含用户输入的快照中最后一条用户请求。此前对话保留原顺序供模型理解上下文，并标记为不可归因。后续真实用户轮次分别展示，不提前写进初始任务目标。

## 字段映射

| 来源 | 处理方式 |
|---|---|
| `traceId`、`spanId`、`parentSpanId` | 标识原始调用和父子关系。保留未采集父级的引用。 |
| `startTimeUnixNano`、`endTimeUnixNano` | 原值保留为纳秒时间。执行视图先呈现父调用，独立调用按时间排列。 |
| `events`、`links` | 保留原始事件和链接，事件通过原 span 及事件位置定位。链接不作为父级或对话顺序。 |
| `gen_ai.input.messages` | 串行时按完整快照的位置对照历史前缀，只追加新消息，不按文本全局去重。 |
| `gen_ai.output.messages` | 串行时追加一个 assistant 输出。先核对历史，随后标注 length、content_filter 等异常结束原因。缺失输出时保留真实输入并提示，不合成回答。 |
| `role`、`name` | 支持 system / user / assistant / tool，输出未指定 name 时使用 `gen_ai.agent.name`。 |
| `gen_ai.agent.name`、`gen_ai.agent.id` | 优先识别入口 `invoke_agent`，存在稳定 ID 时可区分同名 Agent。`service.name` 保留为资源属性。 |
| `parts` | 支持 text、tool_call、tool_call_response。保留工具调用 ID、名称、参数和结果，也兼容文本 `content` 及同级 `tool_calls`、`function_call`、`tool_call_id`、`refusal` 和 `structured_output`。 |
| `gen_ai.system_instructions` | 串行时转为 system 消息，并与输入中相同的首条 system 消息合并来源。 |
| `gen_ai.tool.definitions` | 通过 `runtime_inputs` 在该次模型决策步骤提供。同一 Agent 连续使用相同定义时指回首次记录该定义的步骤。 |
| `execute_tool` | 工具结果已出现在后续模型输入中，且 ID、结果和时间均匹配时，才附加唯一的工具 span 引用。TRACE-S 可直接读取采集到的工具入参、返回、HTTP 错误状态和错误类型。 |

## 诊断输入与来源

```text
OTLP JSON / JSONL → 验证协议、按 traceId 合并 → 原始 span、事件、链接与来源
  ├─ 统一执行事实 → 调用与时序、指定调用回放、成功轨迹的 TRACE-S 取证
  ├─ 可还原完整串行历史 → 可见消息与步骤映射 → 三个失败引擎各自的输入适配
  └─ 无法确定单一历史 → 调用索引与受限原因 → 可查看来源，停止失败归因
```

- 串行投影使用 `otel-evidence-v3`。步骤从 0 编号，`step_sources` 连接消息和真实来源。AgentDebugX-S 可携带来源引用，CHIEF-S 消费执行历史，TrajDebug-S 按[上游 Unified 契约](https://github.com/THU-KEG/TrajDebug/blob/5b04f98b1995ec758d9aba70940d17bb7d2d169b/data_processing/README_zh.md#L73-L92)仅将可判定的 assistant 消息作为错误归因候选。旧版串行轨迹重新做失败诊断时，仅当步骤来源序列不变才刷新输入，历史报告不重写。
- 无法安全还原的采集使用 `otel-observed-v1`。每个 GenAI 叶调用生成一条仅用于展示和定位的索引，`source_refs` 指向原始 span 属性。`linear_error` 保存受限原因。索引不参与失败归因、用户消息提取、交付识别或 Playground 请求重建。完整输入和输出仍保留在各自的原始 span 中。

## 校验与支持范围

支持 OTLP AnyValue 的 arrayValue / kvlistValue 结构和用 JSON 字符串编码的消息属性。一个文件最多包含 50 条 GenAI 轨迹，每条最多 20,000 个 span，串行还原后最多 20,000 条消息。

- 同一 trace 的重复 span 若内容、资源和作用域完全一致，只保留一份。相同 ID 指向冲突记录、父子循环、无效时间、非法属性、事件或链接，以及不符合消息协议的内容会阻止导入。即使存在并发分支，也会校验所有采集到的消息。
- 文件需包含带 `gen_ai.*` 属性的 trace。只有时间且没有任何 GenAI 标记的普通 OTLP trace 无法识别为 GenAI。混合文件中无 GenAI 标记的独立 trace 会跳过。
- 图片、音视频和不透明消息部分尚不支持。当前接入为离线文件导入，不提供 Protobuf 或在线 OTLP 接收端。

字段参考 [GenAI 输入模型](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/model/gen-ai/gen-ai-input-messages.json) 和 [输出模型](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/model/gen-ai/gen-ai-output-messages.json)。
