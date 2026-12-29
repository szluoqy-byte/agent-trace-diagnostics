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
    Engines --> Report["结果核验与报告投影"]
    Trace --> Report
    Report --> Workbench["工作台结论与复核"]
    Runtime["共享模型配置、并发与日志"] -.-> Engines
    Runtime -.-> Trace
    Runtime -.->|有可用执行正文| Inspect
    Runtime -.-> Workbench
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

**来源能力注册，覆盖 TrajDebug-S、AgentDebugX-S、CHIEF-S 和 TRACE-S。** 每个格式在[一个脚本](../../backend/tracelens/trajectories/adapters/)中声明识别、转换和读取能力。启动时[注册表](../../backend/tracelens/trajectories/registry.py)校验声明。文件解码后、任务分流前，导入按内容选择适配器。分析时按已存格式 ID 读取。三个失败引擎在转换各自输入前共用一次 `prepare_failure` 投影，`diagnosis_sources` 提供与步骤对应的来源事实。TRACE-S 使用 `quality` 读取交付及工具证据，`quality_profile` 标识取证版本。注册与分派均不调用模型。验证时比对消息正文、步骤号、父步骤、原文位置及过程证据，保持现有投影版本和缓存语义。[接入契约](../trajectory-adapters.md) · [单文件扩展验证](../../backend/tests/test_adapter_registry.py)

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
4. **新增 · 事后验收上下文。** 失败轨迹的 `outcome_deviation` 是用户填写或采纳的验收观察，最多 5,000 字符，与任务描述和运行时输入分别保存。轨迹内容去重忽略说明。三个失败引擎在诊断提示词里使用所选语言的独立段落，说明用于确定待解释的偏差，步骤与原文引用仍按执行记录核验。报告与复核引用分析请求中的业务结果和说明。修改后按新说明区分引擎缓存。留空时保留原请求、缓存键和诊断路径。此步骤复用已有模型请求。 [公共上下文](../../backend/tracelens/diagnosis/acceptance.py) · [报告编排](../../backend/tracelens/diagnosis/orchestrator.py)
5. **改造 · 过程评估输入。** 成功分支通过 [`QualitySource`](../../backend/tracelens/trajectories/quality_evidence.py) 读取调用、归属、最终交付和工具结果。来源层解析原生报文，TRACE-S 负责候选选择、预算、分批评估和引用核验。GDEClaw ZIP 先按索引选取候选，再读取所需正文。读取本身不调用模型。[TRACE-S 引擎流程](trace-s.md#原始阶段与服务侧改动)
6. **新增 · 独立质检输入。** 结果质检与三个失败引擎共用[串行投影与来源映射](../../backend/tracelens/trajectories/registry.py)。[质检入口](../../backend/tracelens/diagnosis/inspection/runner.py)先检查失败偏差分析 `outcome_deviation` 和其他业务结果分析 `business_analysis`，任一有内容均跳过。其余轨迹按[质检证据预算](inspection.md#证据范围)选择原文，保留运行时输入的首次可见位置。业务判定与执行正文分别提供。无法可靠还原历史或缺少可用动作时返回证据不足，无模型请求。只有结果质检在初次选取后按答复词项补选[长回执中段](inspection.md#长回执补选)。GDEClaw 的 [projected_tool_results](../../backend/tracelens/trajectories/gdeclaw/projection.py) 复用归档读取、白名单和结果归一化，仅返回指定步骤的工具结果字段。该步骤不调用模型，三个失败引擎和 TRACE-S 的输入保持不变。
7. **业务建议转入诊断。** [核验和采纳](../../backend/tracelens/storage/inspections.py)位于独立质检之后、诊断任务创建之前。新建任务时校验所选记录仍与采纳时一致。失败分析沿用 TrajDebug-S、AgentDebugX-S、CHIEF-S 和综合分析已有的 `outcome_deviation` 通道，成功说明留在业务记录和任务快照中，不进入 TRACE-S 的模型输入和缓存键。四个引擎的判定阶段、证据池和提示词保持不变。只有用户启动诊断后才调度相应引擎。

## 3. 引擎运行

**改造 · 模型传输参数。** CHIEF-S、TRACE-S、综合分析、结果质检和改进建议使用[异步模型客户端](../../backend/tracelens/model_runtime/chat.py)。[TrajDebug-S](../../backend/tracelens/diagnosis/engines/trajdebug/transport.py) 和 [AgentDebugX-S](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py) 在独立进程中接入同一规则。连接测试、Playground 和以上调用方在合并参数后[按连接设置响应方式](../../backend/tracelens/model_runtime/request_parameters.py)。任务启动时固定该选择，限流重发、输出纠正和 JSON 模式回退沿用原值。旧配置、旧快照默认非流式，原缓存键保留。流式使用独立缓存。

仅在选择流式时，[SSE 适配器](../../backend/tracelens/model_runtime/streaming.py)在 HTTP 请求发出后、各阶段解析回复前逐块读取数据，按候选项及工具调用序号合并正文和函数参数，保留拒答、结束原因及服务端用量。收到 `[DONE]` 或所有候选项均有结束原因且连接正常结束时提交完整回复。错误事件、无效分片或提前中断按失败处理。适配本身不增加调用，不改变提示词和算法投影。[连接与回放验证](../../backend/tests/test_model_streaming.py) · [四引擎与综合分析限流验证](../../backend/tests/test_model_rate_limit.py) · [改进建议回退验证](../../backend/tests/test_task_improvements.py)

四个引擎、综合分析、结果质检和改进建议通过[共用 HTTP 客户端配置](../../backend/tracelens/model_runtime/http.py)统一模型 HTTPS 证书校验。TrajDebug-S 在接入流式和并发控制前为上游 SDK 配置传输客户端，[离线评测](../../backend/tracelens/evaluation/model.py)复用同一入口。该配置不增加模型调用，不改变阶段输入和结果投影。[自签名 HTTPS 回归](../../backend/tests/test_model_https.py)

四个引擎共用任务的模型配置、语言选项和模型并发额度。各引擎按阶段生成自己的提示词，并使用运行器接入自定义 Header、JSON 请求参数和日志。运行日志关联任务、引擎、阶段和 HTTP 尝试，可核对请求字节数、耗时、状态码及服务端用量。 [并发控制](../../backend/tracelens/model_runtime/concurrency.py) · [请求日志](../../backend/tracelens/model_runtime/request_log.py) · [运行日志排查](../operational-logging.md)

**新增 · 临时限流等待。** 四个引擎、跨引擎综合、结果质检和任务改进建议共享模型请求层的等待与重发。识别 HTTP 429 和网关 `TM.00000007`，依次参考服务端 `Retry-After`、`Retry-After-MS`、报文中的窗口长度，缺省等 60 秒。返回明确的额度或余额不足时沿用错误处理。等待时间按请求地址和认证信息的摘要隔离，等待期间释放模型并发槽。限流恢复后重发当前请求，已完成的阶段继续保留。临时限流最多重发 5 次，等待与普通网络重试分开计数。单次推理累计排队、冷却及退避最多 900 秒。Playground 与连接测试直接展示接口返回。 [限流识别与状态](../../backend/tracelens/model_runtime/rate_limit.py) · [限流回归](../../backend/tests/test_model_rate_limit.py)

**改造 · 网络异常与进度。** TrajDebug-S、AgentDebugX-S、CHIEF-S、TRACE-S、综合分析、结果质检、共性挖掘与改进建议均在 HTTP 发送前接入[请求策略](../../backend/tracelens/model_runtime/retry.py)。工作台关闭 SDK 层和 AgentDebugX 客户端的重复网络重试。遇到可恢复的传输异常、无效回复外层结构、408、409、425 或 5xx 时，在任务配置的次数内重新发送。异步请求覆盖完整响应时间，同步引擎在 HTTP 读写超时之外还检查每个分块的截止时间。请求和队列的进展检测分别工作，持续返回心跳不算一轮推理完成。[故障注入](../../backend/tests/test_model_resilience.py)核对实际请求数、正文不变、并发释放及同步和异步断流超时。

**改造 · 长度错误。** [长度识别](../../backend/tracelens/model_runtime/errors.py)区分 413、明确的 400/422 长度错误和普通请求错误。三个失败引擎及综合分析可降低输出预留后保留原消息重发。综合分析对标为截断的内容执行既有的纠正流程，即使前缀恰好是合法 JSON 也不直接采用。质检与 TRACE-S 分别重建证据包和拆分候选。共性挖掘沿用独立的分段策略。只有通过原阶段核验的结果才能参与后续处理。[工作流回归](../../backend/tests/test_workflow_resilience.py) · [恢复边界](../task-reliability.md)

| 引擎 | 缓存粒度 | 单条重新生成 |
| --- | --- | --- |
| TrajDebug-S | 复用上游各阶段的模型响应缓存。 | 使用新的阶段缓存命名空间。 |
| AgentDebugX-S、CHIEF-S | 工作台按输入、模型配置和版本隔离结果缓存。只有具备可定位关键步骤及该步原文证据的结果可复用。 | 跳过引擎结果缓存。 |
| TRACE-S | 使用同一结果缓存机制，并区分 GDEClaw 工具证据版本。业务成功的文字分析 `business_analysis` 不参与过程评估或缓存摘要，补填和修改均可沿用原缓存。模型完成计划内评估且生成两个维度报告后可复用。 | 跳过引擎结果缓存。 |
| 结果质检 | 复用模型连接、并发额度与用量记录。按轨迹生成独立报告，不使用引擎结果缓存。 | 报告内部纠正无效发现。需要证据复查时复用原模型配置及同一份执行材料。任务只重试失败项，先复查业务分析，再核对引擎版本。 |

**改造 · 结果缓存 v2，覆盖 AgentDebugX-S、CHIEF-S 和 TRACE-S。** 归库指纹仅用于识别原始采集。引擎[结果缓存](../../backend/tracelens/diagnosis/caching.py)另行摘要本次输入及原文定位范围，区分验收与模型配置，忽略评测标注和 ZIP 正文。旧结果缓存首次不命中，正式报告与 TrajDebug-S 阶段缓存不受影响。 [TrajDebug 运行器](../../backend/tracelens/diagnosis/engines/trajdebug/runner.py) · [公共结果缓存](../../backend/tracelens/diagnosis/caching.py)

## 4. 结果核验与报告投影

- **共有步骤号与引用定位。** 三个失败引擎共用引文定位工具，以本次诊断输入核对文本和字符范围。有字段映射时，可进一步回查 GDEClaw 原始报文位置。各引擎根据自身产物追加证据判定，例如 TrajDebug-S 的压缩视图匹配或 CHIEF-S 的候选引文补定位。 [引文定位](../../backend/tracelens/diagnosis/evidence.py)
- **报告详情，覆盖 TrajDebug-S、AgentDebugX-S、CHIEF-S。** 在结果保存后，[分析详情](../../frontend/src/features/diagnosis/Inspector.tsx)按当前引擎读取主报告或对应的 `engine_runs` 子报告。单路直接打开详情，多路先展示综合结论。各路以服务已校验的归因步骤为准。模型给出的步骤链接只定位消息，已匹配引文复用[引用组件](../../frontend/src/features/traces/Citation.tsx)核对来源。人工修改归因或驳回后，原判断及关联实例与复核结论分开展示。
- **原始报告。** [预览](../../frontend/src/features/diagnosis/RawReport.tsx)与[下载](../../backend/tracelens/api/diagnoses.py)使用保存的 `official_output`。AgentDebugX-S 同时包含独立检测结果。预览可选择报告片段，下载始终返回完整引擎报告。TrajDebug-S 保留原阶段文件接口。三路均不重新请求模型，不改写报告和综合选步。[详情回归](../../frontend/src/features/diagnosis/EngineReport.test.tsx) · [下载回归](../../backend/tests/test_trajdebug_api.py)
- **TRACE-S 调用证据。** 过程评估通过证据 ID 核对工具调用和交付来源，返回原始调用 ID 及可用的步骤号。 [过程评估校验](../../backend/tracelens/diagnosis/engines/trace/runner.py)
- **结果质检引文。** 复用调用视图中的父子与时间信息。只在[本轮片段表](../../backend/tracelens/diagnosis/inspection/fragments.py)内按编号回查原始字符区间，按来源字段区分规则与请求、历史输入、当前输出和工具回执。生成候选和送达分别核实。仅质检在[协议校验](../../backend/tracelens/diagnosis/inspection/protocol.py)中将模型选中的断言定位到当前助手答复内的连续原文，沿用同一字段坐标。工具参数和输入中的回显不充当助手原话。独立质检复查时可以并列展示同一检查项引用的答复与回执，沿用原片段编号。仅独立质检会在已有风险时补查未引用的空回执与后续断言，复用证据复查时的片段表，不增加其他引擎调用。质检在没有触发该补查时，还可按[追问影响核验](inspection.md#提示词与判定)的条件核对同一答复中的澄清和争议，沿用初检片段及原模型。这两种补充核对互斥。与三个失败引擎共用[原文字段定位](../../backend/tracelens/diagnosis/evidence.py)和[本轮输入快照](../../backend/tracelens/trajectories/snapshots.py)。质检不参与跨引擎综合，结论与[人工复核](../../backend/tracelens/storage/inspections.py)均独立保存。[质检验证口径](inspection.md#验证口径)

## 5. 工作台综合与复核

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

### 归因核验与下游使用

**新增步骤，覆盖 TrajDebug-S、AgentDebugX-S、CHIEF-S 的单路与多路失败诊断。** [诊断编排](../../backend/tracelens/diagnosis/orchestrator.py)在引擎运行和可选的跨引擎综合之后、持久化前执行[归因核验](../../backend/tracelens/diagnosis/attribution_check.py)。直接使用与诊断一致的步骤投影和 `review_target` 选步，不发模型请求，不改动候选排序、原始引擎报告或选中步骤。业务成功的 TRACE-S 不进入这一阶段。

- 对缺少有效步骤、多路同一步但缺少原文、原文一致但综合未完成的报告记录核对原因。
- 当候选为调用或委托动作时，检查后续明确的工具错误、结构化错误和异常结束标记。最多引用三个后续异常。候选本身为失败工具时，提示同名工具后续明确成功的记录。仅检查执行输出，忽略用户粘贴的错误示例。工具同名无法证明是同一操作，异常发生位置也无法单独证明因果。
- 报告保留 `attribution_check` 的原始观察和提示。[复核策略](../../backend/tracelens/diagnosis/review_policy.py)在读取时计算 `review_status` 和待复核原因。人工复核优先，恢复系统状态后按当前规则重新判断。历史报告和人工记录不回写。

**多路失败诊断的免复核条件。** 参与综合的引擎均须完成并定位有效步骤，综合分析须已完成且能从因果链回查所选步骤的根因原文。引用按诊断时的输入快照核对，无快照时使用入库消息。压缩文本、相邻上下文、其他步骤的原文都不能补足所选步骤的引用。缺少有效步骤、调用后另有异常或可能已恢复时仍需人工复核。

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

置信度取自综合分析对各候选的评估，顺序不限。Fast 单路仍待复核，历史参考引擎不计入支持数。仅有纯文本结论的旧一致报告保留原有免复核判断。[复核策略回归](../../backend/tests/test_review_policy.py)和[补充证据回归](../../backend/tests/test_review_evidence.py)覆盖同分选步、引用位置、委托歧义、快照、筛选统计、导出、人工覆盖与恢复。

- [共性挖掘](../../backend/tracelens/workflows/discovery/scope.py)独立核对最终关键步骤。综合分析或任一已完成引擎的引文标记为原文匹配且能在该步诊断输入中找到时，AI 归因可纳入。仅有压缩文本、其他步骤的引文或无法回查的文本均不够。人工确认或修改的结论优先，允许从所选步骤提取原文节选，驳回仍排除。免复核的分歧结论标记为 `ai`，一致结论为 `ai_agreed`，仍待核对的多路结论为 `ai_unsettled`。复核原因只供界面和报告展示。预览、核验和解释均不增加模型调用。历史失败模式分析沿用原复核要求。[共性挖掘回归](../../backend/tests/test_discovery.py) · [质量看板回归](../../backend/tests/test_quality.py)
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

公共流程的回归覆盖 GDEClaw 三路取证、结果缓存、多引擎部分失败与综合选步。各引擎的准确率或功能验证记录见各自文档。 [GDEClaw 回归](../../backend/tests/test_gdeclaw_archive.py) · [结果缓存回归](../../backend/tests/test_engine_cache.py) · [多引擎回归](../../backend/tests/test_diagnosis_engines.py)
