# TrajDebug-S 算法架构

TrajDebug-S 在 Deep 等级定位业务失败的关键步骤。它沿用 TrajDebug 的错误触发检测、错误状态分类和因果归因。论文先构建多粒度轨迹视图，再执行这三项分析。固定提交将它们实现为五个执行阶段。 [TrajDebug 论文](https://arxiv.org/abs/2608.06346) · [固定上游提交](https://github.com/THU-KEG/TrajDebug/tree/5b04f98b1995ec758d9aba70940d17bb7d2d169b) · [源码校验清单](../../backend/tracelens/_vendor/trajdebug/UPSTREAM.json)

## 原始阶段与服务侧改动

| 阶段 | 原始算法 | TrajDebug-S 当前实现 |
| --- | --- | --- |
| 输入 | 检测器读取统一 JSON，消息携带步骤编号、角色和可选的诊断、压缩路由。 | **输入适配。** DeepAgent、OTel GenAI、GDEClaw 共用轨迹契约，按 Agent 首次可见的步骤加入运行时输入。GDEClaw ZIP 在进入检测器前按事件类型提取正文，预算优先分给异常附近和结尾步骤。同一作用域的重复证据回指完整纳入的先前步骤，保留步骤编号与字段定位。 [统一输入](../../backend/tracelens/diagnosis/input.py) · [GDEClaw 证据投影](../../backend/tracelens/diagnosis/gdeclaw_input.py) |
| Stage A · 多粒度压缩 | 按步骤生成 `th1`、`th2` 和 `th3`。短消息和部分机器输出可按上游规则跳过模型压缩。产物供后续阶段选取。 | **沿用压缩器。** 保留适配层提供的 `compress_role`，统一接入语言、模型配置和阶段缓存。报告层保留上游生成的压缩视图。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_a_diagnosis.py) |
| Stage B · 错误触发 | 按 `judgable` 筛选，使用当前步与不同粒度的历史上下文识别错误承诺，要求引用错误原文及冲突依据。 | **沿用检测器，补齐证据定位。** 用报告中保存的压缩视图复现检测器的引用范围。当前步优先 `th1`，历史消息按压缩角色和距离选取。工作台分别保存原消息、上游压缩视图的命中位置，以及未定位引用。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_b_per_step.py) · [证据定位](../../backend/tracelens/diagnosis/evidence.py) |
| C Phase 1 · 错误实例聚类 | 按被违反的对象将多个触发归入错误实例，输出实例与触发的关联。 | **沿用聚类器。** 默认用普通文本调用模型，可启用上游的强制 JSON 开关。两种模式使用各自的阶段缓存。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_c_phase1_cluster.py) |
| C Phase 2 · 错误生命周期 | 逐实例判断承诺强度、有效起点、修复状态和是否影响终局。 | **沿用状态标注器，投影报告状态。** 工作台由上游字段推导已恢复、仍活跃、探索或状态未知，并挂接修复与状态引文。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_c_phase2_state.py) |
| C Phase 3 · 关键失败归因 | 从与终局有关的错误实例组织候选，使用上游 LLM 裁决及机械回退得到关键步骤。上游可返回候选外的合法步骤。 | **沿用裁决，补齐报告选步。** 直接采用合法步骤。若上游编号指向不可诊断消息，或编号无法直接映射且仍可向前回查，报告尝试回指最近一条可诊断的非用户消息。找不到时保留未确定状态。工作台报告保留上游原始结论和映射告警。 [阶段源码](../../backend/tracelens/_vendor/trajdebug/detector/stage_c_phase3_assemble.py) · [报告投影](../../backend/tracelens/diagnosis/engines/trajdebug/report.py) |

## 运行、结果与验证

- 独立 Python 进程依次执行五个上游阶段。英语使用上游提示词。中文在统一模型入口加语言指令，保留上游字段和分类术语。任务配置的模型、自定义 Header、JSON 参数和并发约束生效。输入、阶段产物、用量保存在运行目录，重新生成使用新的阶段缓存命名空间。 [运行器](../../backend/tracelens/diagnosis/engines/trajdebug/runner.py) · [阶段执行](../../backend/tracelens/diagnosis/engines/trajdebug/worker.py) · [语言入口](../../backend/tracelens/model_runtime/prompt_language.py)
- 引用中的“原文命中”以实际诊断输入为口径。GDEClaw 可以通过字段位置回查归档报文。工作台综合分析是独立流程。历史 TrajDebug 单路报告可使用上游独立的反馈模块。 [系统架构](../architecture.md) · [反馈流程](../feedback.md)
- 无效关键步回指在 200 条 RSI 精简版记录中改善了训练集和开发集命中，留出集、跨域集命中持平。GDEClaw 输入压缩与去重有本地回归记录，尚无对应的真实模型准确率复测结果。离线试验和未采用项见维护日志。 [优化与回滚记录](../algorithm-optimization-log.md) · [RSI 评分口径](../rsi-evaluation.md) · [阶段回归](../../backend/tests/test_trajdebug.py) · [归档回归](../../backend/tests/test_gdeclaw_archive.py)
