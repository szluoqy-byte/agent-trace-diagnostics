# TRACE-S 算法架构

TRACE-S 对业务成功轨迹评估执行效率与异常恢复，独立于 Fast、Standard、Deep 的失败归因。实现依据 TRACE 论文和工作台实际采集契约编写，报告记录 `paper_adaptation` 来源。论文的完整范围还包含推理幻觉与证据一致性。 [TRACE 论文第 3 节](https://arxiv.org/html/2510.02837#S3) · [过程评估运行器](../../backend/tracelens/diagnosis/engines/trace/runner.py)

## 原始阶段与服务侧改动

| 阶段 | 论文方法 | TRACE-S 当前实现 |
| --- | --- | --- |
| 轨迹建模 | 将 ReAct 轨迹表示为思考、工具动作和观察的有序步骤，末步记录最终答案。 | **输入适配。** 从 DeepAgent、OTel GenAI、GDEClaw 的调用视图读取工具、入参、结果、时序和异常信号。评估证据保留原始调用 ID 及可用的诊断步骤映射。 [证据库](../../backend/tracelens/diagnosis/engines/trace/evidence.py) |
| 构建证据库 | 将工具结果随执行过程累积，为之后的评价保留可用证据。 | **按预算取证。** 从整条轨迹优先保留异常和同一 Agent 的后续动作，优先选同工具的后续处理，再用具备入参和结果的调用填充，最多纳入 32 条工具调用。GDEClaw ZIP 先读索引再展开入选正文，归并同一工具报文内经核验重复的字段，保留各次调用及异常状态。缺失、截断与未展开分别进入覆盖统计。 [证据库及选取策略](../../backend/tracelens/diagnosis/engines/trace/evidence.py) |
| 识别最终交付 | 用终局答案与证据全集评估哪些工具动作对得到答案有贡献。 | **从已采集数据确认交付。** GDEClaw 优先从根 Agent 的 `trace.completed.data.messages` 回查本轮 assistant 消息，也可采用完成事件显式的 `output` 或 `structured_output`。DeepAgent 和 OTel 优先读取根 Agent 的显式输出。回退到实际模型或 assistant 输出时核对本轮归属与后续工具活动。可核验的交付包含文本、结构化结果或已采集文件元数据。 [最终交付识别](../../backend/tracelens/diagnosis/engines/trace/delivery.py) |
| 执行效率 | 用模型选择支持最终答案所需的最小证据子集，以必要证据占比度量效率。 | **按工具调用核对冗余。** 前提是识别到最终交付，且每个候选的入参和返回值完整可核对。模型仅列出可明确判定为冗余的调用与证据。全覆盖且任务目标、交付完整时，分数为 `1 − 冗余调用数 / 已评估调用数`。部分覆盖时保留发现和覆盖数，分数留空。 [评估与计分](../../backend/tracelens/diagnosis/engines/trace/runner.py) |
| 推理与证据一致性 | 逐步检查 Agent 的思考是否能由已有证据支持，识别无依据的判断。 | **论文的第三项评估维度。** 工作台发布执行效率与异常恢复两个维度。 [TRACE 三个评估指标](https://arxiv.org/html/2510.02837#S3.SS3) |
| 异常恢复 | 工具不可用时，评估紧接的行动是否识别异常并采取合理替代策略。 | **从真实异常关联恢复动作。** 支持采集到的状态码、结束原因和报文异常信号。恢复候选以实际时序与 Agent 作用域约束，允许同工具重试、替代工具或可核验的后续交付作为证据。报告逐项展示恢复合理、可改进、证据不足或未纳入评估。所有已知异常均可评估时，分数为 `恢复合理数 / 已评估异常数`。 [候选与时间关系](../../backend/tracelens/diagnosis/engines/trace/evidence.py) · [覆盖与计分](../../backend/tracelens/diagnosis/engines/trace/runner.py) |

## 运行、结果与验证

- 规则层生成可评估候选，证据缺失时仍返回覆盖信息。存在候选时，通过一次中英文 JSON 评审同时处理两个维度。工作台校验输出结构、候选范围和引用关系；空内容、截断或校验失败时允许一次纠正请求。每项发现均可跳回对应调用。 [评估提示词](../../backend/tracelens/diagnosis/engines/trace/prompts.py) · [模型调用与校验](../../backend/tracelens/diagnosis/engines/trace/runner.py)
- 过程报告保存各维度覆盖、交付来源、建议和模型消耗。结果缓存隔离证据版本、轨迹和模型配置。历史报告显示各次保存的评估结果。 [结果缓存](../../backend/tracelens/diagnosis/caching.py)
- 回归覆盖长轨迹异常取样、恢复状态、交付归属、工具之后仍继续执行、归档引用和证据覆盖，验证范围为功能行为。 [过程评估回归](../../backend/tests/test_trace_quality.py) · [GDEClaw ZIP 回归](../../backend/tests/test_gdeclaw_archive.py)
