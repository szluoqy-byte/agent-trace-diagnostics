# TrajDebug-S 算法架构

TrajDebug-S 在 Deep 等级定位业务失败的关键步骤。它沿用 TrajDebug 的错误触发检测、错误状态分类和因果归因。论文先构建多粒度轨迹视图，再执行这三项分析。固定提交将它们实现为五个执行阶段。 [TrajDebug 论文](https://arxiv.org/abs/2608.06346) · [固定上游提交](https://github.com/THU-KEG/TrajDebug/tree/5b04f98b1995ec758d9aba70940d17bb7d2d169b) · [源码校验清单](../../backend/tracelens/_vendor/trajdebug/UPSTREAM.json)

## 原始阶段与服务侧改动

Stage A 前，来源适配器按需准备证据，共享层将运行时输入加入首次可见的任务或消息。GDEClaw 适配器在这个阶段处理 ZIP 和历史 JSONL，按原位置展开消息块，对累积快照取差分，优先保留错误对应的工具入参、执行信号和末轮输出。此步骤不调用模型。 [公共输入与阶段标记](shared.md#2-任务分流与分析输入) · [归档回归](../../backend/tests/test_gdeclaw_archive.py)

| 阶段 | 原始算法 | TrajDebug-S 当前实现 |
| --- | --- | --- |
| Stage A · 多粒度压缩 | 按步骤生成 `th1`、`th2` 和 `th3`。短消息和部分机器输出可按上游规则跳过模型压缩。 | **沿用。** 按原生 `compress_role` 进入压缩流程。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_a_diagnosis.py) |
| Stage B · 错误触发 | 按 `judgable` 筛选，用当前步与不同粒度的历史识别错误承诺，输出错误引文及冲突依据。 | **沿用。** 当前步优先 `th1`，历史消息按压缩角色和距离选取。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_b_per_step.py) |
| C Phase 1 · 错误实例聚类 | 按被违反的对象将多个触发归入错误实例，输出实例与触发的关联。 | **沿用。** 工作台默认用普通文本，可启用上游强制 JSON 开关。两种模式都直接执行当前阶段。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_c_phase1_cluster.py) |
| C Phase 2 · 错误生命周期 | 逐实例判断承诺强度、有效起点、修复状态和终局影响。 | **沿用。** 修复状态及引用交给后续组装和报告投影。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_c_phase2_state.py) |
| C Phase 3 · 关键失败归因 | 组织终局相关候选，以 LLM 裁决和机械回退选出关键步骤，允许候选外的合法步骤。 | **沿用。** 上游最终结论随报告保存。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_c_phase3_assemble.py) |

**改造 · 中文运行时提示。** 五个阶段共用模型入口。英语使用上游提示词，中文在调用处加语言指令，保留原来的字段、枚举和分类术语。 [语言入口](../../backend/tracelens/model_runtime/prompt_language.py) · [阶段执行](../../backend/tracelens/diagnosis/engines/trajdebug/worker.py)

## 新增的事后验收上下文

