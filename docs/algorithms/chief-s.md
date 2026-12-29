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

## 轨迹输入适配

**改造 · [OTel 消息核验](shared.md#各来源的诊断正文)。** 子任务划分前，`to_chief` 将本轮请求写入 `question`。`history` 保留预加载对话及其 `judgable` 提示，回复只占一个步骤。无额外模型调用。[输入回归](../../backend/tests/test_otel_projection.py)

**新增 · 线性历史检查。** 在子任务划分前的[公共检查](../../backend/tracelens/diagnosis/input.py)拒绝把存在歧义的并发调用强行编成执行历史。该检查发生在结果缓存查询之前，无模型调用。`history` 保留已有的 `judgable` 提示，CHIEF-S 不据此硬性过滤候选，也不使用 TrajDebug-S 的压缩标记。[引擎边界验证](../../backend/tests/test_diagnosis_boundaries.py)

**改造 · 执行历史转换。** 子任务划分前，[`to_chief`](../../backend/tracelens/diagnosis/engines/chief/runner.py) 从可见任务、消息和[来源事实](../../backend/tracelens/trajectories/diagnosis_sources.py)直接生成执行历史，不再经过 TrajDebug 的 Unified 校验。优先使用来源标明的 Agent，无归属时按角色及观测类型区分 Agent 动作、工具与其他观测。转换不调用模型。[隔离与扩展验证](../../backend/tests/test_engine_inputs.py)

Langfuse 复用[公共观测映射](shared.md#各来源的诊断正文)，无额外模型调用。子任务划分前通过 `to_chief` 核对历史顺序和父调用关系。父调用只记录了最终输出时，不把早先的子步骤指向未来的答复。[回归验证](../../backend/tests/test_langfuse.py)

DeepAgent 复用[公共证据处理](shared.md#deepagent-证据处理)，保留 span 类型和已采集的父步骤。检查每步正文、角色及父步骤引用，分段和归因逻辑保持不变。 [回归验证](../../backend/tests/test_deepagent.py)

**改造 · [各来源的诊断正文](shared.md#各来源的诊断正文)。** 在子任务划分前核对 history 的 content、顺序与所属角色，工具结果不可提前出现在请求步骤。 无额外模型调用。[样本验证](../diagnostic-content-review.md)

## 运行、结果与验证

六阶段的[模型调用](../../backend/tracelens/diagnosis/engines/chief/runner.py)使用[公共请求层](shared.md#3-引擎运行)的等待与重试预算。网关明确拒绝上下文或输出预留时，保留本阶段全部消息和步骤，最多 3 次下调预留。出现 `length`、`max_tokens` 或 `max_output_tokens` 时停止解析该回答，保留阶段的失败原因。核对重发前后的输入与其他引擎结果，见[传输回归](../../backend/tests/test_model_resilience.py)和[CHIEF 回归](../../backend/tests/test_chief.py)。

[公共归因核验](shared.md#归因核验与下游使用)位于单路或多路综合结果生成后、工作台报告保存前。[编排器](../../backend/tracelens/diagnosis/orchestrator.py)附加核对原因与原步骤编号，不改变本引擎选步，不增加模型请求。[验证](../../backend/tests/test_quality.py)检查提示、免复核限制和人工结论优先。

[共性挖掘](../../backend/tracelens/workflows/discovery/scope.py)可采用 CHIEF-S 与最终关键步骤一致且能回查的原文引用。即使其他引擎缺少该步的原文，仍可纳入并保留对应的复核提示。[纳入回归](../../backend/tests/test_discovery.py)

- **阶段 6 后的详情展示。** [CHIEF-S 详情](../../frontend/src/features/diagnosis/ChiefDetails.tsx)按投影后的关键步骤匹配候选，命中时置顶并列出数据来源、数据使用、可恢复性和受影响步骤。未确定步骤时沿用原顺序。因果回溯按步骤区间打开对应子任务，只展示报告中的依赖和数据流，不按排列顺序补边。可逐段查看 `stage_output` 原文，无额外模型调用。[详情回归](../../frontend/src/features/diagnosis/EngineReport.test.tsx)核对候选顺序、无效步骤、空边、长任务列表与原文预览。
- 服务端异步运行六个阶段。英文使用适配后的上游提示，中文有六阶段独立模板。报告保存各阶段原始回复、因果图、候选和最终结论。 [中英文提示](../../backend/tracelens/diagnosis/engines/chief/prompts.py) · [公共模型与缓存](shared.md#3-引擎运行)
- 详情页显示候选分数，高为大于等于 0.8，中为大于等于 0.5 且小于 0.8，余下数值为低。工作台综合候选的置信度来自独立的跨引擎分析。 [候选展示](../../frontend/src/features/diagnosis/ChiefDetails.tsx) · [跨引擎综合](../../backend/tracelens/diagnosis/synthesis.py)
- 各阶段都带完整的 CHIEF 诊断历史。阶段 2、5、6 等还会带阶段中间产物，因此不同运行中后续报文可能大小不同。网关返回 HTTP 413 时该引擎结束，可从日志按 `job_id` 对比 `stage` 和 `request_bytes`。 [运行日志](../operational-logging.md)
- 回归覆盖中英文六阶段、区间容错与二次失败、证据唯一命中、部分引擎失败以及多路综合。 [CHIEF 回归](../../backend/tests/test_chief.py)
