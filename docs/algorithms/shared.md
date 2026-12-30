# 诊断公共层与阶段

工作台的分析链路分为轨迹接入、分析输入、引擎运行、结果核验和工作台综合。各引擎在这条链路中使用各自的输入结构和推理步骤。轨迹诊断按业务结果分流，失败按诊断等级选择根因引擎，成功进入 TRACE-S。[结果质检](inspection.md)是独立任务，只处理尚无业务分析的轨迹，允许业务结果未知。 [系统架构](../architecture.md)

```mermaid
flowchart LR
    Import["注册适配器识别并解析轨迹"] --> Store["Trajectory 与原文映射"] --> Queue["任务快照与分流"]
    Store --> Facts["按需构建 ExecutionTrace"]
    Store --> Scope["独立质检任务核对业务分析"]
    Scope -->|已填写| Skip["跳过并记录原因"]
    Scope -->|未填写| Inspect["按可见步骤检查风险与证据缺口"]
    Inspect --> InspectionReport["对照目标与交付生成业务建议"]
    InspectionReport -->|人工采纳成败与分析| Store
    Facts -.->|映射和可见性核验| Failure
    Facts -.->|调用和观察事件| Success
    Queue --> Failure["失败诊断输入"]
    Queue --> Success["过程评估证据"]
    Failure --> Engines["TrajDebug-S / AgentDebugX-S / CHIEF-S"]
    Success --> Trace["TRACE-S"]
    Engines --> Review["R107 按需核对原文与动作"]
    Review --> Explain["绑定同一步解释与引文"]
    Explain -->|快速和单路| Report["结果核验与报告投影"]
    Explain -->|标准和深度| Select["在本模式成员首选间综合"] --> Report
    Review -->|请求失败或基础报告不齐| Fallback["原单路与轻量综合"] --> Report
    Runtime -.-> Review
    Select -.->|标准双路| Additional["辅助候选只供回查"]
    Trace --> Report
    Report --> Workbench["工作台结论与复核"]
    Runtime["共享模型配置、并发与日志"] -.-> Engines
    Runtime -.-> Trace
    Runtime -.->|有可用执行正文| Inspect
    Runtime -.->|有依据且需要补写| Explain
    Additional -.-> Workbench
```

## 阅读阶段标记

这些标记以各引擎的固定上游源码或论文为参照，描述工作台当前实现。

| 标记 | 含义 |
| --- | --- |
| **沿用** | 使用上游实现或论文定义的判断流程。 |
| **改造** | 调整已有阶段的输入、提示词、判断或输出契约，阶段职责继续对应上游。 |
| **新增** | 服务侧引入可独立定位的处理步骤。标明它在引擎阶段内、阶段间或报告层，以及是否会调用模型。 |
| **接入范围** | 从上游已有能力中选择工作台运行的路径。 |

## 1. 轨迹接入与来源映射

**适用范围为四个引擎。** DeepAgent、OTel GenAI、Langfuse、GDEClaw 和两种 AMS 来源导入统一的轨迹模型，并保存原始 span 或会话事件。轨迹模型保留诊断步骤号、采集来源及可用的 Agent 和父子关系。调用视图服务于时序展示和过程评估。需要回查证据时，步骤号与调用编号通过来源映射关联。 [接入契约](../../backend/tracelens/trajectories/ingest.py) · [轨迹模型](../../backend/tracelens/trajectories/models.py) · [调用视图](../../backend/tracelens/trajectories/execution_view.py)

**新增 · 执行事实与步骤映射，覆盖四个引擎。** [统一执行模型](../trajectory-dsl.md)在来源读取时构建，不额外调用模型。Span、Event 与原生 Link 描述执行关系，步骤引用单独关联原始记录和字段。DeepAgent 的后续工具观察保留声明与观察两处来源，GDEClaw 的事件保留序号和记录位置。失败引擎沿用可验证的消息投影，来源适配器为原生引擎提供必要的关系和证据地址。成功评估读取调用事实，不需要先构造失败诊断输入。

**新增 · 失败诊断可用性检查，适用三个失败引擎。** 在任务入队及失败引擎转换前检查业务快照和串行历史。无法可靠还原的 OTel 和 Langfuse 调用可入库、核对和按次调试，调用索引不能进入归因提示词。已知业务成功时走过程证据路径。检查本身无模型请求。[队列回归](../../backend/tests/test_enqueue_eligibility.py) · [引擎边界](../../backend/tests/test_diagnosis_boundaries.py)

**来源能力注册，覆盖 TrajDebug-S、AgentDebugX-S、CHIEF-S 和 TRACE-S。** 每个格式在[一个脚本](../../backend/tracelens/trajectories/adapters/)中声明识别、转换和读取能力。启动时[注册表](../../backend/tracelens/trajectories/registry.py)校验声明。文件解码后、任务分流前，导入按内容选择适配器。分析时按已存格式 ID 读取。三个失败引擎在转换各自输入前共用一次 `prepare_failure` 投影，`diagnosis_sources` 提供与步骤对应的来源事实。TRACE-S 使用 `quality` 读取交付及工具证据，`quality_profile` 标识取证版本。注册与分派均不调用模型。验证时比对消息正文、步骤号、父步骤、原文位置及过程证据，保持现有投影语义。[接入契约](../trajectory-adapters.md) · [单文件扩展验证](../../backend/tests/test_adapter_registry.py)

**GDEClaw 归档读取。** ZIP 原样保存，索引记录事件位置与引用。失败诊断、TRACE-S 和 Playground 使用同一个归档读取器，按各自用途读取需要的正文。消息中的 `_trajectory_block_ref` 可从归档还原为原位的内容块，并沿用引用唯一匹配、大小限制和缺失标记。四个引擎精简已识别采集封装中的性能字段，并共享工具报文的去重规则。耗时、首 Token 时间、速率、请求次数和 Token 用量可从步骤按需查看。工具业务入参和返回值中的同名字段仍可举证。执行状态、退出码和调用先后关系用于归因及恢复核验。 [归档读取](../../backend/tracelens/trajectories/gdeclaw/reader.py) · [消息块展开](../../backend/tracelens/trajectories/gdeclaw/blobs.py) · [性能指标](../../backend/tracelens/trajectories/gdeclaw/performance.py) · [工具证据归并](../../backend/tracelens/trajectories/gdeclaw/events.py)

**新增 · Langfuse 观测映射，覆盖四个引擎。** [适配器](../../backend/tracelens/trajectories/adapters/langfuse_adapter.py)在导入后、任务分流前按轨迹关联观测，无模型调用。调用详情保留采集时间和父子关系，评估器及其子调用不进入引擎输入。三个失败引擎只接收能还原串行历史的消息。并行模型调用、未选定的多个候选和缺少有效正文时保留回查能力。TRACE-S 另从实际工具调用和交付提取证据。业务结果由使用者标注。[四路输入验证](../../backend/tests/test_langfuse.py)

**新增 · AMS 消息与工具映射，覆盖四个引擎。** 在适配器识别导出结构后、任务分流前执行，无模型请求。三个失败引擎读同一份消息，AgentDebugX-S 和 CHIEF-S 另取父步骤及角色等事实。TRACE-S 按工具的真实入参与返回核验执行效率和异常恢复，保留非零退出码。未采集返回正文或已标截断的调用不作为完整效率证据。最终文本取最后一次助手回复，并沿用交付校验。两类格式都不把历史推理、重复的工具输出、Token 统计或节点控制字段追加到诊断正文。[消息转换与证据读取](../../backend/tracelens/trajectories/protocols/ams.py) · [接入回归](../../backend/tests/test_ams.py) · [四引擎输入验证](../../backend/tests/test_ams_integration.py)

### 各来源的诊断正文

**改造 · 三个失败引擎共用。** [统一消息入口](../../backend/tracelens/diagnosis/input.py)按首次可见步骤索引运行时输入，保持原始消息顺序。[聊天字段提取](../../backend/tracelens/trajectories/diagnostic_content.py)支持 DeepAgent 和 OTel 的工具请求、结果关联 ID、拒答、结构化输出。原文与用于诊断的正文分开保存。以下处理均在模型阶段前完成，不增加模型请求。

| 来源 | 送入统一消息前的处理 |
| --- | --- |
| Langfuse | 按请求快照补充首次可见的上下文，保留实际完成的模型调用和工具返回。相同的根调用答复与模型回复只记一次，主引用指向模型调用。按调用 ID 区分内容相同的工具返回。请求历史中的工具消息只补上下文。 |
| AMS_NOCCowork | 独立保留系统上下文、用户消息、助手文本和工具请求。并行工具按返回时间写入结果步骤，引用对应工具块。 |
| AMS_TroubleshootingAgent | 按会话关联同一工作流内的节点快照，从 `inputs.message` 补回缺失的用户消息。问答恢复沿用原工具结果，避免重复计算用户轮次。 |
| DeepAgent v3 | 按已完成的相邻请求比较有序前缀，保留策略切换和上下文改写。本轮选用工具的参数约束随请求提供。空的普通基础设施记录缩短为带身份和关系的摘要。 |
| GDEClaw v7 | 按工具生命周期关联步骤，仅复用同一 trace 内、同 ID、同名且完整呈现的相同入参。模型响应保留嵌套拒答、结束标志及不同结果。 |
| [OTel v3](../../backend/tracelens/trajectories/adapters/otel_genai_adapter.py) | 以首个含用户请求的快照中最后一条用户消息为目标，之前的对话保留为上下文。先验证串行快照，再标记异常结束。工具定义连续相同时指回之前的决策步骤。按首次可见位置核对普通消息和 parts 中的工具反馈。 |

