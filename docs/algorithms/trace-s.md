# TRACE-S 算法架构

TRACE-S 对业务成功轨迹评估执行效率与异常恢复，独立于 Fast、Standard、Deep 的失败归因。实现依据 TRACE 论文和工作台实际采集契约编写，报告记录 `paper_adaptation` 来源。论文的完整范围还包含推理幻觉与证据一致性。 [TRACE 论文第 3 节](https://arxiv.org/html/2510.02837#S3) · [过程评估运行器](../../backend/tracelens/diagnosis/engines/trace/runner.py)

## 原始阶段与服务侧改动

引擎从公共调用视图读取工具入参、返回值、时序和异常信号，向报告提供原始调用 ID 与可用的诊断步骤映射。 [公共输入](shared.md#2-任务分流与分析输入) · [过程证据适配](../../backend/tracelens/diagnosis/engines/trace/evidence.py)

| 阶段 | 论文方法 | TRACE-S 当前实现 |
| --- | --- | --- |
| 轨迹建模与证据库 | ReAct 轨迹包含有序的思考、工具动作和观察，末步给出答案。工具返回按执行过程累积为证据。 | **改造。** 按 `32、64、128、256……` 取严格超过工具调用总数一半的最小档位。优先保留异常和同一 Agent 的后续动作，再用具备入参和结果的调用填充。GDEClaw 在此预算内按需读归档正文，使用已有的归档解析器回查 blob 和同一轨迹内更早且唯一的消息引用。模型证据省略采集耗时，保留调用先后、业务报文、失败状态及可用的退出码。正文和引用不可用单独统计。 [证据选取](../../backend/tracelens/diagnosis/engines/trace/evidence.py) |
| 执行效率 | 用模型选择支持最终答案所需的最小证据子集，以必要证据占比度量效率。 | **改造。** 在可核验的最终交付和完整工具报文基础上，模型指出明确冗余的调用并引用证据。全覆盖且任务目标、交付完整时，分数为 `1 − 冗余调用数 / 已评估调用数`。部分覆盖时保留发现和覆盖数，分数留空。 [评估与计分](../../backend/tracelens/diagnosis/engines/trace/runner.py) |
| 异常恢复 | 工具不可用时，评估紧接的行动是否识别异常并采取合理替代策略。 | **改造。** 真实异常可来自状态码、结束原因和报文。以实际时序和 Agent 作用域筛选后续动作，可使用同工具重试、替代工具或后续交付作为证据。仅在全部已知异常均可评估时计算 `恢复合理数 / 已评估异常数`。 [候选与时间关系](../../backend/tracelens/diagnosis/engines/trace/evidence.py) · [异常计分](../../backend/tracelens/diagnosis/engines/trace/runner.py) |
| 推理与证据一致性 | 逐步检查 Agent 的思考是否能由已有证据支持，识别无依据的判断。 | **接入范围。** 工作台采用论文中的执行效率与异常恢复两个维度。 [TRACE 三个评估指标](https://arxiv.org/html/2510.02837#S3.SS3) |

## GDEClaw ZIP 工具采样调整

在生成评估批次之前，`gdeclaw-tool-evidence-v6` 优先保留异常和同一 Agent 的后续动作。其余名额按入参和结果是否齐备分组，先取完整组。每组约一半名额保留连续的早期调用，便于核对相邻重试，其余沿剩余序列等距取样，兼顾收尾动作。若异常已占满预算，尾部覆盖不作保证。采样本身不调用模型，实际评估请求数取决于可用正文和组批结果。

工具结果去掉已识别的采集时间和文本块 ID，保留工具调用 ID、业务字段和执行信号。未读取、超长、不可用及模型未核验仍分别统计。工具证据版本参与缓存键。 [工具选择与证据](../../backend/tracelens/diagnosis/engines/trace/evidence.py) · [实测与限制](../gdeclaw-evidence-review.md)

## 新增的交付与评估核验

| 新增步骤 | 处理方式 | 模型调用 |
| --- | --- | --- |
| 评估前的最终交付识别 | GDEClaw 优先从根 Agent 的 `trace.completed.data.messages` 核验本轮唯一的 assistant 消息。对于累积快照，从尾部按需展开消息块，使用最后一次工具请求或结果之后的正文和交付件。完成事件也可提供显式 `output` 或 `structured_output`。交付缺失或无法读取时，可从本轮最近的模型终态回退，并核对结束原因、后续动作和工具状态。DeepAgent 和 OTel 优先使用根 Agent 的显式输出。 [交付识别](../../backend/tracelens/diagnosis/engines/trace/delivery.py) | 无。 |
| 评估前的证据分批 | 证据 JSON 超过 16 KiB 或评估对象超过 6 个时，将异常恢复和执行效率分别分批。每批最多 6 个对象，继续按字节数分拆，直到单对象批次。效率候选可携带完整的长入参和返回，只要单对象加任务目标和最终交付后仍在证据预算内。预算外的正文保留预览供定位。恢复和前序对照可使用标明截断的短片段。 [分批实现](../../backend/tracelens/diagnosis/engines/trace/assessment.py) | 单批评估一次。 |
| 模型结果的格式与引用校验 | 接受裸 JSON 或完整包在单个 Markdown 围栏中的 JSON，随后校验结构、候选及证据引用。有效条目保留，只补评待核验对象。首次响应仍无法解析且含多个对象时，将该批拆成两半分别补评。空响应、截断和其余校验失败沿用一次纠正请求。 [逐项核验](../../backend/tracelens/diagnosis/engines/trace/assessment.py) | 拆批时最多追加两次生成，各补评批次执行一次。 |
| 评估后的覆盖与证据投影 | 效率报告分别展示全轨迹覆盖率和本轮候选完成率，记录尝试读取、预算未读、预览截断、归档正文或引用不可用，以及模型未核验和补评后仍无法解析的对象数。正文不可用与预览截断同时出现时归入正文不可用。覆盖不足时不计算总体分数。全无有效评估时标记作业失败，有有效结果时保留证据链接和使用量。 [报告输出](../../backend/tracelens/diagnosis/engines/trace/runner.py) | 无。 |

## 轨迹输入适配

DeepAgent 复用[公共证据处理](shared.md#deepagent-证据处理)，无额外模型调用。在 `build_from_calls` 建证据库时排除空工具网关，关联可核对的工具返回。在 [交付识别](../../backend/tracelens/diagnosis/engines/trace/delivery.py) 的 `span_delivery` 中解码序列化 parts，空列表、纯步骤标志和游离子 Agent 输出不构成主任务交付。根调用明确失败时停止回退。验证交付正文、来源、候选及冲突排除。使用独立 DeepAgent 证据缓存版本。 [代码入口](../../backend/tracelens/diagnosis/engines/trace/evidence.py) · [回归验证](../../backend/tests/test_deepagent.py)

**改造 · [三类轨迹的诊断正文](shared.md#三类轨迹的诊断正文)。** 在生成评估候选前，将 DeepAgent、OTel 工具 span 的异常 HTTP 状态与错误类型放在 execution，缺失结果仍按缺失处理。根 Agent 明确报错或仍在执行时阻止使用先前输出。核对结果正文与信号独立、异常恢复候选及最终交付。代码见[证据库](../../backend/tracelens/diagnosis/engines/trace/evidence.py)和[交付识别](../../backend/tracelens/diagnosis/engines/trace/delivery.py)。 无额外模型调用。[样本验证](../diagnostic-content-review.md)

## 运行、结果与验证

- `trace-s-v8` 使用中英文 v3 提示词，要求模型按可见片段取证。小批证据可一次评估两个维度。模型每次生成的输出上限取任务上限与 4096 的较小值。模型失败造成的部分报告不复用结果缓存，采样覆盖不足且计划内评估完成的报告仍可缓存。交付回归覆盖累积快照、外置消息块、受控模型回退、跨轮和后续工具活动。 [评估提示词](../../backend/tracelens/diagnosis/engines/trace/prompts.py) · [公共模型与缓存](shared.md#3-引擎运行) · [输入回归](../../backend/tests/test_gdeclaw_archive.py)
- 回归覆盖档位边界、1021 步合成长轨迹的定向补评，以及 114 次调用的 GDEClaw 归档。归档测试核对读取 64 次正文、完整保留可装入批次的长报文、解析有效引用，以及区分缺失引用和超预算正文。 [过程评估回归](../../backend/tests/test_trace_quality.py) · [GDEClaw ZIP 回归](../../backend/tests/test_gdeclaw_archive.py)
