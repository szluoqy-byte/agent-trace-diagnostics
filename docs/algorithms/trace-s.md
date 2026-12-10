# TRACE-S 算法架构

TRACE-S 对业务成功轨迹评估执行效率与异常恢复，独立于 Fast、Standard、Deep 的失败归因。实现依据 TRACE 论文和工作台实际采集契约编写，报告记录 `paper_adaptation` 来源。论文的完整范围还包含推理幻觉与证据一致性。 [TRACE 论文第 3 节](https://arxiv.org/html/2510.02837#S3) · [过程评估运行器](../../backend/tracelens/diagnosis/engines/trace/runner.py)

## 原始阶段与服务侧改动

引擎从公共调用视图读取工具入参、返回值、时序和异常信号，向报告提供原始调用 ID 与可用的诊断步骤映射。 [公共输入](shared.md#2-任务分流与分析输入) · [过程证据适配](../../backend/tracelens/diagnosis/engines/trace/evidence.py)

| 阶段 | 论文方法 | TRACE-S 当前实现 |
| --- | --- | --- |
| 轨迹建模与证据库 | ReAct 轨迹包含有序的思考、工具动作和观察，末步给出答案。工具返回按执行过程累积为证据。 | **改造。** 从整条轨迹优先保留异常和同一 Agent 的后续动作，优先选同工具的后续处理，再用具备入参和结果的调用填充，最多纳入 32 条工具调用。缺失、截断与未展开分别进入覆盖统计。 [证据选取](../../backend/tracelens/diagnosis/engines/trace/evidence.py) |
| 执行效率 | 用模型选择支持最终答案所需的最小证据子集，以必要证据占比度量效率。 | **改造。** 在可核验的最终交付和完整工具报文基础上，模型指出明确冗余的调用并引用证据。全覆盖且任务目标、交付完整时，分数为 `1 − 冗余调用数 / 已评估调用数`。部分覆盖时保留发现和覆盖数，分数留空。 [评估与计分](../../backend/tracelens/diagnosis/engines/trace/runner.py) |
| 异常恢复 | 工具不可用时，评估紧接的行动是否识别异常并采取合理替代策略。 | **改造。** 真实异常可来自状态码、结束原因和报文。以实际时序和 Agent 作用域筛选后续动作，可使用同工具重试、替代工具或后续交付作为证据。仅在全部已知异常均可评估时计算 `恢复合理数 / 已评估异常数`。 [候选与时间关系](../../backend/tracelens/diagnosis/engines/trace/evidence.py) · [异常计分](../../backend/tracelens/diagnosis/engines/trace/runner.py) |
| 推理与证据一致性 | 逐步检查 Agent 的思考是否能由已有证据支持，识别无依据的判断。 | **接入范围。** 工作台采用论文中的执行效率与异常恢复两个维度。 [TRACE 三个评估指标](https://arxiv.org/html/2510.02837#S3.SS3) |

## 新增的交付与评估核验

| 新增步骤 | 处理方式 | 模型调用 |
| --- | --- | --- |
| 评估前的最终交付识别 | GDEClaw 优先从根 Agent 的 `trace.completed.data.messages` 回查本轮 assistant 消息，也可使用完成事件的显式 `output` 或 `structured_output`。DeepAgent 和 OTel 优先使用根 Agent 的显式输出。回退到模型或 assistant 输出时，核对当前轮次和后续工具活动。 [交付识别](../../backend/tracelens/diagnosis/engines/trace/delivery.py) | 无。 |
| 评估前的证据分批 | 证据 JSON 超过 16 KiB 或评估对象超过 6 个时，将异常恢复和执行效率分别分批。每批最多 6 个对象，继续按字节数分拆，直到单对象批次。恢复优先保留同工具后续动作、其他后续动作及有时序关系的交付，每个异常最多 4 条候选引用。效率批次携带目标、交付和预算内的前序同工具调用。原始轨迹选样仍最多 32 条工具调用。 [分批实现](../../backend/tracelens/diagnosis/engines/trace/assessment.py) | 单批评估一次。 |
| 模型结果的格式与引用校验 | 分别记录 JSON 解析、结构、候选、引用和恢复覆盖问题。有效条目直接保留，只针对尚未核验的对象补评。整批响应为空、截断或无法解析时，重发该批。 [逐项核验](../../backend/tracelens/diagnosis/engines/trace/assessment.py) | 每批最多追加一次格式纠正请求。 |
| 评估后的覆盖与证据投影 | 报告区分已评估、证据不足、选样未纳入和模型未返回有效结论。覆盖不足时不计算总体分数。所有已请求的对象都无有效结果时，作业失败以支持重试。有有效结果时保留证据链接和使用量。 [报告输出](../../backend/tracelens/diagnosis/engines/trace/runner.py) | 无。 |

## 运行、结果与验证

- `trace-s-v4` 使用中英文 v2 提示词。小批证据可一次评估两个维度。模型每次生成的输出上限仍取任务上限与 4096 的较小值。模型失败造成的部分报告不复用结果缓存，采样覆盖不足且计划内评估完成的报告仍可缓存。 [评估提示词](../../backend/tracelens/diagnosis/engines/trace/prompts.py) · [公共模型与缓存](shared.md#3-引擎运行)
- 回归覆盖 1021 步合成长轨迹的分批预算、只补漏项和错引、保留已验证结果与部分报告不缓存，也覆盖短轨迹、交付归属、归档引用和证据覆盖。 [过程评估回归](../../backend/tests/test_trace_quality.py) · [GDEClaw ZIP 回归](../../backend/tests/test_gdeclaw_archive.py)