**新增 · OTel 重复采集核验，适用四个引擎。** 在协议校验后、串行历史判定前，[接入层](../../backend/tracelens/trajectories/adapters/otel_genai_adapter.py)核对调用范围、请求后缀和唯一回复。满足[核验条件](../otel-genai.md#重复采集与输出角色)时，模型输出与外层记录映射到同一步，误标的回复仅在读取时修正角色。三路失败诊断复用该消息，TRACE-S 按主来源核对交付。没有可靠依据的冲突仍走受限路径。此步骤不调用模型。[导入与四引擎回归](../../backend/tests/test_otel_projection.py)

[历史输入刷新](../../backend/tracelens/diagnosis/orchestrator.py)在重新运行时核对 DeepAgent 与 OTel 的步骤来源序列。TRACE-S 从原始调用单独提取证据。详见[离线对照与验证边界](../diagnostic-content-review.md)。

### DeepAgent 证据处理

**新增于文件解码之后、引擎输入转换之前，不调用模型。** [DeepAgent 适配器](../../backend/tracelens/trajectories/adapters/deepagent_adapter.py) 从独立导出文件的 `result.spans` 读取原文。工作台保留原始输入输出，Playground 从选中的模型请求还原报文。展示编号遵循父级与开始时间，诊断步骤按完成次序生成，通过 span ID 关联。缺失父节点时不按时间猜父子关系。

- **三路失败诊断**保留每个唯一 span。区分审批、传输、模型请求和工具执行，补入仅在属性中出现的异常、结束原因、工具清单及关键请求配置的变化。明确标识子 Agent。已完成且同一 Agent、同一用途的相同消息重试引用先前 span，同一父级的相同策略参数也可引用。保留每次结果和异常。附件取名称及类型，网关计时、采集端地址、鉴权头和附件令牌不进入这些摘要。旧数据在重新分析时按原文重建，仅当步骤来源序列完全一致时使用并保存本次输入快照。
- **TRACE-S 与工作台**通过[工具证据关联](../../backend/tracelens/trajectories/deepagent_observations.py)核对同一 Agent 步骤上下文中的模型发起、后续请求里的工具声明和工具消息。要求调用 ID、函数、参数匹配，发起输出早于或等于观察请求开始。排除历史孤立消息、相互冲突的结果、空返回和重复历史。该 Agent 已有独立工具 span 时优先使用独立记录。关联结果锚定实际观察到返回的调用，不创建额外步骤或估算工具耗时。

[真实样本复核与验证边界](../deepagent-evidence-review.md)记录四路输入的差异与回放核对结果。

## 2. 任务分流与分析输入

1. **任务配置与分流。** 队列读取任务保存的模型连接、提示词语言和运行参数。任务在首次启动时固定业务结果与验收说明，任务内重试和重新分析沿用这份输入。轨迹库中修改的业务结果用于后续新任务。业务失败时 Fast 运行 AgentDebugX-S，Standard 加入 CHIEF-S，Deep 再加入 TrajDebug-S。业务成功时运行 TRACE-S。 [队列](../../backend/tracelens/workflows/queue.py) · [任务存储](../../backend/tracelens/storage/tasks.py) · [执行快照](../../backend/tracelens/model_runtime/execution.py) · [引擎编排](../../backend/tracelens/diagnosis/orchestrator.py)
2. **新增 · GDEClaw 失败证据投影。** ZIP 和已入库的历史 JSONL 在三个失败引擎启动前使用 `gdeclaw-evidence-v7`，无模型调用。按事件类型筛选字段，归档展开后再次筛选正文。重复上下文按连续位置合并为来源引用，保留新增正文和发生的上下文变更。同一次工具调用可回指已完整纳入的相同报文。同一步只显示一次相同的工具入参或出参副本，标题已展示的操作名无需再写入正文。无异常的空操作使用简短记录。新增的快照差分在归档展开后、引擎适配前执行，逐块核对同一轨迹内的助手消息前缀。新用户消息、真实压缩或缺失引用会中断前缀复用。系统指令和模型设置一致时，复用前次位置并记录当前消息顺序。已裁剪的来源标明节选。超过 32 步时按事件类型分配正文预算，对首个模型请求、异常调用的配对入参及收尾阶段加权。沿用原步骤号、证据字段和缺失标记。报告保存本次诊断输入的快照。Playground 通过原始调用索引和归档还原已采集报文。 [来源投影](../../backend/tracelens/trajectories/gdeclaw/projection.py) · [报告回查](../../backend/tracelens/trajectories/snapshots.py)
3. **改造 · 失败引擎公共输入。** 来源投影在多路分发前准备一次，检查步骤号与来源位置。各引擎使用 [`diagnosis_input`](../../backend/tracelens/diagnosis/input.py) 读取可见任务和消息。第 0 步可见的运行时输入放到任务上下文，其余只在首次可见步骤追加。AgentDebugX-S 和 CHIEF-S 结合可选的[来源事实](../../backend/tracelens/trajectories/diagnosis_sources.py)分别生成事件流和执行历史。仅 [TrajDebug-S 适配器](../../backend/tracelens/diagnosis/engines/trajdebug/input.py)生成和校验 Unified。旧 `to_unified` 导入路径保留兼容转发。无额外模型调用。
4. **新增 · 事后验收上下文。** 失败轨迹的 `outcome_deviation` 是用户填写或采纳的验收观察，最多 5,000 字符，与任务描述和运行时输入分别保存。轨迹内容去重忽略说明。三个失败引擎在诊断提示词里使用所选语言的独立段落，说明用于确定待解释的偏差，步骤与原文引用仍按执行记录核验。报告与复核引用分析请求中的业务结果和说明。留空时保留原请求和诊断路径。此步骤复用已有模型请求。 [公共上下文](../../backend/tracelens/diagnosis/acceptance.py) · [报告编排](../../backend/tracelens/diagnosis/orchestrator.py)
5. **改造 · 过程评估输入。** 成功分支通过 [`QualitySource`](../../backend/tracelens/trajectories/quality_evidence.py) 读取调用、归属、最终交付和工具结果。来源层解析原生报文，TRACE-S 负责候选选择、预算、分批评估和引用核验。GDEClaw ZIP 先按索引选取候选，再读取所需正文。读取本身不调用模型。[TRACE-S 引擎流程](trace-s.md#原始阶段与服务侧改动)
6. **新增 · 独立质检输入。** 结果质检与三个失败引擎共用[串行投影与来源映射](../../backend/tracelens/trajectories/registry.py)。[质检入口](../../backend/tracelens/diagnosis/inspection/runner.py)先检查失败偏差分析 `outcome_deviation` 和其他业务结果分析 `business_analysis`，任一有内容均跳过。其余轨迹按[质检证据预算](inspection.md#证据范围)选择原文，保留运行时输入的首次可见位置。业务判定与执行正文分别提供。无法可靠还原历史或缺少可用动作时返回证据不足，无模型请求。只有结果质检在初次选取后按答复词项补选[长回执中段](inspection.md#长回执补选)。GDEClaw 的 [projected_tool_results](../../backend/tracelens/trajectories/gdeclaw/projection.py) 复用归档读取、白名单和结果归一化，仅返回指定步骤的工具结果字段。该步骤不调用模型，三个失败引擎和 TRACE-S 的输入保持不变。
7. **业务建议转入诊断。** [核验和采纳](../../backend/tracelens/storage/inspections.py)位于独立质检之后、诊断任务创建之前。新建任务时校验所选记录仍与采纳时一致。失败分析沿用 TrajDebug-S、AgentDebugX-S、CHIEF-S 和综合分析已有的 `outcome_deviation` 通道，成功说明留在业务记录和任务快照中，不进入 TRACE-S 的模型输入。四个引擎的判定阶段、证据池和提示词保持不变。只有用户启动诊断后才调度相应引擎。

## 3. 引擎运行

**改造 · 模型传输参数。** CHIEF-S、TRACE-S、综合分析、结果质检和改进建议使用[异步模型客户端](../../backend/tracelens/model_runtime/chat.py)。[TrajDebug-S](../../backend/tracelens/diagnosis/engines/trajdebug/transport.py) 和 [AgentDebugX-S](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py) 在独立进程中接入同一规则。连接测试、Playground 和以上调用方在合并参数后[按连接设置响应方式](../../backend/tracelens/model_runtime/request_parameters.py)。任务启动时固定该选择，限流重发、输出纠正和 JSON 模式回退沿用原值。旧配置、旧快照默认非流式。

仅在选择流式时，[SSE 适配器](../../backend/tracelens/model_runtime/streaming.py)在 HTTP 请求发出后、各阶段解析回复前逐块读取数据，按候选项及工具调用序号合并正文和函数参数，保留拒答、结束原因及服务端用量。收到 `[DONE]` 或所有候选项均有结束原因且连接正常结束时提交完整回复。错误事件、无效分片或提前中断按失败处理。适配本身不增加调用，不改变提示词和算法投影。[连接与回放验证](../../backend/tests/test_model_streaming.py) · [四引擎与综合分析限流验证](../../backend/tests/test_model_rate_limit.py) · [改进建议回退验证](../../backend/tests/test_task_improvements.py)

四个引擎、综合分析、结果质检和改进建议通过[共用 HTTP 客户端配置](../../backend/tracelens/model_runtime/http.py)统一模型 HTTPS 证书校验。TrajDebug-S 在接入流式和并发控制前为上游 SDK 配置传输客户端，[离线评测](../../backend/tracelens/evaluation/model.py)复用同一入口。该配置不增加模型调用，不改变阶段输入和结果投影。[自签名 HTTPS 回归](../../backend/tests/test_model_https.py)

四个引擎共用任务的模型配置、语言选项和模型并发额度。各引擎按阶段生成自己的提示词，并使用运行器接入自定义 Header、JSON 请求参数和日志。运行日志关联任务、引擎、阶段和 HTTP 尝试，可核对请求字节数、耗时、状态码及服务端用量。 [并发控制](../../backend/tracelens/model_runtime/concurrency.py) · [请求日志](../../backend/tracelens/model_runtime/request_log.py) · [运行日志排查](../operational-logging.md)

**新增 · 临时限流等待。** 四个引擎、跨引擎综合、结果质检和任务改进建议共享模型请求层的等待与重发。识别 HTTP 429 和网关 `TM.00000007`，依次参考服务端 `Retry-After`、`Retry-After-MS`、报文中的窗口长度，缺省等 60 秒。返回明确的额度或余额不足时沿用错误处理。等待时间按请求地址和认证信息的摘要隔离，等待期间释放模型并发槽。限流恢复后重发当前请求，已完成的阶段继续保留。临时限流最多重发 5 次，等待与普通网络重试分开计数。单次推理累计排队、冷却及退避最多 900 秒。Playground 与连接测试直接展示接口返回。 [限流识别与状态](../../backend/tracelens/model_runtime/rate_limit.py) · [限流回归](../../backend/tests/test_model_rate_limit.py)

**改造 · 网络异常与进度。** TrajDebug-S、AgentDebugX-S、CHIEF-S、TRACE-S、综合分析、结果质检、共性挖掘与改进建议均在 HTTP 发送前接入[请求策略](../../backend/tracelens/model_runtime/retry.py)。工作台关闭 SDK 层和 AgentDebugX 客户端的重复网络重试。遇到可恢复的传输异常、无效回复外层结构、408、409、425 或 5xx 时，在任务配置的次数内重新发送。异步请求覆盖完整响应时间，同步引擎在 HTTP 读写超时之外还检查每个分块的截止时间。请求和队列的进展检测分别工作，持续返回心跳不算一轮推理完成。[故障注入](../../backend/tests/test_model_resilience.py)核对实际请求数、正文不变、并发释放及同步和异步断流超时。

**改造 · 长度错误。** [长度识别](../../backend/tracelens/model_runtime/errors.py)区分 413、明确的 400/422 长度错误和普通请求错误。三个失败引擎及旧模式综合可降低输出预留后保留原消息重发。R107 的补查请求遇到截断会停止核对，回退的轻量综合遇到解释截断只保留步骤，旧模式对标为截断的内容执行既有的纠正流程，即使前缀恰好是合法 JSON 也不直接采用。质检与 TRACE-S 分别重建证据包和拆分候选。共性挖掘沿用独立的分段策略。只有通过原阶段核验的结果才能参与后续处理。[工作流回归](../../backend/tests/test_workflow_resilience.py) · [恢复边界](../task-reliability.md)

**每次诊断独立执行。** [编排入口](../../backend/tracelens/diagnosis/orchestrator.py)对 AgentDebugX-S、CHIEF-S、TRACE-S 直接调用当前引擎。[TrajDebug-S 隔离进程](../../backend/tracelens/diagnosis/engines/trajdebug/worker.py)通过空实现禁用上游阶段读写。新任务、任务重跑、单条重新分析与故障重试都按当前实现运行，模型请求仍遵守各阶段原有触发条件。原始采集指纹只用于入库去重。历史报告仍可查看，旧缓存文件不再读取。

[R107 核对](../../backend/tracelens/diagnosis/root_runtime.py)仅在单条诊断内合并阶段和请求体完全相同的调用，每次诊断独立统计请求用量。结果质检继续按轨迹保留报告，重试只处理失败项并重新检查当前业务分析。完整分析按业务输入核验已复核的结论。人工确认、修正和驳回仍有效时保留决定，自动结论重新分析。

[任务终止](../../backend/tracelens/workflows/queue.py)中断本轮等待和并行分支，TrajDebug-S 和 AgentDebugX-S 回收各自的隔离进程。终止后的状态保护与已完成报告的保留规则见[长任务处理](../task-reliability.md#主动终止任务)。[重复诊断测试](../../backend/tests/test_engine_cache.py) · [五阶段验证](../../backend/tests/test_trajdebug.py) · [核对用量测试](../../backend/tests/test_root_baseline.py)

## 4. 结果核验与报告投影

- **共有步骤号与引用定位。** 三个失败引擎共用引文定位工具，以本次诊断输入核对文本和字符范围。有字段映射时，可进一步回查 GDEClaw 原始报文位置。各引擎根据自身产物追加证据判定，例如 TrajDebug-S 的压缩视图匹配或 CHIEF-S 的候选引文补定位。 [引文定位](../../backend/tracelens/diagnosis/evidence.py)
- **报告详情，覆盖 TrajDebug-S、AgentDebugX-S、CHIEF-S。** 在结果保存后，[分析详情](../../frontend/src/features/diagnosis/Inspector.tsx)按当前引擎读取主报告或对应的 `engine_runs` 子报告。单路直接打开详情，多路先展示综合结论。各路以服务已校验的归因步骤为准。模型给出的步骤链接只定位消息，已匹配引文复用[引用组件](../../frontend/src/features/traces/Citation.tsx)核对来源。人工修改归因或驳回后，原判断及关联实例与复核结论分开展示。
- **原始报告。** [预览](../../frontend/src/features/diagnosis/RawReport.tsx)与[下载](../../backend/tracelens/api/diagnoses.py)使用保存的 `official_output`。AgentDebugX-S 同时包含独立检测结果。预览可选择报告片段，下载始终返回完整引擎报告。TrajDebug-S 保留原阶段文件接口。三路均不重新请求模型，不改写报告和综合选步。[详情回归](../../frontend/src/features/diagnosis/EngineReport.test.tsx) · [下载回归](../../backend/tests/test_trajdebug_api.py)
- **TRACE-S 调用证据。** 过程评估通过证据 ID 核对工具调用和交付来源，返回原始调用 ID 及可用的步骤号。 [过程评估校验](../../backend/tracelens/diagnosis/engines/trace/runner.py)
- **结果质检引文。** 复用调用视图中的父子与时间信息。只在[本轮片段表](../../backend/tracelens/diagnosis/inspection/fragments.py)内按编号回查原始字符区间，按来源字段区分规则与请求、历史输入、当前输出和工具回执。生成候选和送达分别核实。仅质检在[协议校验](../../backend/tracelens/diagnosis/inspection/protocol.py)中将模型选中的断言定位到当前助手答复内的连续原文，沿用同一字段坐标。工具参数和输入中的回显不充当助手原话。独立质检复查时可以并列展示同一检查项引用的答复与回执，沿用原片段编号。仅独立质检会在已有风险时补查未引用的空回执与后续断言，复用证据复查时的片段表，不增加其他引擎调用。质检在没有触发该补查时，还可按[追问影响核验](inspection.md#提示词与判定)的条件核对同一答复中的澄清和争议，沿用初检片段及原模型。这两种补充核对互斥。与三个失败引擎共用[原文字段定位](../../backend/tracelens/diagnosis/evidence.py)和[本轮输入快照](../../backend/tracelens/trajectories/snapshots.py)。质检不参与跨引擎综合，结论与[人工复核](../../backend/tracelens/storage/inspections.py)均独立保存。[质检验证口径](inspection.md#验证口径)

## 5. 工作台综合与复核

### 工作台根因定位 R107

独立诊断和完整分析走同一[诊断入口](../../backend/tracelens/diagnosis/orchestrator.py)。失败引擎返回后、归因核验和报告保存前执行“核对根因与原文”。Fast 对应 AgentDebugX-S，标准双路增加 CHIEF-S，深度三路再增加 TrajDebug-S。三个单引擎入口各用本路证据。成功轨迹和旧组合 `dual`、`dual_chief` 沿用原流程。

[生产选步](../../backend/tracelens/diagnosis/root_baseline.py)只接收本次运行的原始输出和同一份报告投影。各路按配置的语言运行一次，不要求另跑英文基线、从失败目录恢复报告或在线训练。[固定系数](../../backend/tracelens/diagnosis/root_weights.py)来自训练集 R50 的 decisive 配置。回放与工作台共用推理函数，工作台不加载实验文件。

| 插入位置 | 核对内容与请求上限 |
| --- | --- |
| 基础报告齐备后 | [扫描与定点核验](../../backend/tracelens/evaluation/event_review.py)在超过 40 步时扫描一次。未覆盖的高风险写入或工具汇总可另查一次。长轨迹有修改或转交时再作一次[动作对照](../../backend/tracelens/evaluation/action_contrast.py)。 |
| 本路候选形成时 | [前序判断](../../backend/tracelens/evaluation/step_selection.py)按多次写入、工具答复和归因分歧为 TrajDebug-S 选择零至两次复查。另两路从现有产物读取。各路均只读取自己的候选历史。 |
| R50 排序、R61 动作归属、R107 责任动作 | AgentDebugX-S、CHIEF-S 的首选存在有效分歧且缺少直接证据时，按[复查条件](../../backend/tracelens/evaluation/causal_selection.py)共用一次独立原文分析。无写入、无已识别工具汇总的长轨迹或满足短轨迹委托查询条件时，共用至多一次[时间线核验](../../backend/tracelens/evaluation/chain_recall.py)，最多 144 条事件、26,000 字符原文。每路最多保留 6 个候选。 |
| 单路定步后 | 只复用该步的分析和核实过的引文。缺少解释或满足原文补查条件时，每个不同的最终步骤最多补查一次。此阶段无权改动位置。 |
| 组合和保存 | [本地组合](../../backend/tracelens/evaluation/action_owner.py)检查成功回执、已核实的操作与本模式已有选择。只在成员首选间取舍。双路保留展示用的上游辅助候选。无额外裁决请求。 |

[运行与投影](../../backend/tracelens/diagnosis/root_runtime.py)保留 `official_output`，用 `root_selection` 保存原步骤、候选、改选路径和解释来源。步骤改变时移除原类别、实例关联、旧解释和修复建议，重新定位原文与字段范围。观察和输出有相同文字时，动作引文指向输出。综合沿用 `lightweight_v1` 的固定结果读取协议，新增 `selection_policy=r107`。禁止把补查后的一致当成原有独立一致自动免复核。只有位置时须补充人工结论才能确认或作为诊断材料参与共性挖掘。

原始引擎不齐时直接沿用原处理。补查传输或结构错误时停止新增核对，整条回到原报告。主报告的 `root_review` 记录结果、失败阶段、耗时及用量。单路或回退计入主引擎，正常组合计入综合用量，只累计一次。见[生产基线评测](../root-step-production.md)和[回归用例](../../backend/tests/test_root_baseline.py)。

#### 执行事件与归责边界

适用于 TrajDebug-S、AgentDebugX-S 和 CHIEF-S。部分采集器在助手还没生成回复时就记录了调用中断。角色为 `tool` 的消息里既有普通回执，也有能独立核对的执行事件。工作台在引擎完成后用[临时视图](../../backend/tracelens/diagnosis/root_input.py)复用质检的[步骤映射](../../backend/tracelens/diagnosis/inspection/layout.py)，保留原文、步号和父子调用关系。此处只读结构信息，不读取质检结论。三个引擎的原始请求、报告和历史任务均保持原样。

| 位置 | 证据规则 |
| --- | --- |
| 候选、核对和轻量回退 | 统一使用[步骤资格](../../backend/tracelens/diagnosis/input.py)。助手动作默认可选，显式排除的动作不可选。只有明确标为 `judgable=true` 的工具事件才可能入选。系统、用户、空正文、仅供观察的记录及标明为辅助的调用均不能成为首选。越界、布尔和非整数步号无效。 |
| 输入与动作分离 | 对有字段边界的调用，输入中的历史、系统提示和工具定义只提供背景。模型核对与[原文定位](../../backend/tracelens/diagnosis/root_runtime.py)共用本次输出或终止状态所在的范围。工具事件不参与助手写入、回复、委派和相邻回执前移等判断。 |
| 本路定步 | 原有[扫描](../../backend/tracelens/evaluation/event_review.py)可看到执行异常和调用关系。只有本路选中工具请求、没有写入候选、核验结果仅有一项且为高置信度的双引文执行异常，才可能在本路候选中改选后续执行。还要求异常所在调用包含该请求，或核验旁证直接指向该请求。互相竞争的原因保留原有排序。 |
| 本地综合与保存 | 当至少一个成员首选为有解释和本步引文的执行异常，[组合](../../backend/tracelens/diagnosis/root_baseline.py)只在有解释和引文的成员首选之间沿用 R107 规则。不会仅凭状态码改选。执行事件或已划分输入边界的步骤缺少本步原文时，仅保留位置，不作为已解释根因进入共性分析。 |

以上规则沿用原有模型阶段和触发上限。候选恢复后，原本跳过的时间线核验或缺引文补查可能触发。未定位时区分引擎未完成、没有可选事件和未给出有效定位。读取历史结论时不重新选步。见[业务轨迹回放](../root-step-execution-review.md)与[回归用例](../../backend/tests/test_execution_roots.py)。

### 默认轻量综合

**回退与历史兼容。** R107 未启用、基础报告不齐或补查失败时，标准和深度模式调用 [lightweight.synthesize](../../backend/tracelens/diagnosis/lightweight.py)。仅处理失败轨迹。Standard 读取 AgentDebugX-S 和 CHIEF-S，Deep 增加 TrajDebug-S。Fast、单引擎、成功轨迹 TRACE-S 均不经过综合。

1. **固定位置。** [grounded.select](../../backend/tracelens/diagnosis/grounded.py)按明确的模式读取已完成报告。[choices](../../backend/tracelens/diagnosis/arbitration.py)只接受有正文、可归因、索引有效的助手步骤。[evidence_step](../../backend/tracelens/diagnosis/compact.py)以 CHIEF-S 和 TrajDebug-S 较早的有效首选为基准，无此首选时取现有首选。前序首选须有持续错误或同一份 CHIEF-S 内不低于基准的有效影响分。首选外的位置须同时得到活跃终局错误和来源关联的支持。三路在此定步，即使只剩两份报告也不切换到双路。双路额外沿用[终局错误的来源核对](#双路分歧与按证据补写实验)。只剩一个有效首选时标明来源。双路没有有效候选或三路不足两份报告时不强行归因。
2. **列出双路辅助候选。** [upstream.shortlist](../../backend/tracelens/diagnosis/upstream.py)在两路首选均有效时，按[上游候选条件](#上游候选与解释验证实验)找出最多两处更早的疑点，保存步骤和结构化关联。它们不参与改选、置信度、免复核和下游归组，也不会触发独立请求。自动前移的两个实验入口仍只供离线对照。
3. **复用同一步解释。** [guarded.prepare_fixed](../../backend/tracelens/diagnosis/guarded.py)用 [explanation.collect](../../backend/tracelens/diagnosis/explanation.py)收集实际所选步骤的原生摘要、活跃错误、检测发现、数据依赖及对应原文。优先保留附带另一事件引文的同一步结论。[引文恢复](../../backend/tracelens/diagnosis/corroboration.py)只在原字段内补全临近的唯一短语，或在同一步按跨引擎共有的具体细节找回原文，并检查摘要的明确引用。禁止跨步拼接原因，压缩片段不能充当原文。
4. **按需补写。** 无法复用时，[supported.prepare_request](../../backend/tracelens/diagnosis/supported.py)检查本步是否有数据问题、活跃错误、摘要和引文组合或两份不同摘要，还须有独立依据。仅对此类轨迹发送一次逻辑请求，沿用模型连接的传输重试。中英文提示只允许解释所选步骤，至多取三个目标窗口、两个任务窗口和五个关联事件窗口。模型必须同时指向该步动作和另一事件或任务要求。事后验收说明只作背景。放弃、编号越界、截断或请求失败都不改变选步。用量分开记录逻辑调用和实际请求，本地复用两者均为零。
5. **保存与回查。** `synthesis.strategy=lightweight_v1` 随新报告保存。[resolve_synthesis](../../backend/tracelens/diagnosis/synthesis.py)读取已保存的步骤并检查范围，不按历史规则重新排序。越界时同时撤下对应解释与引文。仅从选中同一步的引擎读取类别。复用时显示来源，补写时区分执行原文和任务要求。详见[工作台回归](../../backend/tests/test_lightweight.py)与[接入验证](../algorithm-optimization-log.md#标准双路与深度三路默认使用轻量综合2026-12-29)。

### 历史综合与兼容模式

以下规则用于未带策略标识的旧报告。旧任务的 `dual` 和 `dual_chief` 仍按原组合调用旧综合。已完成的历史结果不会因读取而发起模型请求，也不会写回新策略。

**新增 · 跨引擎综合。** 失败诊断至少有两路引擎完成时，工作台将这些引擎的结论和证据交给综合模型。一致时采用共同步骤，有不同候选时优先核对最早的有效步骤，满足下述条件才能移到后续步骤。综合未完成时仍可使用已完成引擎的有效候选。各引擎原生报告独立保留。 [综合编排](../../backend/tracelens/diagnosis/orchestrator.py) · [综合规则](../../backend/tracelens/diagnosis/synthesis.py)

**分歧候选的因果核对，覆盖 AgentDebugX-S、CHIEF-S 和 TrajDebug-S 的多路组合。** 在各路完成后、报告保存前，只有存在至少两个不同的有效候选步骤时才加入因果核对。部分引擎失败时也按实际可用步骤判断。复用原有的综合请求和格式重试上限，不增加独立裁决阶段。

- [综合输入与中英文提示词](../../backend/tracelens/diagnosis/synthesis.py)按时间列出不同的候选及对应原文编号。长消息开头可能只有背景信息，`collect_candidates` 为每个不同候选至多补一段 400 字符的末尾原文。末尾节选只作上下文，不能替代候选引文。
- `CAUSAL_RULES` 要求核对当时可见的约束、错误第一次进入任务的位置、是否已修复，以及修正早期决定后后续错误是否仍会独立发生。模型在 `recommendation.evidence_ids` 中引用推荐步骤，另用可选的 `consequence_ids` 引用只传播其错误的后续候选。后续独立错误仍有资格胜出。
- `ground_answer` 核验两端的候选原文、发生顺序与推荐步骤的根因解释，保存通过校验的 `model_recommendation.consequence_steps` 和对应引文。传播标记只供复查，不据此删除候选。

**改造 · 优先定位较早的候选。** 双路和三路在同一次综合请求中给出每个候选的依据，工作台在选择最终解释前调用[时序核验](../../backend/tracelens/diagnosis/chronology.py)。不以引擎数量决定哪个错误先发生。

1. 对范围有效的候选步骤去重并排序，保留最早一步。仅当模型推荐后续步骤、引用该步高支持引擎的原文且给出能回查到该步的根因链时，才检查改选条件。
2. `recommendation.exceptions` 必须为每个更早的不同步骤提供一次候选引文、类型和理由。允许错误影响已消除（`repaired`，还须引用该步之后实际修复的原文）、行为与本次偏差无关（`unrelated`）、即使纠正之前的行为也会产生独立错误（`independent`）。若早期候选仍有高支持、引文失配、重复或漏项，保留最早一步。引用校验能确定出处，无法独立验证理由的语义。
3. 新结构化报告保存服务端核验过的 `chronology`。同一步内按证据支持、主引擎和引擎名选择展示来源。列表、详情、复核、导出及下游读取通过 `project_synthesis` 复用选步。详情的引擎对照和导出说明改选依据。模型未提供所选步骤的可核验根因时只保留现象。其他步骤的高支持不能让所选步骤免复核。
4. 没有 `chronology` 的历史报告和旧式纯摘要回复沿用按支持等级排序、平票时依次参考原文推荐、主引擎和较早步骤的规则。人工复核优先。验证覆盖[时序与例外](../../backend/tests/test_chronology.py)、[历史选步](../../backend/tests/test_diagnosis_engines.py)及[详情与修复跳转](../../frontend/src/features/diagnosis/Inspector.test.tsx)。

**改造 · 面向用户的根因与因果链，覆盖 AgentDebugX-S、CHIEF-S 和 TrajDebug-S 的多路组合。** 在各路完成后、报告保存前复用上述综合请求。中英文提示词都要求简述问题现象，按不同候选步骤分别给出根因、问题类型、涉及模块和最多四个关键事件。无依据的候选可留空。引擎支持等级和推荐理由单独用于选步与对照。沿用格式错误时最多重试一次的规则。

- [证据与解释核验](../../backend/tracelens/diagnosis/synthesis.py)由 `collect_candidates` 收集候选原文、相邻消息、最近的用户指令、过程证据与最终输出节选。消息角色和名称帮助识别执行者。[事后验收说明](../../backend/tracelens/diagnosis/acceptance.py)独立传入，不分配执行证据 ID。
- `ground_answer` 在选步后调用 `grounded_diagnosis`。事件用证据 ID 回查原文、步骤和字符范围，按步骤去重、排序。只有链路引用了所选步骤的候选原文，才保存该步的根因。无法定位时保留现象并说明根因待确认。原文匹配只验证出处，因果判断仍可人工复核。
- `synthesis.diagnosis` 供[概览与分析详情](../../frontend/src/features/diagnosis/FailureSummary.tsx)及 [Markdown 报告](../../backend/tracelens/diagnosis/reporting.py)展示。`synthesis.summary` 保留一句根因或待确认提示与现象，供列表、复核和改进建议使用。引擎分类沿用原值。重算时若选中步骤改变，不沿用旧步骤的解释。历史纯文本结果仍可读取。

[综合请求和结果投影回归](../../backend/tests/test_synthesis.py)覆盖中英文、一致与分歧、同分、缺少证据和原文回查。[分析详情](../../frontend/src/features/diagnosis/Inspector.test.tsx)和[概览](../../frontend/src/features/traces/TraceOverview.test.tsx)验证复核优先、证据跳转和旧报告兼容。

任务改进建议读取本轮失败诊断与执行证据，按 Agent 分组生成。已确认或修正的人工结论优先，其他轨迹可使用有原文支持的 AI 诊断。已驳回的轨迹排除。历史单条建议随诊断保存并可供查阅。 [系统架构](../architecture.md) · [改进建议](../feedback.md)

### 单路离线选步实验

下一轮八组比较使用[根因定位实验方案与固定数据划分](../root-step-protocol.md)。训练、开发自验、历史回归和最终测试分开计分。旧 160 条与 R7 的 30 条盲测均为已看样本。

该入口位于失败轨迹的单路计算之后、综合之前，独立于在线编排。只接受相同线性输入和对应的运行结果。[选择器](../../backend/tracelens/evaluation/step_selection.py)不读取评测标签。标注单独保留给评分程序。未完成的引擎不构造报告，失败轨迹在分母中保留。

1. [TrajDebug-S](trajdebug-s.md#离线原文复查与改选)使用上游英文五阶段输出。`await review_trajdebug(trace, official_output, settings)` 返回位置、来源与复查响应。已归档相同请求的实验可以直接调用 `trajdebug(trace, official_output, reviews)`。最多两次模型复查，缓存复用前核对输入、模型配置及完整请求。
2. [AgentDebugX-S](agentdebugx-s.md#离线全局候选对照)使用 `agentdebugx(trace, report)` 读取已保存全局候选，无模型请求。CHIEF-S 直接使用原有结果。任一单路均不借用其他引擎的结论。
3. 只在单路冻结后，用 `selection_inputs(reports, selections)` 产生临时报告映射。若改选，去掉原步骤的解释和引文，只保留新位置以及 TrajDebug 独立的实例生命周期。用 [upstream.shortlist](../../backend/tracelens/diagnosis/upstream.py) 的 `pick.step` 分别核对标准双路和深度三路。此处不调用解释模型，不保存诊断，不参与人工确认和下游归组。
4. 逐条对照精确命中、缺失、配对得失、实际请求和用量。复用报告时按独立运行所需组件还原成本，选步和解释分开计量。见[对照报告](../root-step-comparison.md)、[回归测试](../../backend/tests/test_step_selection.py)和[实验日志](../algorithm-optimization-log.md#exp-010-单路根因选步与最终综合)。

### 原始动作核验实验

[R14 评测入口](../../backend/tracelens/evaluation/root_review.py)在 R7 原始报告、复查与同一步解释投影之后执行。仅供离线开发。输入为失败轨迹、三个已完成引擎各自的报告、TrajDebug 的已有复查、R7 的步骤和解释。缺失引擎不补造输出。传入的 `complete(stage, body)` 按 [step_review.parse](../../backend/tracelens/evaluation/step_review.py) 返回状态与解析结果。模型只看执行时可见输入及可选业务偏差，评分键不进入请求、候选或缓存。

| 顺序 | 运行条件与调用上限 | 处理方式 |
| --- | --- | --- |
| 1 · [动作与上下文](../../backend/tracelens/evaluation/event_review.py) | 超过 40 步时共用一次扫描 | 分开已收到的观察和实际发出的动作。过长时按时间分区留代表事件，保留首尾和核验窗口，最多展示 180 个事件。扫描最多给 3 项，只有动作引文时只能补充候选 |
| 2 · [修改与转发核对](../../backend/tracelens/evaluation/action_contrast.py) | 长轨迹出现写入，或扫描指出的决定被紧接着原样转发时，额外一次 | 索引原始片段，比较修改、验证、返工和实际采纳。引文 ID 只在当前请求有效，必须反查为两个不同事件。错误角色、矛盾排除和伪造步号不生效 |
| 3 · [定点核验](../../backend/tracelens/evaluation/event_selection.py) | 共享写入或多次工具查询后的回复尚未被覆盖时，核验一次。TrajDebug-S、AgentDebugX-S 的原位置缺解释时各最多再核验一次，相同目标去重 | 共享核验只用原文选目标。单路专用核验仅解释原选择。动作和旁证均需落回逐字原文，低置信、无旁证和传输失败降级到可用的原结果 |
| 4 · 单路选步与综合 | 无模型调用 | 每个引擎至多保留 6 个位置，主选必须有本路报告。双路使用 AgentDebugX-S、CHIEF-S，三路再加入 TrajDebug-S。核对实际写入、确认后的执行、错误的来源与后果。没有新依据时沿用原轻量选择器。重复提及同一症状不自动推翻源动作 |
| 5 · [同一步解释复用](../../backend/tracelens/evaluation/event_explanation.py) | 无模型调用 | 只保留所选动作本身的原文，优先使用有第二处证据的成对解释，再比较当前步引文和后果信息。综合同步核对本模式已有解释，保留整份理由，缺失时留空。原报告保持不变 |

同一任务的五个候选结果共用原文检查，逻辑请求上界为 5 次。传输重试另记。评测按连接与参数、请求体和阶段校验缓存，阶段失败不会触发按评分重试。[实验与成本](../root-step-p0.md) · [合成边界测试](../../backend/tests/test_root_review.py)

### 离线动作排序

[R15 至 R27 入口](../../backend/tracelens/evaluation/intervention_policy.py)接在 R14 之后，仅对失败轨迹启用。每次传入本次执行的报告、R14 各路投影、共用的原文证据和分路权重。以下为 R27 路径。工作台未启用，历史任务不重新投影。

| 步骤 | 输入与行为 | 新增模型请求 |
| --- | --- | --- |
| 训练期拟合 | [fit](../../backend/tracelens/evaluation/intervention_rank.py)对各引擎分别拟合有正则化的条件逻辑回归。每条轨迹内对各步归一化，同题只贡献一次损失。无可用主报告、金标不在可选动作中或只有一个动作的题不参与求梯度，仍全量计分 | 无 |
| 原始动作识别 | [edits 与 stalled](../../backend/tracelens/evaluation/interventions.py)区分提议、实际写入、失败回执、整段重写和临时文件。连续翻页须有放弃反馈，分段读文件须存在范围重叠且连续读取占据过半记录。实际写入优先于停滞推断 | 无 |
| 导航复查 | 有明确浏览动作时，用可见目标及事件复查。只有一次文件修改、无写入但有工具结果答复、可见动作不足或超出输入预算则跳过。复查不看单路首选。动作引文可参与导航选步，不能独自证明第二处旁证 | 每条最多 1 次，三路共用，输出上限 3,072 |
| 单路判断 | [features 与 path](../../backend/tracelens/evaluation/intervention_rank.py)读取本路初选、本路候选及可见行为。区分汇总与提交、首次实现与经验证的重做、诊断信息与执行回执。无明确结构依据时用排序结果。每路至多保留 6 个位置。能判断实际动作时允许从已有报告中恢复空主选，缺少本路报告则保持缺失 | 无 |
| 解释复用 | 只比较当前步原有解释、同路中间结论和引用可对齐的共用核验。缺失才调用 [explanation_request](../../backend/tracelens/evaluation/interventions.py)，限定同一步，允许弃答。双引文须对应不同事件。明确未提供第二引文时可保留本步单引文解释，标记为 action_only。错误的旁证不会降级成单引文。无可验证解释时留空 | 每个缺解释的主选至多 1 次，重复请求合并，输出上限 2,048 |
| 综合 | 双路只接收 AgentDebugX-S 和 CHIEF-S，三路再加入 TrajDebug-S。只在仍然有效的成员主选间取舍。优先唯一的明确动作证据，存在竞争时保留仍受支持的原综合位置。摘要或再次浏览不能单独压过它 | 无 |

R27 相对 R14 每题新增逻辑请求最多 4 次，传输重试另计。行为识别是启发式判断，代码写入量与交易交接都无法单独证明业务归责。当前规则主要覆盖中英文工具记录与英文导航叙述。[训练参数](../root-step-development-params.json) · [分轮验证](../root-step-development.md) · [隔离测试](../../backend/tests/test_interventions.py)

### 单步解释实验

**离线启用。** 在 [`synthesize`](../../backend/tracelens/diagnosis/synthesis.py) 显式传入 `focus_first=True`，仅替换单路结束后、报告保存前的综合分析。适用 AgentDebugX-S、CHIEF-S 和 TrajDebug-S 的双路与三路组合。工作台默认关闭。单路原生算法和历史数据不变。[实验记录](../algorithm-optimization-log.md#exp-005-单步解释与改选核验)

1. **固定要解释的步骤。** 服务端对候选去重排序，采用最早的有效步骤作为 `focus_step`。中英文请求只要求该步的解释，同时评估各路支持度。其他步骤的解释一律丢弃。存在不同有效候选时补齐焦点前后相隔两步的上下文，只按实际完成的引擎构造分歧请求。报告保留原完成状态。
2. **补充更早的候选。** [前序提取与改选筛选](../../backend/tracelens/diagnosis/focus.py)只读结构化记录。AgentDebugX-S 取发现中的事件编号，CHIEF-S 取候选和数据来源步骤，TrajDebug-S 取终局相关或选中实例的起点及触发步骤。至少两路都提到同一个更早、可归因且有原文的助手动作才纳入。优先取提及引擎多、时间早的至多两步，无需额外模型调用。
3. **筛选改选请求。** 仅在存在分歧、首选没有可回查的根因且模型提出具体改选时检查。前移必须引用上述补充候选原文。后移须先通过[原有时序检查](../../backend/tracelens/diagnosis/chronology.py)，再为每个更早候选提供一条严格位于两步之间、与两端引文不同的独立执行记录。已修复用 `repair_id`，无关或独立错误用 `proof_id`。后两类只接受用户或工具的记录，三路均参与时也接受另一具名助手的独立记录。
4. **复查一个目标。** 通过筛选且首轮未重试时，`verification_request` 发起一次核验，剔除各路模型解释，禁止重新投票。新因果链必须引用目标原文。前移还须引用至少一个原候选步骤，后移须引用所有排除证明。格式重试和核验共用第二次逻辑调用额度，传输重试单独计入请求。未通过、超出额度或核验失败时保留原步骤和现象，根因待确认。
5. **展示与复核。** 报告保存核验状态 `verification`，前移保存来源 `chronology.origin`，后移保存排除依据 `chronology.exceptions`。读取补充定位时重新核对范围、原候选、来源及原文链。补充步骤保留人工复核，已核验的引文可供共性挖掘使用。详情和 Markdown 标出原候选及核验步骤。旧报告无需补录证明。

[实验路径回归](../../backend/tests/test_focus.py)覆盖改选证据、重复来源、调用预算、核验故障、报告重读和共性挖掘引用。[综合请求测试](../../backend/tests/test_synthesis.py)同时覆盖旧模式与实验路径。

### 轻量选步实验

[裁决模块](../../backend/tracelens/diagnosis/arbitration.py)的模型裁决只用于离线比较，候选提取已由默认流程共用。输入为失败轨迹与已完成的单引擎报告，插入位置在单路结束后、生成综合解释之前。双路使用 AgentDebugX-S 和 CHIEF-S，三路增加 TrajDebug-S。没有改动默认的工作台综合、任何单引擎提示词或报告投影。输出只用于评估根因位置，不能自动将其他步骤的解释移到新步骤。

1. **确定比较范围。** `choices` 要求至少两路完成。排除越界、无原文、不可归因及非助手步骤，按位置去重。优先取沿数据流或生命周期追溯的 CHIEF-S、TrajDebug-S 中较早的有效首选，作为保守参照。缺少这两路的有效位置时使用其余有效首选。
2. **复用已有证据。** 仅在有不同首选时，读取 CHIEF-S 的结构化问题、来源和影响边，以及 TrajDebug-S 仍影响终局的活跃错误。对更早的非首选步骤，要求它本身有数据问题，且被当前问题明确引用为来源，或另有活跃终局错误佐证。最多补两个位置。只作为数据来源不足以证明出错。
3. **限制模型调用。** 无模型方案按位置、来源和影响关系直接选步。按需方案在存在更早竞争候选，或两个过程引擎分歧且较早位置只有一路首选时才需裁决。全分歧对照向每个有效分歧请求一次，同一请求可离线回放不同选择策略。每次最多一次逻辑调用，格式错误或模型放弃时回退到有结构化依据的选择，不追加格式重试。传输重试按运行层配置计入请求数。
4. **独立比较。** `material` 为每步截取至多 420 字符的原文和 180 字符的假设，补充去重的相邻事件及末步。中英文提示词均不向模型指定参照位置或投票结果。输出包含建议位置、另一执行步骤及一句原因。`check_vote` 要求原文可以回查，且两个位置不同。按需裁决若采纳更晚的错误，要求来自过程引擎并引用原参照位置。引用匹配不能证明因果关系。
5. **评估。** 按组合、样本组各自对比所有参与单路，分别记录纠正与损失、精确命中、已完成子集、增量请求及 Token。使用同一份单路报告时，成本按所需引擎分别还原。[专项回归](../../backend/tests/test_arbitration.py)覆盖输入隔离、证据限制、模型放弃和跳过调用。[实验维护记录](../algorithm-optimization-log.md#exp-006-轻量综合选步)

单独运行一种策略时调用 `arbitrate`，默认策略为 `selective`。可用 `process`、`linked`、`upstream` 对照三种无模型规则。`all` 用于测量放开全部分歧的效果，`confirmed` 只允许改选有结构化佐证的前序动作。未采用的建议不会携带其原因和引文。

**事后组合规则与解释补测。** [组合实验](../../backend/tracelens/diagnosis/compact.py)使用相同候选，覆盖上述两种组合。只运行 `synthesize_compact(..., explain=False)` 即可离线定位并尝试复用现成摘要。开启解释补测时只对本次所选位置缺少原文或摘要的轨迹调用模型一次。该实验与轻量裁决相互独立，不串行调用两个模型阶段。

- `evidence_step` 用同一份 CHIEF-S 报告内的影响分比较更早首选与参照，不跨引擎比较分值。更早的首选满足影响分不低于参照或仍有活跃终局错误时可以前移。新补充的位置必须同时有数据问题、通往参照的依赖或影响关系，以及 TrajDebug-S 的活跃终局错误。保留通过检查的最早一步。
- `reuse` 只复用首选位置相同且引文可回查的单路摘要。模型补充解释时固定位置，要求目标动作和另一条记录的引文均逐字命中所给原文。拒答、截断、未通过校验时仅保留位置。引用有出处不保证解释语义正确。[补测回归](../../backend/tests/test_compact.py)覆盖来源约束、影响分缺失、模型越权选步与引文失配。

### 固定位置的解释实验

[解释模块](../../backend/tracelens/diagnosis/explanation.py)的 `synthesize` 在单路完成后调用冻结的 `choices` 和 `evidence_step`。只传入本组合的报告，双路使用 AgentDebugX-S、CHIEF-S，三路增加 TrajDebug-S。旧版 `synthesize_compact` 留作对照，两种解释路径独立运行。工作台复用其中的证据收集与补写协议。

1. **对齐分析与动作。** `collect` 只读取目标位置的结论。AgentDebugX-S 按事件编号读取已核实的错误引文和归因证据。CHIEF-S 提供本步确认的数据问题、来源和影响位置。TrajDebug-S 按校正后的起点、活跃状态、终局关联和触发器归属提取错误、违反的约束及生命周期证据。排除已修复、探索和解析异常实例。单路归因从其他位置投影过来时不直接移用原摘要。中间结论是核对线索，数据流边本身不能证明有错。
2. **先复用。** 复用同一单路、同一位置的具体摘要与已回查引文，优先保留有另一步上下文的组合。原样引文外，只允许唯一可恢复的空白格式差异或成对行内标记差异。将范围映射回原消息并保留字段偏移。压缩视图、数字片段、无实质内容的默认摘要均不能单独支撑复用。无可选位置或已复用时不请求模型。
3. **按需补写。** 缺少可靠组合且开启解释时，`request` 根据原引文、线索中的名称、依赖位置与邻近事件选择有界窗口。最多三个目标窗口、两个任务窗口和五个关联事件窗口。传入的事后偏差只用于核对后果。每次分析最多追加一次逻辑调用，传输重试由连接设置决定。模型只能给出解释及两个片段编号。`checked` 校验动作来自所选步骤，依据来自另一事件或原任务要求。程序按编号还原原文和偏移。放弃、越界、改选、格式或请求失败均不产生解释，原步骤保持不变。
4. **独立验收。** 在同一输入、同一单路报告和同一位置上比较新旧解释。分别记录原文可回查、仅任务依据、跨步依据、与标注原因一致、命中位置且完整解释的数量。只有类型标注的样本单列。增量调用与单路成本分开统计。[专项回归](../../backend/tests/test_explanation.py)覆盖位置隔离、失效实例、引用复原、请求上限及失败处理。

### 双路分歧与按证据补写实验

在单路执行结束后、生成综合解释前调用 [`grounded.select`](../../backend/tracelens/diagnosis/grounded.py)。传入失败轨迹、已完成的原生报告和明确的组合模式。双路限 AgentDebugX-S 和 CHIEF-S，三路再加 TrajDebug-S。工作台沿用此处的选步与补写条件，由默认综合单独投影和保存结果。

1. **区分单路可用与双路判断。** 双路只剩一个有效首选时，保留有原文、可归因且未越界的助手步骤，用 `single_engine` 标明来源。两路都无有效首选则不定位。三路始终使用原有 `choices` 与 `evidence_step`，即使只有两份报告完成也不切换到双路规则。选步不请求模型。
2. **核对终局结论的上游来源。** 双路先沿用原有选择。只有 CHIEF-S 入选且指向最后一个可归因动作、AgentDebugX-S 指向更早动作时，才检查是否需要前移。要求末步只有一条候选记录，明确存在数据问题，来源有原文且落在早期动作到末步之前，影响列表明确为空。早期动作须有可复用的同一步结论和引文，另需 CHIEF-S 的关联或一条末步之前的独立事件引文。末步自身产生错误、缺失来源或只引用争议结论时保留原选择。
3. **先核对补写依据。** [`supported.prepare`](../../backend/tracelens/diagnosis/supported.py) 对两种组合均先通过 `explanation.collect` 复用同一步分析和原文。无可复用结果时，至少需要本步的 CHIEF-S 数据问题、TrajDebug-S 活跃终局错误、同一步摘要与已定位引文、两份内容不同的同一步摘要四项之一。启用解释且有第二依据时，`supported.synthesize` 才按原解释协议请求一次。未通过门槛则保留步骤。模型放弃、引文无效或请求失败均不能改选。
4. **严格补写对照。** 独立入口 `grounded.synthesize` 复用同一选步和原生解释。需要补写且有第二依据时，最多一次逻辑请求，同时要求动作原文片段、冲突或结果或遗漏关系、错误和影响。核对片段归属和时间方向。严格版和轻量版分开运行，均不为格式错误追加请求。
5. **验收。** 分别核对全部样本、各路都有有效位置的样本、仅单路可用和上游改选，检查三路选步逐条一致。用文字标注核对根因、动作引文及影响，类型标注单列。区分逻辑请求、同输入复用和实际用量。见[选步与严格版回归](../../backend/tests/test_grounded.py)、[轻量版回归](../../backend/tests/test_supported.py)和[实验记录](../algorithm-optimization-log.md#exp-008-双路分歧与按证据补写)。

### 上游候选与解释验证实验

覆盖双路 AgentDebugX-S、CHIEF-S 和增加 TrajDebug-S 的三路失败诊断。原生报告完成后，工作台只复用以下候选发现和保守引文恢复。自动改选、跨步拼接和改选后的解释请求仅在离线评测中运行。

1. **区分原选步和备选。** [`upstream.select`](../../backend/tracelens/diagnosis/upstream.py) 先用上一轮的 `grounded.select` 取原位置。仅双路都有有效首选时扩展，三路即使只有两份有效报告也始终使用冻结选择。双路先校验 CHIEF-S 候选的步骤唯一性、助手原文、可归因性、数据问题描述和来源方向。只考虑早于两个首选、且影响或被原选步引用的位置。每条最多保留两个新位置，不请求模型。
2. **分级验证。** 扩展版检查是否同时关联两个首选、是否有下游问题明确使用上游数据、是否有原文引用或关联的 AgentDebugX-S 检测，以及同一份 CHIEF-S 报告中的相对影响分。没有更早来源的记录仍需下游消费关系。检测信号不能独立证明错误。[`guarded.select`](../../backend/tracelens/diagnosis/guarded.py) 进一步要求新位置与原位置的影响分均有效，且新位置分数不低于原位置。只做候选对照时读取 `Decision.incumbent`、`heads`、`alternatives`，保留原步骤。
3. **核实解释。** [`corroboration.prepare`](../../backend/tracelens/diagnosis/corroboration.py) 优先沿用同一步的原生解释。原引文后方存在唯一的关键短语时，可在同一原文字段内扩展片段。缺少引文时尝试用同一步摘要和另一引擎问题中的具体标识找回原文，另有双向依赖及两步原文的组合对照。片段匹配只说明出处，原因是否成立单独评估。扩展版使用区分动作和依据的片段编号，校验后由程序还原原文。用 `_prepare_at` 可固定原位置单独比较解释。
4. **保守版与调用条件。** `guarded.prepare` 在原位置要求所恢复的原文覆盖摘要中明确引用的文字，不拼接两步问题解释。其余沿用上一轮的补写条件和请求。允许改选时只为新的目标位置补写，用本步数据问题、数据项和直接下游问题引导检索，模型须区分资料有错和下游误用。两种方案独立运行，每个组合最多一次逻辑调用，无格式追问。拒答或引用越界保留位置，不把原首选解释挪到新位置。
5. **验证口径。** 分别衡量两个首选与扩展候选的覆盖、实际选步、纠正和损失。固定位置对照检查原因、动作证据和失败影响，未解释不计成功。另核对实际调用、精确回放与独立运行用量。见[候选测试](../../backend/tests/test_upstream.py)、[解释测试](../../backend/tests/test_corroboration.py)、[保守版测试](../../backend/tests/test_guarded.py)和[实验记录](../algorithm-optimization-log.md#exp-009-上游候选与解释验证)。

### 归因核验与下游使用

**新增步骤，覆盖 TrajDebug-S、AgentDebugX-S、CHIEF-S 的单路与多路失败诊断。** [诊断编排](../../backend/tracelens/diagnosis/orchestrator.py)在引擎运行和可选的跨引擎综合之后、持久化前执行[归因核验](../../backend/tracelens/diagnosis/attribution_check.py)。直接使用与诊断一致的步骤投影和 `review_target` 选步，不发模型请求，不改动候选排序、原始引擎报告或选中步骤。业务成功的 TRACE-S 不进入这一阶段。

- 对缺少有效步骤、多路同一步但缺少原文、原文一致但综合未完成的报告记录核对原因。
- 当候选为调用或委托动作时，检查后续明确的工具错误、结构化错误和异常结束标记。最多引用三个后续异常。候选本身为失败工具时，提示同名工具后续明确成功的记录。仅检查执行输出，忽略用户粘贴的错误示例。工具同名无法证明是同一操作，异常发生位置也无法单独证明因果。
- 报告保留 `attribution_check` 的原始观察和提示。[复核策略](../../backend/tracelens/diagnosis/review_policy.py)在读取时计算 `review_status` 和建议复核原因。人工复核优先，恢复系统状态后按当前规则重新判断。历史报告和人工记录不回写。

**当前结论状态。** 三个 -S 引擎的单路、标准双路、深度三路和降级轻量综合共用 [review_policy](../../backend/tracelens/diagnosis/review_policy.py)。在选步与解释结束后，读取报告时执行[四类风险检查](../../backend/tracelens/diagnosis/review_risks.py)。检查只读取当时的诊断快照和执行记录，不重算 R107 选步，不生成新解释或模型请求。旧的 `attribution_check` 保留为当时的观察记录，界面使用当前的 `review_reasons`。

有位置的失败诊断默认「推荐采用」。单路、部分成员缺席或未定位、补查改选、共享同一补充证据、成员引文不全都不会单独触发建议复核。只提示下列四类风险。

1. **根因依据不足。** 缺少最终解释、解释未完成、只有占位提示，或所选动作没有可核实的原文。按[证据规则](../../backend/tracelens/diagnosis/review_evidence.py)检查原文位置和片段，排除压缩文本、用户指令和采集调用的输入回显。综合核验最终候选引文，单路使用自身关键步骤的证据。仅有步骤不能直接确认为根因或作为 AI 根因参与归组。
2. **综合归因仍无法明确。** 其他已完成成员有不同步骤、不同解释和该步可核实的执行引文时，逐个核对其与综合主因的关系。忽略单纯步号差异、无依据的备选和辅助候选。核实同一执行、重复失败、直接传递的错误或拦截信号，以及已保存的因果链。只列出核对后仍无法解释的分歧，沿用原因码 `different`。
3. **后续另有故障。** 核对调用之后的异常或其他操作的失败。跳过显式绑定本次调用的回执、嵌套或重叠的执行、已验证的同一故障与已匹配成功重试的后续异常。最多显示三个相关步骤。同一证据同时触发后续故障与归因冲突时只提示一次。
4. **原异常可能已恢复。** 同一工具同一请求后来有明确成功结果，或根因解释明确写出已修复且引用了对应的后续动作。仅工具同名、建议或假设修复都不足以判定。

**多路候选关系。** [归因核对](../../backend/tracelens/diagnosis/attribution_resolution.py)插在所选步骤、解释和双方原文检查之后，覆盖 AgentDebugX-S、CHIEF-S、TrajDebug-S 参与的轻量综合。它只解释既有选步，既不重新选步也不调用模型。

| 要核对的关系 | 必须有的记录 | 保留复核的例子 |
| --- | --- | --- |
| 工具请求和失败回执 | 同一个唯一调用编号，两端引文都能指回该编号，回执含失败字段 | 编号复用、同时发起多个调用、工具名冲突 |
| 子任务中断和最终答复 | [委派观察记录](../../backend/tracelens/trajectories/deepagent_observations.py)中发起步骤、对象、调用编号和空回传一一对应，中断字段和最终答复都有原文 | 实际有结果、并行同名委派、存在其他后续答复 |
| 子任务中断和主流程也中断 | 主因是中断的子任务，综合旁证明确引用了对应的空回传。两端各有中断证据，接收调用无输出且没有更晚的模型调用 | 空回传只有输入回显而无对应事件、主流程另报权限故障、旁证错位 |
| 网关错误和调用方报错或重试 | 所选网关的 HTTP 错误与所属模型调用的上游错误都有直接引文。重试还须同一父步骤、操作、输入、错误和唯一网关状态 | 不同请求、状态码不同、同一调用下有多个网关无法区分 |

票数、选步先后、综合默认顺序和相邻位置都不能证明这些关系。每个竞争候选独立核对，同一位置有未解决的解释时仍保留提示。已有的独立故障或恢复提示优先，同一步只提示一次。输入中的空回传只用于核验委派关系，不能替代任一执行失败的引文。

[结论投影](../../backend/tracelens/diagnosis/review_policy.py)仅在有可说明的关系时为综合结果附上 `attribution_basis`。概览、分析详情与导出展示主要根因、判断依据和其他因素。人工改判后，这些说明仅跟随原综合结论。共性归组沿用原步骤、根因和主引文，不把其他因素作为新样本。[配对回归](../../backend/tests/test_attribution_resolution.py) · [真实轨迹及标注集对照](../diagnosis-attribution-resolution.md)

人工决定优先。确认和修正都显示「人工确认」，驳回、未定位和成功轨迹不展示结论标签。重置按当前规则重新判断。任务筛选 `review=human` 合并确认和修正，仍支持按原决定查询。`waived` 显示为推荐采用，已完成且有位置的空状态显示为建议复核。列表先读取所选消息，跨步骤核对时按需加载当时的完整输入。详情、导出、质量跟踪与共性挖掘复用同一判断，证据准入单独核验。[回归用例](../../backend/tests/test_review_risks.py) · [业务与标注对照](../diagnosis-review-risks.md)

**历史多路报告的免复核条件。** 参与综合的引擎均须完成并定位有效步骤，综合分析须已完成且能从因果链回查所选步骤的根因原文。引用按诊断时的输入快照核对，无快照时使用入库消息。压缩文本、相邻上下文、其他步骤的原文都不能补足所选步骤的引用。没有有效步骤时不显示结论状态。调用后另有异常或可能已恢复时仍提示复核。

| 候选情况 | 免复核条件 |
| --- | --- |
| 各路选步一致 | 至少两路各自引用了该步原文。三路中一路缺少引用时仍可免复核 |
| 选步有分歧，高置信度候选只指向一个步骤 | 选中该步，至少一路高置信度引擎引用了该步原文，或综合根因直接引用了该候选的执行异常 |
| 高、高、低，两个高置信度候选指向不同步骤 | 所选步骤必须有高置信度支持，且对应引擎有原文引用，或综合根因直接引用了该高置信度候选的执行异常 |
| 高、高、高，两路指向所选步骤，另一路指向不同步骤 | 两个步骤各有对应引擎的原文引用，且能核对为同一条故障链上的两个环节 |
| 分歧中没有高置信度候选，或其他跨步骤的高置信度冲突 | 待复核 |

**补充核验。** TrajDebug-S、AgentDebugX-S 和 CHIEF-S 共用[证据核验](../../backend/tracelens/diagnosis/review_evidence.py)。综合选步后、决定复核状态前按需读取原始执行记录，不调用模型。

- **执行异常。** 仅在选步有分歧、所选高置信度引擎缺少引文时，允许以综合根因中绑定该引擎和该步的候选原文补足。DeepAgent 引文须覆盖原始调用中可核对的错误或异常结束字段。普通工具返回须完整引用顶层明确失败的 JSON。请求里的报错示例、普通描述和嵌套参数均不算。
- **同一条故障链。** 三路均高且选步为二比一时，综合因果链须直接引用两步对应引擎的原文。旧报告链路不全时，可通过 [DeepAgent 委托记录](../../backend/tracelens/trajectories/deepagent_observations.py)核对失败子任务和主答复。父子关系、委托对象、调用 ID、参数及空返回须唯一对应，且主答复是最终输出。并行同名调用无法消歧、已有后续答复或仅有票数优势时不据此免复核。核实后在展示和导出中给出两步原文，保留综合选步和已保存报告。

置信度取自综合分析对各候选的评估，顺序不限。未保留新证据字段的历史单路报告仍提示复核，历史参考引擎不计入支持数。仅有纯文本结论的旧一致报告保留原有免复核判断。[复核策略回归](../../backend/tests/test_review_policy.py)和[补充证据回归](../../backend/tests/test_review_evidence.py)覆盖同分选步、引用位置、委托歧义、快照、筛选统计、导出、人工覆盖与恢复。

- [共性挖掘](../../backend/tracelens/workflows/discovery/scope.py)独立核对最终关键步骤。综合分析或任一已完成引擎的引文标记为原文匹配且能在该步诊断输入中找到时，AI 归因可纳入。仅有压缩文本、其他步骤的引文或无法回查的文本均不够。人工确认或修改的结论优先，允许从所选步骤提取原文节选，驳回仍排除。可采用的分歧结论和共用补查结论标记为 `ai`，原始一致结论为 `ai_agreed`，仍待核对的多路结论为 `ai_unsettled`。复核原因只供界面和报告展示。预览、核验和解释均不增加模型调用。历史失败模式分析沿用原复核要求。[共性挖掘回归](../../backend/tests/test_discovery.py) · [质量看板回归](../../backend/tests/test_quality.py)
- [质量看板投影](../../backend/tracelens/quality/projection.py)分开统计质检、有效归因、核验疑点与过程质量。实时视图会过滤过期判断和已驳回的归因。两侧分别按 Agent 和版本读取有效证据。已保存的挖掘报告保留原成员和步骤。
- [共性挖掘](../feedback.md)可以独立启动。TrajDebug-S、AgentDebugX-S、CHIEF-S 产生的有效失败诊断可作为同一 Agent 的同一版本内的分组证据。[版本清单](../../backend/tracelens/storage/discovery_releases.py)保留有效根因，同时由[原始执行提取](../../backend/tracelens/workflows/discovery/raw.py)读取原始步骤和业务分析。用户启动后，默认只对新增、内容变化和相关的未归组证据调用模型。仅更新引用或移除失效成员时本地同步。局部重新归组、全量重建结果须核对后发布。[版本更新回归](../../backend/tests/test_discovery_releases.py)覆盖单例升级、撤销、重试保护和发布恢复。[共性挖掘输入](../../backend/tracelens/workflows/discovery/scope.py)只对采用综合结论且关键步骤一致的 AI 诊断附加事件链摘要，按步骤回查每个事件的匹配引文。人工结论不带入原综合事件链。验收偏差不进入分组请求。改进建议任务只针对选定的问题调用模型。质量看板按成员引用问题，不触发模型。TRACE-S 过程评分和质检风险不作为失败根因。

[专项测试](../../backend/tests/test_quality.py)覆盖引用缺口、后续异常、可能恢复、输入中的错误示例、人工覆盖、观察覆盖数、历史兼容以及诊断准入。[跨任务测试](../../backend/tests/test_discovery.py)覆盖同组引用、过期与驳回、跨批次匹配和未完成分组重试。[前端回归](../../frontend/src/features/quality/QualityWorkspace.test.tsx)验证证据跳转、进入任务范围、标准和版本对比。

### 归组后的交叉核验

TrajDebug-S、AgentDebugX-S、CHIEF-S 的有效失败诊断继续经同一证据入口进入[共性挖掘](../feedback.md)。单路与综合诊断均复用原有选步、人工优先和原文准入规则。TRACE-S 过程评估、成功或结果未知的执行可为调用提供对照，不提供失败主归因。本次调整位于引擎之外，不改变诊断输入、提示词、步骤编号或引擎输出。

未提供有效失败归因的执行，包括成功、未知以及仅有 TRACE-S 过程评分的执行，可直接提供行为证据。已有上述三种失败引擎的有效诊断时也分析原文。[同一执行的融合](../../backend/tracelens/workflows/discovery/fusion.py)在[任务编排](../../backend/tracelens/workflows/discovery/task.py)中接在原始引文校验后、跨轨迹分组前。诊断摘要、原文节选和可用事件链作为已知证据。提取候选未满上限时，完整工具回执中明确的失败状态或非零退出码可补入核验，已标恢复或对照的回执不补入。完全相同的描述和引文直接去重，有其他候选时才按执行合并请求模型复核。相同、重复、恢复、冲突或依据不足的观察不进入分组。独立偏差须说明触发、行为、干预位置与理由，成为单例时沿用该核验。原始轨迹的引用按入库步骤验证，诊断引用按引擎输入快照验证。仅用户启动共性任务后调用模型。原始单例按当前调用的输入、行为和前后证据核验。双路归组后，缺少已对齐事件链且有归因疑点的新 AI 诊断单例在[证据核验](../../backend/tracelens/workflows/discovery/verification.py)中与其他核验同批验证实际动作。该步骤只影响问题归属。核验签名按字段顺序标准化，避免保存和再读取时因事件字段排列不同误报过期。混合来源可跨诊断与原文补查漏归组。含原文的三条及以上新组合通过后，另行隐藏标签检查是否应拆分。有冲突时只对明确支持同一行为的未归组子集追加独立核验，剩余成员均有诊断时仍按诊断标准核验。[混合来源回归](../../backend/tests/test_raw_discovery.py)覆盖手动启动、单例否决、长短记录取证、逐条重试、冲突拆分、人工优先、两路去重、补充问题单选、证据失效与下游交接。此流程不改变任何引擎输出。

[下游分段与请求控制](../feedback.md#大版本和长轨迹的请求限制)在上述引擎完成之后生效，也适用于未诊断的轨迹。每条执行至多复用一份已完成诊断。长轨迹按连续步骤核回原文，跨段只选已有引文，再与诊断融合。[模型调用](../../backend/tracelens/workflows/issue_model.py)根据单次用量识别推理耗尽，优先使用同一任务配置的输出额度，仍超限时再缩小请求。归组拆分后仍可匹配上一个请求新建的问题，核验时按同一对照成员检查所有分段。验证覆盖多次诊断、原始步号、跨段重复引用、超限拆分、反证否决与失败重试。各引擎的输入、提示词和结果投影保持不变。

[调用特征](../../backend/tracelens/quality/observations.py)按统一执行记录的步骤映射回查。[共性任务](../../backend/tracelens/workflows/discovery/task.py)通过[调用对照](../../backend/tracelens/quality/call_evidence.py)为原文提取提供候选步骤。已有诊断的轨迹保留原结论，补充行为在[同轨迹融合](../../backend/tracelens/workflows/discovery/fusion.py)中核对，重复项须指向本条执行保留的独立行为。归组和[交叉核验](../../backend/tracelens/workflows/discovery/verification.py)按引文对齐原始步骤，参考并发、后续返回和同版本成败分布。无需先取得多条诊断，也不单独发起事件核验。参见[执行证据与核验边界](../feedback.md#执行证据与核验边界)与[回归测试](../../backend/tests/test_call_evidence.py)。

## 验证入口

[两份 GDEClaw ZIP 的四引擎取证核对](../gdeclaw-evidence-review.md)记录了字段取舍、可核对证据、剩余限制及回放边界。

公共流程的回归覆盖 GDEClaw 三路取证、重复诊断、多引擎部分失败与综合选步。各引擎的准确率或功能验证记录见各自文档。 [GDEClaw 回归](../../backend/tests/test_gdeclaw_archive.py) · [重复诊断回归](../../backend/tests/test_engine_cache.py) · [多引擎回归](../../backend/tests/test_diagnosis_engines.py)

### 离线证据复查与选步保护

[R28 至 R50 入口](../../backend/tracelens/evaluation/causal_selection.py)沿用 R14 的原文核验与单路报告，另取同一引擎、同一输入的原版结果。各引擎的原版和工作台读法可相关，不能当作两张独立选票。调用者负责核对模型、轨迹和阶段产物摘要。仅用于失败轨迹的离线实验，不读参考标签、题目编号或数据来源。工作台不启用这套逻辑。

| R50 插入点 | 可用信息及处理 | 模型调用条件 |
| --- | --- | --- |
| 候选拟合，在评测前独立运行 | [fit](../../backend/tracelens/evaluation/intervention_rank.py)只在训练组拟合，按引擎独立计权。特征包括原生与本路原有判断、动作类型、核验支持和修改规模。原生成功、本路成功或可核验的本路恢复结果至少需有一个提供合法动作 | 无 |
| TrajDebug 运行未完成时 | 由调用方核对第一阶段与统一输入的对应关系。只在可见写入与对应归纳均匹配任务、回执确认且两者的最佳候选相容时直接恢复。保留原始技术失败记录 | 局部恢复不足且各步压缩记录可用才尝试 [from_compressions](../../backend/tracelens/evaluation/causal_replay.py)，最多 1 次。缺有效双引文则不产生该候选 |
| 单路选步前 | AgentDebugX 和 CHIEF 有本路分歧且可能改变结论时，可共用一次 [packet](../../backend/tracelens/evaluation/causal_replay.py) 重放。按时间段保留最多 160 个事件，分摊 33,000 字符原文片段预算，区分收到的上下文与本人动作。只给模型目标、偏差和摘录，要求核对备选解释、错误机制、影响和可行修正 | 无分歧、有写入、已满足本路保护条件或原文不足时跳过。每轨迹至多 1 次，输出上限 2,304。只有触发的单路能读该响应 |
| 单路改判 | 锚定本路原判断，另核实有效写入、多个结果后的汇总答复和后续提交。模型返回的动作键只提供候选，第二处证据必须原文可查且来自另一步。写入直接覆盖原判断时需有成功回执，词语覆盖只作相关性线索 | 无。R30 至 R34 的多次写入对照另有最多 1 次专门复查，R50 已关闭 |
| 解释投影 | 只在同一步复用原有文本、同一路中间分析与原文复查。优先带可核对的动作引文和不同步旁证。缺解释，或两种本路读法均选中该步却缺原文时才定点补证。已有解释须获得双引文才能替换 | 每个不同的选中步骤最多 1 次，三路最多 3 次。使用 [explanation_request](../../backend/tracelens/evaluation/interventions.py)，失败保留原状态。补证不得改变位置 |
| 双路与三路综合 | 只允许本模式成员的有效首选，优先唯一确认的写入，再检查原综合位置是否仍在成员中。其他分歧依次采用 TrajDebug、CHIEF、AgentDebugX 的有效结果。只可复用同模式原解释或所选步骤的成员解释 | 无。单路有条件调用的复查结果不再作为独立的综合票 |

每个版本处理同一输入时先清除可选复查缓存的投影，再按该版条件决定能使用哪些响应。上表的请求数为已有两套单路证据时的增量，冷运行还必须计算原版及 R14 依赖的成本。长轨迹仍会抽片，工具回执只能证明执行情况，无法单独证明业务归因。[参数及摘要](../root-step-replay-params.json) · [逐轮结果](../root-step-replay.md) · [边界测试](../../backend/tests/test_causal_replay.py)

### 动作归属修正

[R51 至 R63](../../backend/tracelens/evaluation/action_owner.py)读取已对齐的 R50 投影和 R14 同模式综合位置，先修正单路，再做综合。三个引擎共用以下 R61 处理。

1. 执行回执需要有紧邻的代码或工具调用。显式新动作、用户输入、单独的工具消息不按回执移位。若前一次返回成功却无输出，只有两个代码块的计算相同、差异限于输出形式时才允许继续前溯。返回失败或主体变化时保留本次发起动作。
2. 没有写入时，工具调用之前的最近一个结果答复是唯一获得高置信双引文的提案，且提交本身无同等核验时，才允许回到该提案。多次写入只在有可核实回执的动作中比较。目标词覆盖相同时保留高置信核验，否则优先较早动作。候选保留主选和旧位置，再加入失败调用和其他可配对的发起动作，上限 6 个。
3. 调整位置后先找同一步的原文核验。缺少可用解释才通过 [explanation_request](../../backend/tracelens/evaluation/interventions.py) 定点补证，每个不同的新位置最多一次。缺失、调用失败、引用错步都不能沿用旧步解释。输出和母版共用同一请求时可直接复用。
4. 双路有分歧时优先已确认的写入。没有工具结果答复时优先获得核验的候选，再按时间取较早位置。有答复时按先后次序比较，避免重复转达把责任后移。三路沿用 R50 的组合逻辑。选步与综合均不新增模型调用。单路无位置时保持缺失。

[训练内重排](../../backend/tracelens/evaluation/transfer_selection.py)只用于 R64 至 R71。按引擎扩展到全部合格动作，将执行关系、本路中间候选和既有复查特征交给分折拟合的排序器。R61 结果仅用于界定候选、保留首选与风险对照。模型不接收任务标识、数据来源和保留分区的评分键。实验没有进入自验或生产。[逐轮口径](../root-step-replay.md) · [边界测试](../../backend/tests/test_causal_replay.py)

## 离线因果链与候选召回

TrajDebug-S、AgentDebugX-S 和 CHIEF-S 共用以下实验接口。输入是同一条去标注失败轨迹、本路原始记录和此前的离线投影。每路一次只处理自己的候选，双路只读 AgentDebugX-S 和 CHIEF-S，三路再读 TrajDebug-S。上游和工作台默认策略保持原样。

1. **建立索引。** [causal_chain.packet](../../backend/tracelens/evaluation/causal_chain.py) 在 R61 投影后按时间分区取样。保留首尾，兼顾各段的用户指令、错误、写入、搜索与程序。最多 144 个事件，原文片段共用 26,000 字符。任务和偏差另行限长。A 键标识责任动作，C 键只标识观察、用户输入和回执。模型看不到轨迹标识、评分键、其他引擎投票或答案。索引越界、同一步自证、已修复、虚构或重复引用均不能形成强证据。
2. **按需复查。** [chain_recall.review_needed](../../backend/tracelens/evaluation/chain_recall.py) 对 R107 排除有写入记录或已识别工具汇总回复的轨迹。其余超过 40 步的轨迹，以及短轨迹里有委派、单一查询后访问且无程序的轨迹，在至少能索引两个动作时最多发一次时间线请求。按模型和请求内容复用。短轨迹仅核对有直接查询证据的访问，不让模型候选替代原有备选。返回至多六条关联，改判所需的强关联必须有跨步原文、高置信度和未消除的影响。解析失败时不采用该复查建议。
3. **独立找回候选。** [chain_recall.evaluate](../../backend/tracelens/evaluation/chain_recall.py) 先保留原候选，再按执行顺序、委派与执行、重复操作及旁证补位。新首选置顶，按统一步号去重并截至六条。不同证据指向同一步只算一次。工具回执不能单独升为责任动作。对重复翻页后改换操作、委派与实际执行、重复查看同一资源、获取空结果后再次尝试或明确收到修订要求分别设条件。无法定位的本路仍缺席。
4. **复核谁使用了结果。** [response_owner.adjust](../../backend/tracelens/evaluation/response_owner.py) 的 R124 在 R107 后、组合前进行，无新增选步请求。只在本路已列出唯一汇总最多回执的回复且至少有两份回执时才考虑换步。保护已交接的提案、被独立核验的动作及已确认的执行关系。有写入记录时保留原选。无汇总回复时，检查唯一程序附近有无执行回执，或唯一失败的程序是否在首选之前报告数据访问错误。这些条件仍可能误解已修复的故障，需要单独验证。
5. **解释和综合。** R107 先复用本路同一步的原始报告、引文或强关联。改选而无解释时按轨迹和步号补查一次。R124 仅在当前步相对 R61 或 R107 改变且证据不成对时，使用 [response_owner.request](../../backend/tracelens/evaluation/response_owner.py) 限定动作键补证一次。动作不在索引内则跳过。无法核实的补证不覆盖原有同一步文本，缺失仍留空。两组均复用 R61 综合选步，仅从本模式历史和成员的相同步号选择解释，无独立综合请求。

[实验与验收口径](../root-step-recall.md) · [训练内来源检查](../root-step-recall-transfer.csv) · [边界测试](../../backend/tests/test_chain_recall.py)

## 离线结论推荐评测

覆盖 AgentDebugX-S、CHIEF-S、TrajDebug-S、标准双路和深度三路。[conclusion_replay](../../backend/tracelens/evaluation/conclusion_replay.py) 在工作台 R107 完成选步和解释后读取同一份报告。它只生成实验预测，没有模型请求，不生成复核记录，也不参与工作台任务和共性归组。

1. `predict` 保留工作台结论步骤，按冻结的 C0 计算旧推荐标志。候选核对原始引用是否重复、补充证据的来源与位置、先前的任务约束及竞争步骤各自的依据。后续独立异常、疑似恢复、缺失根因等提示仍优先。旧策略没有的结构化材料不做补造。
2. 按模式保存预测后，`grade` 接收同一组样本的参考步号，分别统计推荐中的正确比例、正确结果中的推荐比例、被撤回或新增的正确与错误推荐。执行失败、未定位单列。不同模式独立统计。
3. [C0 至 C7](../diagnosis-recommendation.md)保留为[回放对照](../../backend/tests/test_conclusion_replay.py)。[新旧复核对照](../../backend/tracelens/evaluation/review_audit.py)对同一报告比较旧 C0 和工作台四类风险规则，保存预测后再读标注和既有解释评审。见[复核与漏判](../diagnosis-review-risks.md)。