失败轨迹填写偏差说明后，运行器在 Stage B 触发检测与 C Phase 3 关键归因的已有模型请求中附加独立验收段落。说明用于确定需要解释的偏差，触发和归因仍依赖原有步骤及原文。压缩、聚类和生命周期阶段继续消费上游输入和产物。说明随正式报告保存。 [TrajDebug 工作进程](../../backend/tracelens/diagnosis/engines/trajdebug/worker.py) · [公共输入](shared.md#2-任务分流与分析输入)

## 新增的报告后处理

下列步骤均使用现有产物完成，无额外模型调用。

| 新增步骤 | 处理方式 |
| --- | --- |
| Stage A 与 B 产物的证据核验 | 保存官方压缩视图，核对引文是否命中实际诊断输入中的消息或 Stage B 使用的压缩视图，记录命中位置和未定位项。生命周期引用也保留可定位的视图。 [引文定位](../../backend/tracelens/diagnosis/evidence.py) |
| Phase 2 产物的生命周期投影 | 将上游字段映射为已恢复、仍活跃、探索或状态未知等报告状态，并挂接修复、状态引文。 [报告投影](../../backend/tracelens/diagnosis/engines/trajdebug/report.py) |
| Phase 3 之后的无效关键步骤回指 | 直接采用合法步骤。若上游步骤指向不可诊断消息或编号无法直接映射，报告尝试回查最近一条可诊断的非用户消息。找不到时显示未确定，回指时保留原始预测与映射告警。 [选步投影](../../backend/tracelens/diagnosis/engines/trajdebug/report.py) |

## 工作台根因核对

在 Phase 3 报告生成后、综合与复核前，[生产入口](../../backend/tracelens/diagnosis/root_baseline.py)读取本次五阶段输出。保留上游统一步号，区分工具回执与显示时前移的动作。[复查计划](../../backend/tracelens/evaluation/step_selection.py)按写入、工具回复、实例触发与原判断的一致性，选择跳过、仅复查因果链或再加一次独立复查。[提示和输入](../../backend/tracelens/evaluation/step_review.py)限制在可见执行记录和事后偏差内。通用原文核对和解释请求见[工作台根因定位 R107](shared.md#工作台根因定位-r107)。改选后保留五阶段原件、触发和生命周期，重置失效的实例关联。用[工作台回放](../root-step-production.md)核查真实报告、改选和原文定位。

五阶段完成后，[因果链与独立复查](../../backend/tracelens/evaluation/step_review.py)会标出适配器允许定位的执行事件，提示模型区分主调用、辅助调用和已经恢复的尝试。[提案校验](../../backend/tracelens/evaluation/step_selection.py)只接受本步有效范围内的引文，工具日志中的代码不计作助手写入。沿用原复查计划和调用上限，五阶段提示不变。见[执行事件与归责边界](shared.md#执行事件与归责边界)及[业务回放](../root-step-execution-review.md)。

## 离线原文复查与改选

在[单路离线选步实验](shared.md#单路离线选步实验)中单独使用上游英文五阶段的 `official_output`。在 Phase 3 完成后、工作台综合选步前调用 [review_trajdebug](../../backend/tracelens/evaluation/step_selection.py)。以原生 `unified_critical_step` 为初始位置，读取 Agent 起点、触发点和可归责的原始动作。没有上游位置则放弃。此路径不修改五阶段、工作台中文模板或已有诊断。

| 顺序 | 选步依据 | 逻辑请求上限 |
| --- | --- | ---: |
| 有写操作 | 提取实现修改并区分复现、测试等辅助文件。初始位置及之前只有一处实现修改时可本地定位。多处修改优先核对有支持的步骤。若多次修改同一已知文件且全部早于初始位置，选更早版本需两种复查一致，否则取最后一次修改 | 多处实现修改时 2，其他 0 |
| 有工具结果后的回复 | 新用户回合重置计数。优先保留自身有触发记录的调用。若紧接工具答复、用户发言、调用，允许带线索的复查把位置改到有原文支持的那条答复。其他情况仅当累计工具返回最多的回复有至少两次结果且有同步触发证据，才以该回复替代原位置 | 需回查紧邻答复时 1，其他 0 |
| 其他对话 | Agent 起点与原位置相同时保留。起点更早且复查支持时优先采用。原位置有触发时限制独立复查单独改选。无触发时允许较早的有效提议，两种复查都指向前序时也会比较上游起点 | 一致时 0，有触发且无更早有效起点时 1，其他 2 |

[复查提示与输入](../../backend/tracelens/evaluation/step_review.py)区分独立阅读与附带触发点、候选和上次提名的复查，均不读取其他引擎的结果。分别按事件分配约 62,000 和 42,000 字符正文，保留长消息首尾。独立阅读序列化后超过 115,000 字符会跳过，带线索视图超过 480 步或 96,000 字符会跳过。每次请求最多使用任务配置与 4,096 的较小值。跳过、传输失败或无法解析均不产生该路提议。

模型提议需有具体故障、影响、合法动作和可在所选步原文中找到的至少 4 字符片段。引文存在不保证因果正确。按[回归测试](../../backend/tests/test_step_selection.py)检查引文、输入隔离、触发条件和改选后的证据边界。按[实验报告](../root-step-comparison.md)分别核对原版、原工作台及新投影，失败计未命中。

后续 [R14 离线核验](shared.md#原始动作核验实验)在上述改选之后执行。保留本路触发点、未修复起点、原生位置与两次复查的提议，和共享原始动作一起形成有界候选。对照真实写入及后续结果，检查被原样转发的决定，保留已被本路复查确认的修改。原位置缺少解释且共用核验尚未覆盖时，最多增加一次定点核验。没有成功的原报告时，其他引擎不得代填本路。[入口](../../backend/tracelens/evaluation/root_review.py) · [候选覆盖与最终命中](../root-step-p0.md) · [维护日志](../algorithm-optimization-log.md#exp-011-原始动作核验与同一步解释)

[R27 离线动作排序](shared.md#离线动作排序)接在上述 R14 投影之后。保留原因果链对交易答复的选择。出现真实改写、执行错误、明确停滞或导航证据时对照责任动作。仅使用上游计划实际启用的本路复查补充新解释。导航有歧义时可共用一次原文核验，新位置缺解释时按不同动作补查一次。原生阶段和线上投影保持原样。[选步与解释入口](../../backend/tracelens/evaluation/intervention_policy.py) · [统一步骤及严格解释评测](../root-step-development.md)

[R50 离线证据复查与选步保护](shared.md#离线证据复查与选步保护)在本路 R14 投影后比较实际写入与目标，保留原生因果链及已启用的复查。最终报告缺失时，先比对输入摘要与 Stage A 产物，只用本路有有效动机、动作和回执的记录恢复。局部证据不足且压缩索引齐全时可增加一次本路重放，缺失仍计错。另报禁止恢复时的敏感性结果。选中步骤没有解释，或两次本路分析位置相同却缺引文时，可按步骤复用一次补证。线上阶段和历史投影不变。[选步与解释入口](../../backend/tracelens/evaluation/causal_selection.py) · [统一步号与解释验收](../root-step-replay.md)

[R61 离线动作归属修正](shared.md#动作归属修正)使用本路 R50 位置核对执行回执。仅在前次空输出且两次计算主体一致时继续追溯。保留本路第一阶段恢复条件，三路综合不得因共享核验出现两次就改判。判步不请求模型，只在新步无可复用解释时按步补证。R64 至 R71 的离线重排仅用于训练内检验。[归属入口](../../backend/tracelens/evaluation/action_owner.py) · [分区验证](../root-step-replay.md)

[离线因果链与候选召回](shared.md#离线因果链与候选召回)在 R61 单路投影后、综合前运行。保留本路报告缺失时的原有恢复条件。中间的失败状态、触发动作和历史候选只为本路补位，不读取另外两路的步骤。没有有效首选时不凭时间线增加一票。[R107](../../backend/tracelens/evaluation/chain_recall.py) 仅在符合条件时按轨迹共享一次时间线复查，改判后缺少解释才定点补查。[R124](../../backend/tracelens/evaluation/response_owner.py) 以本地执行记录检查新位置，仅对已改判且缺成对引文的步骤尝试补证。按统一步号核算精确命中，候选覆盖和严格解释单列。[训练与自验](../root-step-recall.md)

## 轨迹输入适配

**改造 · [OTel 消息核验](shared.md#各来源的诊断正文)。** Stage A 前，`to_unified` 将本轮请求写入 `task_description`。预加载的历史助手消息保留原文并标记 `judgable=false`，避免把先前轮次当成本轮失败步骤。无额外模型调用。[输入回归](../../backend/tests/test_otel_projection.py)

**新增 · 线性历史检查。** 进入失败分支后，[公共入口](../../backend/tracelens/diagnosis/input.py)在准备证据前检查能否还原串行历史。若来源只提供调用索引，直接说明限制，不把索引当作模型对话。检查不调用模型。

**改造 · 原生输入转换。** Stage A 前由 [TrajDebug-S 输入适配器](../../backend/tracelens/diagnosis/engines/trajdebug/input.py) 调用 `to_unified`，将可见任务和消息转为上游 Unified，按白名单保留步骤、角色、正文、名称及判定和压缩标记。仅本引擎构造 `reward` 与空 `annotation`，校验接入轨迹的原生格式。旧评测脚本可继续使用原导入路径。转换不调用模型。[隔离与兼容性验证](../../backend/tests/test_engine_inputs.py)

**改造 · 压缩视图回查与关键步骤约束。** 兼容消息保留 `compress_role` 和 `judgable` 提示。Stage B 的引文回查在本引擎按焦点距离与压缩标记还原当时可见的视图，例如历史 OTel 工具结果优先使用 `th3`。报告投影和人工复核共用 `can_attribute`，排除用户消息及明确不可判定的步骤。规则仅用于本引擎，沿用本次运行的模型输出。[报告投影](../../backend/tracelens/diagnosis/engines/trajdebug/report.py) · [引文回归](../../backend/tests/test_citation_views.py) · [引擎边界验证](../../backend/tests/test_diagnosis_boundaries.py)

Langfuse 复用[公共观测映射](shared.md#各来源的诊断正文)，无额外模型调用。Stage A 前通过 `to_unified` 核对消息数与步骤顺序。采集的历史消息只作上下文，工具执行结果单独成步。[回归验证](../../backend/tests/test_langfuse.py)

DeepAgent 复用[公共证据处理](shared.md#deepagent-证据处理)，无额外模型调用。Stage A 之前按统一步骤传入异常、结束信号与重试引用，采集报错可进入可判定候选。核对 `to_unified` 的正文、步骤号与原始 span 映射，保留后续压缩与引用核验流程。 [回归验证](../../backend/tests/test_deepagent.py)

**改造 · [各来源的诊断正文](shared.md#各来源的诊断正文)。** 在 Stage A 前核对统一正文、运行时输入的首次可见步骤和证据编号，后续检测和归因阶段保持原逻辑。 无额外模型调用。[样本验证](../diagnostic-content-review.md)

## 运行、结果与验证

[公共归因核验](shared.md#归因核验与下游使用)位于单路或多路综合结果生成后、工作台报告保存前。[编排器](../../backend/tracelens/diagnosis/orchestrator.py)附加核对原因与原步骤编号，不改变本引擎选步，不增加模型请求。[验证](../../backend/tests/test_quality.py)检查提示和人工结论优先。读取 R107 结论时默认推荐采用，只有[四类风险](../../backend/tracelens/diagnosis/review_risks.py)触发建议复核。单路、补查改选和成员缺席不单独触发。原步骤、原解释与模型用量保持不变。[复核风险回归](../../backend/tests/test_review_risks.py) · [配对验证](../diagnosis-review-risks.md)

本引擎参与轻量综合时，读取结果还会[核对其他候选与主因的关系](../../backend/tracelens/diagnosis/attribution_resolution.py)。同一执行链上的其他因素可从结论跳转到原文。只影响展示和复核建议，单路选步、综合选步及解释保持不变，无新增模型请求。[关系规则](shared.md#归因核验与下游使用) · [同报告回放](../diagnosis-attribution-resolution.md)

[离线结论推荐评测](shared.md#离线结论推荐评测)在本路及综合报告完成后复用已保存证据。位置、解释、运行阶段和模型用量保持不变。候选未启用。

[复核原因](../../backend/tracelens/diagnosis/review_policy.py)读取已保存的触发点和实例生命周期证据，区分仅匹配压缩文本和缺少该步引用。当前综合结论只检查最终步骤的引文是否有效。旧版分级综合仍可查看各路引用缺口。其他引擎或综合分析在同一步有可核验原文时仍可参与共性问题归组。[纳入回归](../../backend/tests/test_discovery.py)

- **Phase 3 后的详情展示。** [TrajDebug-S 详情](../../frontend/src/features/diagnosis/TrajDebugDetails.tsx)按归因结果的 `critical_instance_id` 关联错误实例，再按 `trigger_ids` 对照错误行为与约束，优先展示同一步的触发点。显示有效起点、修复、终局关联及状态证据。只有 `llm_pick` 步骤与投影结果一致时才补充原生失败模式和判断依据。未关联实例时保留未确定状态。中文类别保留原始分类码。此处只读已保存结果，无额外模型调用。[实例与引用回归](../../frontend/src/features/diagnosis/EngineReport.test.tsx) · [复核与起点回归](../../frontend/src/features/diagnosis/Inspector.test.tsx)
- 独立 Python 进程运行五个阶段，保存输入、各阶段产物和用量。[工作进程](../../backend/tracelens/diagnosis/engines/trajdebug/worker.py)在构造上游模型前禁用阶段缓存，保留官方源码和各阶段模型触发条件。重复执行使用新的运行目录。终止时运行器回收子进程。[重复执行和终止验证](../../backend/tests/test_trajdebug.py)已保存的历史 TrajDebug 单路反馈可从原诊断报告查看及导出。 [运行器](../../backend/tracelens/diagnosis/engines/trajdebug/runner.py) · [公共模型与任务执行](shared.md#3-引擎运行) · [反馈流程](../feedback.md)
- **改造 · 五阶段请求保护。** [隔离适配层](../../backend/tracelens/diagnosis/engines/trajdebug/worker.py)在上游生成函数和模型接口之间接入[公共请求层](shared.md#3-引擎运行)。认证失败、网络重试耗尽或永久请求错误会阻止当前运行的后续传输，避免上游解析循环放大网络重试。明确拒绝上下文或输出预留时，可用较低预留重发同一份消息。输出预算受本次任务配置约束。截断、空内容、拒答和过滤结果不作为有效输出。阶段最终仍有空结果时保留失败记录，其他独立引擎继续运行。[五阶段回归](../../backend/tests/test_trajdebug.py) · [认证失败回归](../../backend/tests/test_workflow_resilience.py)
- **改造 · 模型超时边界。** 工作台的 Phase 1–3 由 HTTP 客户端控制请求超时，公共层的并发排队和临时限流等候可以跨过原先的阶段计时器，随后继续同一次模型调用。 [阶段执行](../../backend/tracelens/diagnosis/engines/trajdebug/worker.py) · [跨引擎限流回归](../../backend/tests/test_model_rate_limit.py)
- 无效关键步回指在 200 条 RSI 精简版记录中改善了训练集和开发集命中，留出集、跨域集命中持平。GDEClaw 输入压缩与去重有本地回归记录，尚无对应的真实模型准确率复测结果。离线试验和未采用项见维护日志。 [优化与回滚记录](../algorithm-optimization-log.md) · [RSI 评分口径](../rsi-evaluation.md) · [阶段回归](../../backend/tests/test_trajdebug.py) · [归档回归](../../backend/tests/test_gdeclaw_archive.py)
