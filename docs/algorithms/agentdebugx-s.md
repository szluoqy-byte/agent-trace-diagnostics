# AgentDebugX-S 算法架构

AgentDebugX-S 用于业务失败轨迹的检测、根因定位与恢复建议，参与 Fast、Standard 和 Deep。上游将诊断组织为 Detect → Attribute → Recover，之后可通过 Rerun 验证修复。工作台从固定提交集成 0.5.2 源码，运行 HeuristicAnalyzer、DeepDebugAnalyzer 和 DeepDebugRecovery。 [AgentDebugX 论文](https://arxiv.org/abs/2607.18754) · [固定上游提交](https://github.com/AgentDebugX/AgentDebugX/tree/e180ac2e46e4c1e468336526f67ad122ecaf34ff) · [源码校验清单](../../backend/tracelens/_vendor/agentdebugx/UPSTREAM.json)

## 原始阶段与服务侧改动

引擎适配层将公共消息转成 `AgentTrajectory` 和 `step-N` 事件，保留 Agent 名、来源标识和已采集的父级关系。GDEClaw 适配器在事件转换前处理 ZIP 和已入库的历史 JSONL，移除已核对的快照前缀，将重复工具块回指到历史步骤，保留当前工具状态。此步骤不调用模型。回归核对事件数量、错误证据和每条事件的正文。 [公共输入](shared.md#2-任务分流与分析输入) · [事件适配](../../backend/tracelens/diagnosis/engines/agentdebugx/runner.py) · [输入回归](../../backend/tests/test_gdeclaw_archive.py)

| 阶段 | 原始算法 | AgentDebugX-S 当前实现 |
| --- | --- | --- |
| Detect · 错误检测 | 框架支持规则、模型评审和其他检测器。 | **接入范围。** 调用上游规则检测器，将发现作为可被推翻的先验线索传给 DeepDebug。 [运行入口](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py) |
| Attribute · 历史参照 | DeepDebug 可选检索一条历史案例，也可向提示词传入参考答案。 | **接入范围。** 采用上游默认关闭的选项，输入由当前轨迹、任务目标和规则发现组成。 [DeepDebug 源码](../../backend/tracelens/_vendor/agentdebugx/agentdebug/diagnose/profiles/deepdebug.py) |
| Attribute · 全局读取 | All-at-Once 从全局轨迹提出候选 A。 | **改造提示词。** 通过模板钩子选择语言，保留事件 ID、步骤号和输出结构。 [模板补丁](../../backend/tracelens/_vendor/agentdebugx/PROMPT_TEMPLATES.patch) |
| Attribute · 结构化排查 | 多 Agent 使用 Cascade，单 Agent 使用 Bisect，逐步缩小区间并提出候选 B。 | **改造提示词。** 区间判断和最终候选选择分别提供中文模板。路由与取样沿用上游。 [排查源码](../../backend/tracelens/_vendor/agentdebugx/agentdebug/diagnose/attribute/moe.py) |
| Attribute · 交叉裁决 | 两个候选一致或只有一个有效时按规则选步，分歧时比较两个候选附近的事件。 | **改造提示词。** 中文裁决沿用上游的局部窗口与 JSON 契约。此处比较的是 DeepDebug 内部候选 A/B。 [裁决源码](../../backend/tracelens/_vendor/agentdebugx/agentdebug/diagnose/attribute/moe.py) |
| Attribute · 最终解释 | 围绕已选事件生成摘要、引文和建议，校验事件引用，必要时从该事件提供回退引文。 | **改造提示词。** 中文覆盖根因解释、证据线索和回退文案。 [中英文模板](../../backend/tracelens/diagnosis/engines/agentdebugx/prompts.py) |
| Recover 与 Rerun | Recover 提供方案，Rerun 从检查点分支执行并评估修复。 | **接入范围。** 调用 `DeepDebugRecovery.suggest` 保存只读方案。业务 Agent 的分支执行与修复验收由业务侧处理。 [恢复建议入口](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py) |

## 新增的事后验收线索

启发式检测结束后，有偏差说明的失败轨迹通过 DeepDebug 原生 `prior_findings` 增加一条无步骤的线索。在渲染先验提示时，工作台追加完整的独立验收上下文，避免原生证据字段截断说明。模型按轨迹复核线索，原生检测发现和事件流仍保持原样。复用已有归因请求。 [工作台运行边界](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py) · [公共输入](shared.md#2-任务分流与分析输入)

## 新增的结果校验

两个检查都复用当前运行的数据，无额外模型调用。

| 新增步骤 | 处理方式 |
| --- | --- |
| 归因完成后的模型响应可用性检查 | DeepDebug 返回回退结果且全程未收到可解析 JSON 时，提示可识别的模型失败原因。检查复用已收到的响应。 [运行校验](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py) |
| 报告层的引文二次定位 | 先按事件 ID 回指轨迹步骤并匹配原文。首次未命中时，允许只在同一步用唯一的空白等价匹配恢复真实引文与字符偏移。 [引文定位与报告投影](../../backend/tracelens/diagnosis/engines/agentdebugx/runner.py) |

## 工作台根因核对

在 Recover 完成并校验报告后、综合与复核前，[生产入口](../../backend/tracelens/diagnosis/root_baseline.py)核对全局判断的步号和事件标识，读取本路候选假设与对应原文。Fast、单路、标准和深度共用同一判断。首选分歧且缺少直接依据时可触发一次[原文复查](../../backend/tracelens/evaluation/causal_selection.py)，标准和深度与 CHIEF-S 共用。其他调用条件见[公共核对](shared.md#工作台根因定位-r107)。改选后清除旧修复建议，原件继续保留。见[单次运行回放](../root-step-production.md)。

[候选读取](../../backend/tracelens/evaluation/step_selection.py)在 Recover 后检查本路最终裁定的执行异常。若有匹配该步输出或错误状态的原文，保留最终裁定作为前序位置，避免把同一次初读同时当作前序位置和辅助依据。缺少匹配时沿用原有全局读取判断。此处无模型调用。见[执行事件与归责边界](shared.md#执行事件与归责边界)及[业务回放](../root-step-execution-review.md)。

## 离线全局候选对照

仅在[单路离线选步实验](shared.md#单路离线选步实验)中，归因完成后、综合选步前调用 [agentdebugx](../../backend/tracelens/evaluation/step_selection.py)。读取 `official_output.audit` 中的 `global_read`。要求步骤为原轨迹范围内的整数、`event_id` 与 `step-N` 一致、消息为非空且允许归责的助手动作。否则保留有效的原裁决。无可用位置时返回空。复用已有中间结果，不调用模型，不改变 Detect、Attribute、Recover 的运行或业务报告。

按相同输入分别核对原版、原裁决和改选的精确命中率、纠正与丢失。事件不匹配、步骤 0 和不可归责动作见[单元测试](../../backend/tests/test_step_selection.py)。分组及成本见[对照报告](../root-step-comparison.md)。

在后续 [R14 离线核验](shared.md#原始动作核验实验)中，先保留全局选择、原裁决和事件身份一致的结构探测。多次查工具后形成的回复若有定点核验支持，才检查是否应从后续动作回到该决定。有竞争证据或仅发现别的代码改动时保护全局选择。原位置缺解释可触发一次原文核验，不接收其他引擎的解释。[选步代码](../../backend/tracelens/evaluation/event_selection.py) · [逐轮得失](../root-step-p0.md)

[R27 离线动作排序](shared.md#离线动作排序)接在上述 R14 投影之后。用本路全局分析、结构探测和裁决位置补充候选。区分检索、提案与有副作用的提交，避免将后续兑现重复判为新的错误。仅当本路假设同时满足步骤和事件身份要求时才复用理由。导航有歧义时可共用一次原文核验，新位置缺解释时按不同动作补查一次。原生阶段和线上投影保持原样。[选步与解释入口](../../backend/tracelens/evaluation/intervention_policy.py) · [统一步骤及严格解释评测](../root-step-development.md)

[R50 离线证据复查与选步保护](shared.md#离线证据复查与选步保护)在本路 R14 投影后核对原版主选与全局阅读，后者必须同时匹配事件身份与步骤。两份本路报告都可用时，保护已获支持的原生判断。仅在有可改变结果的分歧时触发一次共用原文复查。假设解释必须能回到对应动作。选中步骤没有解释，或两次本路分析位置相同却缺引文时，可按步骤复用一次补证。线上阶段和历史投影不变。[选步与解释入口](../../backend/tracelens/evaluation/causal_selection.py) · [统一步号与解释验收](../root-step-replay.md)

[R61 离线动作归属修正](shared.md#动作归属修正)从本路 R50 主选检查同一执行动作、受核验的最近一次提案与已确认的写入。改选时清空原解释，双路只在本路和 CHIEF-S 的有效主选中取舍。判步不请求模型，只在新步无可复用解释时按步补证。R64 至 R71 的离线重排仅用于训练内检验。[归属入口](../../backend/tracelens/evaluation/action_owner.py) · [分区验证](../root-step-replay.md)

[离线因果链与候选召回](shared.md#离线因果链与候选召回)在 R61 单路投影后、综合前运行。本路沿用全局分析与原有辅助候选。独立核对调用后的回复是否首次解释了多份结果，避免把同一次使用结果的回复和执行分别当成两票。双路综合仍限本路与 CHIEF-S。[R107](../../backend/tracelens/evaluation/chain_recall.py) 仅在符合条件时按轨迹共享一次时间线复查，改判后缺少解释才定点补查。[R124](../../backend/tracelens/evaluation/response_owner.py) 以本地执行记录检查新位置，仅对已改判且缺成对引文的步骤尝试补证。按统一步号核算精确命中，候选覆盖和严格解释单列。[训练与自验](../root-step-recall.md)

## 轨迹输入适配

**改造 · [OTel 消息核验](shared.md#各来源的诊断正文)。** Detect 前，`to_agentdebugx` 将本轮请求写入 `goal`。重复采集的回复生成一个事件，`metadata.source_refs` 同时保留模型与外层位置。无额外模型调用。[输入回归](../../backend/tests/test_otel_projection.py)

**新增 · 线性历史检查。** 在 Detect 前的[公共检查](../../backend/tracelens/diagnosis/input.py)拒绝将无法还原串行历史的调用索引生成事件。该检查不调用模型。每次诊断均按当前实现运行，重复输入通过[引擎回归](../../backend/tests/test_engine_cache.py)核对实际请求次数。事件保留 `agent_framework_description` 提供的框架说明，不读取 TrajDebug-S 的压缩和候选过滤策略。[引擎边界验证](../../backend/tests/test_diagnosis_boundaries.py)

**改造 · 原生事件转换。** Detect 前，[`to_agentdebugx`](../../backend/tracelens/diagnosis/engines/agentdebugx/runner.py) 从可见消息和[来源事实](../../backend/tracelens/trajectories/diagnosis_sources.py)直接生成事件，不再经过 TrajDebug 的 Unified 校验。来源声明的事件类别优先，缺失时按消息角色映射。转换不调用模型。[隔离与扩展验证](../../backend/tests/test_engine_inputs.py)

Langfuse 复用[公共观测映射](shared.md#各来源的诊断正文)，无额外模型调用。Detect 前通过 `to_agentdebugx` 核对事件正文、所属 Agent 和工具观测 ID，确保可回查实际执行记录。[回归验证](../../backend/tests/test_langfuse.py)

DeepAgent 复用[公共证据处理](shared.md#deepagent-证据处理)。来源适配器按 span 类型区分模型返回、Agent 步骤、工具结果与其他观测。通用消息中的 `tool` 角色也承载网关和检查记录，不能据此推断发生了工具执行。验证事件类型、原始父步骤和正文映射。 [回归验证](../../backend/tests/test_deepagent.py)

**改造 · [各来源的诊断正文](shared.md#各来源的诊断正文)。** 在 Detect 前核对每个事件的 input 或 output 与统一正文逐步一致，保留原事件类型及父事件关系。 无额外模型调用。[样本验证](../diagnostic-content-review.md)

## 运行、结果与验证

[隔离运行器](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py)将网络重试统一放在[公共请求层](shared.md#3-引擎运行)。服务明确拒绝输出预留或上下文时可下调预留并重发同一份消息。上游的模型参数兼容性切换保留。认证、权限或限流失败后，当前运行后续模型调用不重复请求该连接。已截断、被过滤或拒绝的回答不计为有效诊断。[传输回归](../../backend/tests/test_model_resilience.py) · [引擎级验证](../../backend/tests/test_diagnosis_engines.py)

[公共归因核验](shared.md#归因核验与下游使用)位于单路或多路综合结果生成后、工作台报告保存前。[编排器](../../backend/tracelens/diagnosis/orchestrator.py)附加核对原因与原步骤编号，不改变本引擎选步，不增加模型请求。[验证](../../backend/tests/test_quality.py)检查提示和人工结论优先。读取 R107 结论时默认推荐采用，只有[四类风险](../../backend/tracelens/diagnosis/review_risks.py)触发建议复核。单路、补查改选和成员缺席不单独触发。原步骤、原解释与模型用量保持不变。[复核风险回归](../../backend/tests/test_review_risks.py) · [配对验证](../diagnosis-review-risks.md)

本引擎参与轻量综合时，读取结果还会[核对其他候选与主因的关系](../../backend/tracelens/diagnosis/attribution_resolution.py)。同一执行链上的其他因素可从结论跳转到原文。只影响展示和复核建议，单路选步、综合选步及解释保持不变，无新增模型请求。[关系规则](shared.md#归因核验与下游使用) · [同报告回放](../diagnosis-attribution-resolution.md)

[离线结论推荐评测](shared.md#离线结论推荐评测)在本路及综合报告完成后复用已保存证据。位置、解释、运行阶段和模型用量保持不变。候选未启用。

[共性挖掘](../../backend/tracelens/workflows/discovery/scope.py)核对本引擎回指的步骤和原文。存在可核验且未解决的归因冲突时，复核原因列出相关步骤，归组仅采用能支持最终关键步骤的引文。[纳入回归](../../backend/tests/test_discovery.py)

- **恢复推演后的详情展示。** [AgentDebugX-S 详情](../../frontend/src/features/diagnosis/AgentDebugXDetails.tsx)读取 `audit` 的全局判断、结构排查和交叉裁决。仅当裁决明确为一致且两路步骤和最终定位相符时合并显示。诊断发现与 `engine_detection` 的规则线索分列。恢复建议展示目标、指令、潜在副作用与审批要求，无额外模型调用，不执行重试。[详情回归](../../frontend/src/features/diagnosis/EngineReport.test.tsx)核对分歧、一致、缺少裁决、步骤 0 与单项恢复建议。
- 隔离进程校验源码与模板补丁。英语使用上游模板。模型输出预算同时受任务设置和上游阶段约束。报告保留原生检测、诊断报告及证据定位结果。 [源码加载](../../backend/tracelens/diagnosis/engines/agentdebugx/source.py) · [公共模型与任务执行](shared.md#3-引擎运行)
- 变更模板、IR 或上游版本时，核对阶段请求的语言、步骤映射、唯一引文及部分失败的结果。功能回归使用模型替身。 [引擎回归](../../backend/tests/test_diagnosis_engines.py) · [归档回归](../../backend/tests/test_gdeclaw_archive.py) · [依赖与接入参考](../agentdebugx.md)
