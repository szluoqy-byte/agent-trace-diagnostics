# CHIEF-S 算法架构

CHIEF-S 在 Standard 和 Deep 等级定位业务失败的关键步骤。CHIEF 论文以分层因果图为基础，用子任务虚拟 Oracle 辅助回溯，并依据反事实分析归因。固定上游脚本把该方法组织为六次分阶段提示调用。CHIEF-S 以固定脚本为实现基线，保留由模型生成子任务、因果关系和最终归因的流程。 [CHIEF 论文](https://arxiv.org/html/2602.23701#S4) · [固定上游脚本](https://github.com/Mr-Capybara/CHIEF/blob/2b47170c41913c8bdea34397f7d52c65360dcef9/CHIEF.py) · [源码校验清单](../../backend/tracelens/_vendor/chief/UPSTREAM.json)

## 原始阶段与服务侧改动

**新增 · 事后验收上下文。** 失败轨迹填写偏差说明后，六个阶段均在现有模型提示词尾部附加独立的验收观察。子任务分解与后续因果分析可围绕验收问题组织排查，步骤编号及引文仅从执行历史核验。输入的 `question`、`history` 和原生参考答案位置保持原样。复用已有阶段请求。 [CHIEF 运行器](../../backend/tracelens/diagnosis/engines/chief/runner.py) · [公共输入](shared.md#2-任务分流与分析输入)

引擎适配层从公共输入生成 `question` 和 `history`，保留 `stepN`、角色、原始操作、可诊断标记与可用的 Agent、父步关系。GDEClaw 适配器在生成执行历史前处理 ZIP 和已入库的历史 JSONL，压缩重复上下文，按事件分配正文预算。此步骤不调用模型。回归逐项核对执行历史的步骤数量、顺序和业务证据。 [公共输入](shared.md#2-任务分流与分析输入) · [CHIEF 输入适配](../../backend/tracelens/diagnosis/engines/chief/runner.py) · [输入回归](../../backend/tests/test_gdeclaw_archive.py)

| 阶段 | 原始算法 | CHIEF-S 当前实现 |
| --- | --- | --- |
| 1 · 子任务分解 | 从轨迹得到连续子任务、每段的成功标准、证据和循环信息。上游可检索案例作为参考。 | **改造。** 移除检索依赖，以真实任务和轨迹替代上游可选的检索案例与实验参考答案。提示要求用闭区间，从 0 连续覆盖到末步。解析兼容单步、`step` 前缀、不同横线及 Markdown 包裹。 [阶段与解析](../../backend/tracelens/_vendor/chief/pipeline.py) |
| 2 · 子任务间因果关系 | 为相邻子任务建立依赖边，分析数据如何产生、如何被下游消费，以及潜在失效。 | **沿用结构，改造提示词。** 中文保留原有字段与枚举。 [六阶段实现](../../backend/tracelens/_vendor/chief/pipeline.py) |
| 3 · Agent 与步骤数据流 | 在每个子任务内识别实际参与的 Agent，概括行动、观察和结果，识别步骤间数据流。 | **沿用结构，改造提示词。** 中文要求基于轨迹可见信息，沿用子任务名和步骤号。 [中文模板](../../backend/tracelens/diagnosis/engines/chief/prompts.py) |
| 4 · 子任务内的 Agent 因果关系 | 推断任务内 Agent 依赖与潜在失败，将子任务边、Agent 边和子任务数据组装为因果图。 | **沿用图组装，改造提示词。** 中文保留原有依赖枚举和作用范围。 [因果边与图组装](../../backend/tracelens/_vendor/chief/pipeline.py) |
| 5 · 候选失败步骤 | 结合循环、数据传递、可恢复性和影响，生成可疑子任务、Agent 与步骤。 | **改造短轨迹提示。** 只有至少五步的轨迹才要求生成至少五个候选。 [候选阶段](../../backend/tracelens/_vendor/chief/pipeline.py) |
| 6 · 关键失败归因 | 将历史、因果图和候选交给模型，选择最应承担终局失败责任的 Agent 和步骤。 | **改造输出契约。** 步骤允许为 `null`。增加 `Evidence Quote JSON` 字段，用于提供同一步骤的原文。根因 Agent、步骤行和解释是可解析结果的必要字段。 [最终解析](../../backend/tracelens/_vendor/chief/pipeline.py) |

## 新增的校验和回退步骤

| 新增步骤 | 处理方式 | 模型调用 |
| --- | --- | --- |
| 阶段 1 后的区间校验与纠正 | 检查区间是否从 0 至末步连续覆盖。失败后加入明确纠正指令，仍不完整则结束该引擎。 | 仅校验失败时重做一次阶段 1。 |
| 阶段 5 后的候选编号过滤 | 阶段 6 只接收编号落在实际轨迹范围内的候选。 | 无。 |
| 阶段 6 后的引文回指 | 最终编号缺失或越界时，只有引文唯一命中已有候选的原文才补齐报告步骤。 | 无。 |

三个步骤分别在 CHIEF-S 编排与报告投影中执行。 [校验与报告代码](../../backend/tracelens/diagnosis/engines/chief/runner.py)

## 工作台根因核对

在阶段 6 报告校验后、综合与复核前，[生产入口](../../backend/tracelens/diagnosis/root_baseline.py)利用候选错误、影响范围和来源边核对责任动作，复用该位置的数据问题说明前须检查来源。首选分歧且无充分直接证据时可与 AgentDebugX-S 共用一次[原文复查](../../backend/tracelens/evaluation/causal_selection.py)。其他调用和改选后的证据重绑定见[公共核对](shared.md#工作台根因定位-r107)。候选影响分保留在原报告。见[单次运行回放](../root-step-production.md)。

阶段 6 后，[步骤视图](../../backend/tracelens/diagnosis/root_input.py)让明确可定位的执行事件进入本路候选。调用请求和后续中断有分歧时，[本路核对](../../backend/tracelens/diagnosis/root_baseline.py)检查原文双引文和父子调用关系，沿用现有扫描，不追加专用模型请求。六阶段的依赖分析和影响分保持不变。见[执行事件与归责边界](shared.md#执行事件与归责边界)及[业务回放](../root-step-execution-review.md)。

## 轨迹输入适配

**改造 · [OTel 消息核验](shared.md#各来源的诊断正文)。** 子任务划分前，`to_chief` 将本轮请求写入 `question`。`history` 保留预加载对话及其 `judgable` 提示，回复只占一个步骤。无额外模型调用。[输入回归](../../backend/tests/test_otel_projection.py)

**新增 · 线性历史检查。** 在子任务划分前的[公共检查](../../backend/tracelens/diagnosis/input.py)拒绝把存在歧义的并发调用强行编成执行历史。该检查不调用模型。每次诊断均按当前实现运行，重复输入通过[引擎回归](../../backend/tests/test_engine_cache.py)核对实际请求次数。`history` 保留已有的 `judgable` 提示，CHIEF-S 不据此硬性过滤候选，也不使用 TrajDebug-S 的压缩标记。[引擎边界验证](../../backend/tests/test_diagnosis_boundaries.py)

**改造 · 执行历史转换。** 子任务划分前，[`to_chief`](../../backend/tracelens/diagnosis/engines/chief/runner.py) 从可见任务、消息和[来源事实](../../backend/tracelens/trajectories/diagnosis_sources.py)直接生成执行历史，不再经过 TrajDebug 的 Unified 校验。优先使用来源标明的 Agent，无归属时按角色及观测类型区分 Agent 动作、工具与其他观测。转换不调用模型。[隔离与扩展验证](../../backend/tests/test_engine_inputs.py)

Langfuse 复用[公共观测映射](shared.md#各来源的诊断正文)，无额外模型调用。子任务划分前通过 `to_chief` 核对历史顺序和父调用关系。父调用只记录了最终输出时，不把早先的子步骤指向未来的答复。[回归验证](../../backend/tests/test_langfuse.py)

DeepAgent 复用[公共证据处理](shared.md#deepagent-证据处理)，保留 span 类型和已采集的父步骤。检查每步正文、角色及父步骤引用，分段和归因逻辑保持不变。 [回归验证](../../backend/tests/test_deepagent.py)

**改造 · [各来源的诊断正文](shared.md#各来源的诊断正文)。** 在子任务划分前核对 history 的 content、顺序与所属角色，工具结果不可提前出现在请求步骤。 无额外模型调用。[样本验证](../diagnostic-content-review.md)

## 运行、结果与验证

[单路离线选步实验](shared.md#单路离线选步实验)直接沿用已完成报告的步骤。无有效步和失败记录计入分母，不借用其他单路补齐。没有增加阶段、提示或模型请求。原版基线的来源、仅双方均有效时的对照及长轨迹表现见[对照报告](../root-step-comparison.md)。

后续 [R14 离线核验](shared.md#原始动作核验实验)接在第六阶段之后。保留本路有效的数据问题和影响分作为候选线索，共用原始轨迹的扫描、写入对照和交接核验。没有 CHIEF 专用的补写调用。若传递的是已确认的错误决定，可从执行结果回到有引文的来源动作。无有效主选时仍保留缺失。[选步代码](../../backend/tracelens/evaluation/event_selection.py) · [位置与解释评测](../root-step-p0.md)

[R27 离线动作排序](shared.md#离线动作排序)接在上述 R14 投影之后。加入本路数据问题、影响评分和源步特征。仅在问题归属当前动作或来源为空时复用该步解释。有效报告的空主选可以由已识别的操作补回，缺失报告保持缺失。导航有歧义时可共用一次原文核验，新位置缺解释时按不同动作补查一次。原生阶段和线上投影保持原样。[选步与解释入口](../../backend/tracelens/evaluation/intervention_policy.py) · [统一步骤及严格解释评测](../root-step-development.md)

[R50 离线证据复查与选步保护](shared.md#离线证据复查与选步保护)在本路 R14 投影后以可用原生判断为锚点，检查已核实的提议、后续执行与回执。存在有效分歧时可触发一次共用原文复查。不读取另两路选步。只允许责任源与所选步骤相容的数据问题补充解释。选中步骤没有解释，或两次本路分析位置相同却缺引文时，可按步骤复用一次补证。线上阶段和历史投影不变。[选步与解释入口](../../backend/tracelens/evaluation/causal_selection.py) · [统一步号与解释验收](../root-step-replay.md)

[R61 离线动作归属修正](shared.md#动作归属修正)在本路 R50 主选上核对回执、提案与写入。没有可用首选时不引入其他引擎的提案，原数据问题的说明不能直接挪到改选步。判步不请求模型，只在新步无可复用解释时按步补证。R64 至 R71 的离线重排仅用于训练内检验。[归属入口](../../backend/tracelens/evaluation/action_owner.py) · [分区验证](../root-step-replay.md)

[离线因果链与候选召回](shared.md#离线因果链与候选召回)在 R61 单路投影后、综合前运行。保留原有阶段和本路缺席条件。仅在本路可定位时引入原文时间线和执行关系，无法核对角色或位置时不借用另一引擎的说明。原版验证沿用归档六阶段核心的限制。[R107](../../backend/tracelens/evaluation/chain_recall.py) 仅在符合条件时按轨迹共享一次时间线复查，改判后缺少解释才定点补查。[R124](../../backend/tracelens/evaluation/response_owner.py) 以本地执行记录检查新位置，仅对已改判且缺成对引文的步骤尝试补证。按统一步号核算精确命中，候选覆盖和严格解释单列。[训练与自验](../root-step-recall.md)

六阶段的[模型调用](../../backend/tracelens/diagnosis/engines/chief/runner.py)使用[公共请求层](shared.md#3-引擎运行)的等待与重试预算。网关明确拒绝上下文或输出预留时，保留本阶段全部消息和步骤，最多 3 次下调预留。出现 `length`、`max_tokens` 或 `max_output_tokens` 时停止解析该回答，保留阶段的失败原因。核对重发前后的输入与其他引擎结果，见[传输回归](../../backend/tests/test_model_resilience.py)和[CHIEF 回归](../../backend/tests/test_chief.py)。

[公共归因核验](shared.md#归因核验与下游使用)位于单路或多路综合结果生成后、工作台报告保存前。[编排器](../../backend/tracelens/diagnosis/orchestrator.py)附加核对原因与原步骤编号，不改变本引擎选步，不增加模型请求。[验证](../../backend/tests/test_quality.py)检查提示和人工结论优先。读取 R107 结论时默认推荐采用，只有[四类风险](../../backend/tracelens/diagnosis/review_risks.py)触发建议复核。单路、补查改选和成员缺席不单独触发。原步骤、原解释与模型用量保持不变。[复核风险回归](../../backend/tests/test_review_risks.py) · [配对验证](../diagnosis-review-risks.md)

本引擎参与轻量综合时，读取结果还会[核对其他候选与主因的关系](../../backend/tracelens/diagnosis/attribution_resolution.py)。同一执行链上的其他因素可从结论跳转到原文。只影响展示和复核建议，单路选步、综合选步及解释保持不变，无新增模型请求。[关系规则](shared.md#归因核验与下游使用) · [同报告回放](../diagnosis-attribution-resolution.md)

[离线结论推荐评测](shared.md#离线结论推荐评测)在本路及综合报告完成后复用已保存证据。位置、解释、运行阶段和模型用量保持不变。候选未启用。

[共性挖掘](../../backend/tracelens/workflows/discovery/scope.py)可采用 CHIEF-S 与最终关键步骤一致且能回查的原文引用。其他引擎缺少该步原文时，最终解释和引文有效即可纳入。[纳入回归](../../backend/tests/test_discovery.py)

- **阶段 6 后的详情展示。** [CHIEF-S 详情](../../frontend/src/features/diagnosis/ChiefDetails.tsx)按投影后的关键步骤匹配候选，命中时置顶并列出数据来源、数据使用、可恢复性和受影响步骤。未确定步骤时沿用原顺序。因果回溯按步骤区间打开对应子任务，只展示报告中的依赖和数据流，不按排列顺序补边。可逐段查看 `stage_output` 原文，无额外模型调用。[详情回归](../../frontend/src/features/diagnosis/EngineReport.test.tsx)核对候选顺序、无效步骤、空边、长任务列表与原文预览。
- 服务端异步运行六个阶段。英文使用适配后的上游提示，中文有六阶段独立模板。报告保存各阶段原始回复、因果图、候选和最终结论。 [中英文提示](../../backend/tracelens/diagnosis/engines/chief/prompts.py) · [公共模型与任务执行](shared.md#3-引擎运行)
- 详情页显示候选分数，高为大于等于 0.8，中为大于等于 0.5 且小于 0.8，余下数值为低。R107 不把影响分转换成综合置信度，历史模型综合保留当时的支持度。 [候选展示](../../frontend/src/features/diagnosis/ChiefDetails.tsx) · [跨引擎综合](../../backend/tracelens/diagnosis/synthesis.py)
- 各阶段都带完整的 CHIEF 诊断历史。阶段 2、5、6 等还会带阶段中间产物，因此不同运行中后续报文可能大小不同。网关返回 HTTP 413 时该引擎结束，可从日志按 `job_id` 对比 `stage` 和 `request_bytes`。 [运行日志](../operational-logging.md)
- 回归覆盖中英文六阶段、区间容错与二次失败、证据唯一命中、部分引擎失败以及多路综合。 [CHIEF 回归](../../backend/tests/test_chief.py)
