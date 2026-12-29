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

## 轨迹输入适配

**改造 · [OTel 消息核验](shared.md#各来源的诊断正文)。** Detect 前，`to_agentdebugx` 将本轮请求写入 `goal`。重复采集的回复生成一个事件，`metadata.source_refs` 同时保留模型与外层位置。无额外模型调用。[输入回归](../../backend/tests/test_otel_projection.py)

**新增 · 线性历史检查。** 在 Detect 前的[公共检查](../../backend/tracelens/diagnosis/input.py)拒绝将无法还原串行历史的调用索引生成事件。该检查发生在结果缓存查询之前，无模型调用。事件保留 `agent_framework_description` 提供的框架说明，不读取 TrajDebug-S 的压缩和候选过滤策略。[引擎边界验证](../../backend/tests/test_diagnosis_boundaries.py)

**改造 · 原生事件转换。** Detect 前，[`to_agentdebugx`](../../backend/tracelens/diagnosis/engines/agentdebugx/runner.py) 从可见消息和[来源事实](../../backend/tracelens/trajectories/diagnosis_sources.py)直接生成事件，不再经过 TrajDebug 的 Unified 校验。来源声明的事件类别优先，缺失时按消息角色映射。转换不调用模型。[隔离与扩展验证](../../backend/tests/test_engine_inputs.py)

Langfuse 复用[公共观测映射](shared.md#各来源的诊断正文)，无额外模型调用。Detect 前通过 `to_agentdebugx` 核对事件正文、所属 Agent 和工具观测 ID，确保可回查实际执行记录。[回归验证](../../backend/tests/test_langfuse.py)

DeepAgent 复用[公共证据处理](shared.md#deepagent-证据处理)。来源适配器按 span 类型区分模型返回、Agent 步骤、工具结果与其他观测。通用消息中的 `tool` 角色也承载网关和检查记录，不能据此推断发生了工具执行。验证事件类型、原始父步骤和正文映射。 [回归验证](../../backend/tests/test_deepagent.py)

**改造 · [各来源的诊断正文](shared.md#各来源的诊断正文)。** 在 Detect 前核对每个事件的 input 或 output 与统一正文逐步一致，保留原事件类型及父事件关系。 无额外模型调用。[样本验证](../diagnostic-content-review.md)

## 运行、结果与验证

[隔离运行器](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py)将网络重试统一放在[公共请求层](shared.md#3-引擎运行)。服务明确拒绝输出预留或上下文时可下调预留并重发同一份消息。上游的模型参数兼容性切换保留。认证、权限或限流失败后，当前运行后续模型调用不重复请求该连接。已截断、被过滤或拒绝的回答不计为有效诊断。[传输回归](../../backend/tests/test_model_resilience.py) · [引擎级验证](../../backend/tests/test_diagnosis_engines.py)

[公共归因核验](shared.md#归因核验与下游使用)位于单路或多路综合结果生成后、工作台报告保存前。[编排器](../../backend/tracelens/diagnosis/orchestrator.py)附加核对原因与原步骤编号，不改变本引擎选步，不增加模型请求。[验证](../../backend/tests/test_quality.py)检查提示、免复核限制和人工结论优先。

[共性挖掘](../../backend/tracelens/workflows/discovery/scope.py)核对本引擎回指的步骤和原文。与其他引擎选步不同时，复核原因分别列出候选步骤，归组仅采用能支持最终关键步骤的引文。[纳入回归](../../backend/tests/test_discovery.py)

- **恢复推演后的详情展示。** [AgentDebugX-S 详情](../../frontend/src/features/diagnosis/AgentDebugXDetails.tsx)读取 `audit` 的全局判断、结构排查和交叉裁决。仅当裁决明确为一致且两路步骤和最终定位相符时合并显示。诊断发现与 `engine_detection` 的规则线索分列。恢复建议展示目标、指令、潜在副作用与审批要求，无额外模型调用，不执行重试。[详情回归](../../frontend/src/features/diagnosis/EngineReport.test.tsx)核对分歧、一致、缺少裁决、步骤 0 与单项恢复建议。
- 隔离进程校验源码与模板补丁。英语使用上游模板。模型输出预算同时受任务设置和上游阶段约束。报告保留原生检测、诊断报告及证据定位结果。 [源码加载](../../backend/tracelens/diagnosis/engines/agentdebugx/source.py) · [公共模型与缓存](shared.md#3-引擎运行)
- 变更模板、IR 或上游版本时，核对阶段请求的语言、步骤映射、唯一引文及部分失败的结果。功能回归使用模型替身。 [引擎回归](../../backend/tests/test_diagnosis_engines.py) · [归档回归](../../backend/tests/test_gdeclaw_archive.py) · [依赖与接入参考](../agentdebugx.md)
