# CHIEF-S 算法架构

CHIEF-S 在 Standard 和 Deep 等级定位业务失败的关键步骤。CHIEF 论文以分层因果图为基础，用子任务虚拟 Oracle 辅助回溯，并依据反事实分析归因。固定上游脚本把该方法组织为六次分阶段提示调用。CHIEF-S 以固定脚本为实现基线，保留由模型生成子任务、因果关系和最终归因的流程。 [CHIEF 论文](https://arxiv.org/html/2602.23701#S4) · [固定上游脚本](https://github.com/Mr-Capybara/CHIEF/blob/2b47170c41913c8bdea34397f7d52c65360dcef9/CHIEF.py) · [源码校验清单](../../backend/tracelens/_vendor/chief/UPSTREAM.json)

## 原始阶段与服务侧改动

| 阶段 | 原始算法 | CHIEF-S 当前实现 |
| --- | --- | --- |
| 输入 | 上游批处理读取任务问题和轨迹历史，支持实验参考答案。 | **输入适配。** 从公共轨迹生成 `question` 和 `history`，保留 `stepN`、角色、原始操作、可诊断标记与可用的 Agent、父步关系。在线输入使用任务目标和已采集记录。 [CHIEF 运行器](../../backend/tracelens/diagnosis/engines/chief/runner.py) |
| 1 · 子任务分解 | 从轨迹得到连续子任务、每段的成功标准、证据和循环信息。上游可检索案例作为分段参考。 | **移除检索依赖并校验区间。** 提示要求首段从 0 开始、末段覆盖最后一步，使用闭区间纳入上下文和工具步骤。解析支持常见同义格式，如单步、`step` 前缀、不同横线与 Markdown 包裹。校验失败时加入纠正指令再调用一次，仍不完整则结束该引擎。 [阶段与解析](../../backend/tracelens/_vendor/chief/pipeline.py) · [重试编排](../../backend/tracelens/diagnosis/engines/chief/runner.py) |
| 2 · 子任务间因果关系 | 为相邻子任务建立依赖边，分析数据从何产生、如何被下游消费，以及潜在失效。 | **沿用相邻依赖结构。** 基于已验证的分段继续推理，提供中文提示词并保留原有字段和枚举。 [六阶段实现](../../backend/tracelens/_vendor/chief/pipeline.py) · [中文模板](../../backend/tracelens/diagnosis/engines/chief/prompts.py) |
| 3 · Agent 与步骤数据流 | 在每个子任务内识别实际参与的 Agent，概括其行动、观察和结果，识别步骤间数据流。 | **沿用结构，适配 Agent 与操作字段。** 中文提示要求根据轨迹可见信息总结行为，沿用既有子任务名称和步骤 ID。 [中文模板](../../backend/tracelens/diagnosis/engines/chief/prompts.py) |
| 4 · 子任务内的 Agent 因果关系 | 推断子任务内 Agent 之间的依赖与潜在失败，再把相邻子任务边、Agent 边和子任务数据组装为因果图。 | **沿用依赖结构和图组装。** 中文提示沿用上游标签、依赖枚举和作用范围。 [因果边与图组装](../../backend/tracelens/_vendor/chief/pipeline.py) |
| 5 · 候选失败步骤 | 结合图中的循环、数据传递、可恢复性和影响，生成可疑子任务、Agent 与步骤。 | **调整短轨迹提示与候选校验。** 只有至少五步的轨迹才要求生成至少五个候选。下游只接收编号落在有效轨迹范围内的候选。 [候选解析和过滤](../../backend/tracelens/diagnosis/engines/chief/runner.py) |
| 6 · 关键失败归因 | 将历史、因果图和候选交给模型，选择最应承担终局失败责任的 Agent 和步骤。 | **扩展输出契约与原文回查。** 允许步骤为 `null`，新增 `Evidence Quote JSON` 供模型给出同一步骤的原文，根因 Agent、步骤行和解释是可解析结果的必要字段。若最终编号缺失或越界，只有引文唯一命中已有候选步骤时才补齐报告步骤。 [最终解析](../../backend/tracelens/_vendor/chief/pipeline.py) · [报告投影](../../backend/tracelens/diagnosis/engines/chief/runner.py) |

## 运行、结果与验证

- 服务端异步调用 OpenAI 兼容接口。英文使用适配后的上游提示，中文有六阶段独立模板，两种语言统一限制输出字段、枚举和原始步骤编号。保存各阶段原始回复、因果图、候选和最终结论。 [运行器](../../backend/tracelens/diagnosis/engines/chief/runner.py) · [中英文提示](../../backend/tracelens/diagnosis/engines/chief/prompts.py)
- 详情页显示候选分数，高为大于等于 0.8，中为大于等于 0.5 且小于 0.8，余下数值为低。工作台综合候选的置信度来自独立的跨引擎分析。 [候选展示](../../frontend/src/features/diagnosis/ChiefDetails.tsx) · [跨引擎综合](../../backend/tracelens/diagnosis/synthesis.py)
- 各阶段都带完整的 CHIEF 诊断历史。阶段 2、5、6 等还会带阶段中间产物，因此不同运行中后续报文可能大小不同。首次和重新生成共用六阶段流程，后者跳过结果缓存。网关返回 HTTP 413 时该引擎结束，可从日志按 `job_id` 对比 `stage` 和 `request_bytes`。 [运行日志](../operational-logging.md) · [结果缓存](../../backend/tracelens/diagnosis/caching.py)
- 回归覆盖中英文六阶段、区间容错与二次失败、证据唯一命中、部分引擎失败以及多路综合。 [CHIEF 回归](../../backend/tests/test_chief.py)
