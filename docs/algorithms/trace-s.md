# TRACE-S 算法架构

TRACE-S 对业务成功轨迹评估执行效率与异常恢复，独立于 Fast、Standard、Deep 的失败归因。实现依据 TRACE 论文和工作台实际采集契约编写，报告记录 `paper_adaptation` 来源。论文的完整范围还包含推理幻觉与证据一致性。 [TRACE 论文第 3 节](https://arxiv.org/html/2510.02837#S3) · [过程评估运行器](../../backend/tracelens/diagnosis/engines/trace/runner.py)

## 原始阶段与服务侧改动

引擎通过来源适配器提供的过程证据接口读取调用、时序、异常信号和最终交付，按评估预算选取工具正文。报告保留原始调用 ID 与可用的诊断步骤映射。两种 [AMS 来源](shared.md#1-轨迹接入与来源映射) 在证据选取前提取工具返回和退出码，缺失或截断的返回不计入完整候选。此步骤不调用模型。[验证用例](../../backend/tests/test_ams.py) [公共输入](shared.md#2-任务分流与分析输入) · [过程证据适配](../../backend/tracelens/diagnosis/engines/trace/evidence.py)

| 阶段 | 论文方法 | TRACE-S 当前实现 |
| --- | --- | --- |
| 轨迹建模与证据库 | ReAct 轨迹包含有序的思考、工具动作和观察，末步给出答案。工具返回按执行过程累积为证据。 | **改造。** 按 `32、64、128、256……` 取严格超过工具调用总数一半的最小档位。优先保留异常和同一 Agent 的后续动作，再用具备入参和结果的调用填充。GDEClaw 在此预算内按需读归档正文，使用已有的归档解析器回查 blob 和同一轨迹内更早且唯一的消息引用。模型证据省略采集耗时，保留调用先后、业务报文、失败状态及可用的退出码。正文和引用不可用单独统计。 [证据选取](../../backend/tracelens/diagnosis/engines/trace/evidence.py) |
| 执行效率 | 用模型选择支持最终答案所需的最小证据子集，以必要证据占比度量效率。 | **改造。** 在可核验的最终交付和完整工具报文基础上，模型指出明确冗余的调用并引用证据。全覆盖且任务目标、交付完整时，分数为 `1 − 冗余调用数 / 已评估调用数`。部分覆盖时保留发现和覆盖数，分数留空。 [评估与计分](../../backend/tracelens/diagnosis/engines/trace/runner.py) |
| 异常恢复 | 工具不可用时，评估紧接的行动是否识别异常并采取合理替代策略。 | **改造。** 真实异常可来自状态码、结束原因和报文。以实际时序和 Agent 作用域筛选后续动作，可使用同工具重试、替代工具或后续交付作为证据。仅在全部已知异常均可评估时计算 `恢复合理数 / 已评估异常数`。 [候选与时间关系](../../backend/tracelens/diagnosis/engines/trace/evidence.py) · [异常计分](../../backend/tracelens/diagnosis/engines/trace/runner.py) |
| 推理与证据一致性 | 逐步检查 Agent 的思考是否能由已有证据支持，识别无依据的判断。 | **接入范围。** 工作台采用论文中的执行效率与异常恢复两个维度。 [TRACE 三个评估指标](https://arxiv.org/html/2510.02837#S3.SS3) |

## GDEClaw ZIP 工具采样调整

在生成评估批次之前，`gdeclaw-tool-evidence-v6` 优先保留异常和同一 Agent 的后续动作。其余名额按入参和结果是否齐备分组，先取完整组。每组约一半名额保留连续的早期调用，便于核对相邻重试，其余沿剩余序列等距取样，兼顾收尾动作。若异常已占满预算，尾部覆盖不作保证。采样本身不调用模型，实际评估请求数取决于可用正文和组批结果。

工具结果去掉已识别的采集时间和文本块 ID，保留工具调用 ID、业务字段和执行信号。未读取、超长、不可用及模型未核验仍分别统计。每次运行按当前规则准备工具证据。 [工具选择与证据](../../backend/tracelens/diagnosis/engines/trace/evidence.py) · [实测与限制](../gdeclaw-evidence-review.md)

## 新增的交付与评估核验

**新增 · 动态拆分。** [批次评估](../../backend/tracelens/diagnosis/engines/trace/assessment.py)在初次评估或纠正收到上下文超限，或多对象结果被截断时，对剩余候选二分重发。单个异常与其后续参考调用作为同一对象保留。单对象输入仍超限时跳过该对象并继续其他批次。未评估数量继续写入 `model_unassessed`，受影响的维度不生成完整分数。一项有效结论也未获得时明确失败。[拆分和覆盖回归](../../backend/tests/test_workflow_resilience.py)

| 新增步骤 | 处理方式 | 模型调用 |
| --- | --- | --- |
| 评估前的最终交付识别 | GDEClaw 优先从根 Agent 的 `trace.completed.data.messages` 核验本轮唯一的 assistant 消息。对于累积快照，从尾部按需展开消息块，使用最后一次工具请求或结果之后的正文和交付件。完成事件也可提供显式 `output` 或 `structured_output`。交付缺失或无法读取时，可从本轮最近的模型终态回退，并核对结束原因、后续动作和工具状态。DeepAgent 和 OTel 优先使用根 Agent 的显式输出。 [交付核验](../../backend/tracelens/trajectories/quality_delivery.py) · [归档交付](../../backend/tracelens/trajectories/gdeclaw/quality.py) | 无。 |
| 评估前的证据分批 | 证据 JSON 超过 16 KiB 或评估对象超过 6 个时，将异常恢复和执行效率分别分批。每批最多 6 个对象，继续按字节数分拆，直到单对象批次。效率候选可携带完整的长入参和返回，只要单对象加任务目标和最终交付后仍在证据预算内。预算外的正文保留预览供定位。恢复和前序对照可使用标明截断的短片段。 [分批实现](../../backend/tracelens/diagnosis/engines/trace/assessment.py) | 单批评估一次。 |
| 模型结果的格式与引用校验 | 接受裸 JSON 或完整包在单个 Markdown 围栏中的 JSON，随后校验结构、候选及证据引用。有效条目保留，只补评待核验对象。首次响应仍无法解析且含多个对象时，将该批拆成两半分别补评。空响应、截断和其余校验失败沿用一次纠正请求。 [逐项核验](../../backend/tracelens/diagnosis/engines/trace/assessment.py) | 拆批时最多追加两次生成，各补评批次执行一次。 |
| 评估后的覆盖与证据投影 | 效率报告分别展示全轨迹覆盖率和本轮候选完成率，记录尝试读取、预算未读、预览截断、归档正文或引用不可用，以及模型未核验和补评后仍无法解析的对象数。正文不可用与预览截断同时出现时归入正文不可用。覆盖不足时不计算总体分数。全无有效评估时标记作业失败，有有效结果时保留证据链接和使用量。 [报告输出](../../backend/tracelens/diagnosis/engines/trace/runner.py) | 无。 |

## 轨迹输入适配

**改造 · [OTel 消息核验](shared.md#各来源的诊断正文)。** 组批前，[OTel 交付读取](../../backend/tracelens/trajectories/span_quality.py)排除重复的外层副本。若唯一的无父级 Agent 仅标记时间且状态允许，可从其时间范围内唯一、经双重记录核实的独立模型调用读取交付。仍校验失败状态、异常结束和后续工具动作。该来源取证版本为 `otel-tool-evidence-v4`。无额外模型调用。[输入回归](../../backend/tests/test_otel_projection.py)

**新增 · 证据读取边界。** 在成功轨迹分流后、评估组批前，`open_quality_source` 按来源注册的 `quality` 打开本次证据上下文。来源提供工具索引、Agent 作用域、原始调用与步骤映射、交付及工具正文读取方式。引擎保留采样预算、异常恢复候选、评估组批、引用核验和计分。来源读取不调用模型，档案在证据库生成后关闭。 [过程证据接口](../../backend/tracelens/trajectories/quality_evidence.py) · [交付核验](../../backend/tracelens/trajectories/quality_delivery.py) · [评估候选](../../backend/tracelens/diagnosis/engines/trace/evidence.py)

| 证据来源 | 读取与核验 |
| --- | --- |
| [Langfuse](../../backend/tracelens/trajectories/adapters/langfuse_adapter.py) | `langfuse-tool-evidence-v1` 在评估前从 `TOOL` 观测提取执行证据，模型提出的工具请求不计作已执行。优先核对根 Agent 的交付。无法确定串行历史时禁止用最后完成的模型调用推断交付。无额外模型请求。[验证](../../backend/tests/test_langfuse.py) |
| [通用调用](../../backend/tracelens/trajectories/quality_evidence.py) | 新格式提供 `AdapterSource.calls` 即可复用默认逻辑。根 Agent 显式交付优先，否则核对同一作用域的最后一次模型输出。工具后续活动可以否决模型输出。优先使用可比较的时间，缺失时使用映射步骤的起止顺序。仅有消息、未采集调用时不推断工具证据。 |
| [DeepAgent](../../backend/tracelens/trajectories/span_quality.py) | 复用[工具返回关联](shared.md#deepagent-证据处理)，排除空工具网关，关联可核对的工具返回。解码序列化 parts，空列表、纯步骤标志和游离子 Agent 输出不构成主任务交付。 |
| [OTel GenAI](../../backend/tracelens/trajectories/span_quality.py) | 从 GenAI 属性读取工具调用及结果，按最近用户输入、消息索引与 span 引用核对回复所属轮次。与 DeepAgent 一样，异常 HTTP 状态与错误类型记录在 execution，缺失的结果仍按缺失处理，根 Agent 明确失败时停止回退。 |
| [GDEClaw](../../backend/tracelens/trajectories/gdeclaw/quality.py) | 通过同一归档读取器按需展开交付、引用和入选工具报文，保留事件顺序。引擎先按索引计算采样范围，未入选工具的正文不展开。 |

**新增 · 非线性来源核验。** 在[选取交付和构建恢复候选](../../backend/tracelens/trajectories/span_quality.py)前读取[统一执行模型](../trajectory-dsl.md)。OTel 出现并发分支、历史改写、多个输出候选或缺失对话时，交付只接受能覆盖本次相关调用且输出唯一的根 Agent。独立分支或多个未选定输出分别标为 `ambiguous_scope` 和 `ambiguous_output`。缺少可核验交付时不评估冗余，仍保留工具异常。恢复只关联有相同直接父调用且时间不重叠的后续工具。DeepAgent 使用带有两处来源的观察事件，不增加虚构的工具 span。GDEClaw 使用事件序号与调用生命周期关联。上述步骤在请求模型前完成，不增加模型请求。

原有串行样本的提示词、计分方法和调用引用保持兼容。每轮独立执行的规则见[公共运行层](shared.md#3-引擎运行)。验证覆盖工具报文与执行信号分离、回复所属轮次、交付回退限制、恢复候选、引用位置，以及新格式无时间戳时的步骤排序。 [来源扩展回归](../../backend/tests/test_adapter_registry.py) · [过程证据回归](../../backend/tests/test_trace_quality.py) · [DeepAgent 回归](../../backend/tests/test_deepagent.py) · [OTel 回归](../../backend/tests/test_otel_genai.py) · [样本验证](../diagnostic-content-review.md)

## 运行、结果与验证

[质量看板](../../backend/tracelens/quality/projection.py)在读取报告时仅汇总已完成且有得分的工具效率和异常恢复维度，分别显示覆盖数。缺少评估不补零，不改变 TRACE-S 的判分或模型请求。[覆盖口径测试](../../backend/tests/test_quality.py)

- `trace-s-v8` 使用中英文 v3 提示词，要求模型按可见片段取证。小批证据可一次评估两个维度。模型每次生成的输出上限取任务上限与 4096 的较小值。每次评估按本轮输入和覆盖范围独立生成报告。[重复执行回归](../../backend/tests/test_engine_cache.py)
- 交付回归覆盖累积快照、外置消息块、受控模型回退、跨轮和后续工具活动。 [评估提示词](../../backend/tracelens/diagnosis/engines/trace/prompts.py) · [公共模型与缓存](shared.md#3-引擎运行) · [输入回归](../../backend/tests/test_gdeclaw_archive.py)
- 回归覆盖档位边界、1021 步合成长轨迹的定向补评，以及 114 次调用的 GDEClaw 归档。归档测试核对读取 64 次正文、完整保留可装入批次的长报文、解析有效引用，以及区分缺失引用和超预算正文。 [过程评估回归](../../backend/tests/test_trace_quality.py) · [GDEClaw ZIP 回归](../../backend/tests/test_gdeclaw_archive.py)
