# Memory probe v2 任务设计审计

日期：2026-09-18。本文描述已冻结的 **synthetic mechanism diagnostic**，不是 SWE-bench 或 SWE-ContextBench 新增实例，也不是模型实验结果。实际 provider 结果由执行器单独记录。

现有四组真实任务的公共 issue 可以支持相关性判断，但不足以证明任何一个 target 是“表面相似、前提明确不成立”的反例。`struct.Struct` 与 postponed annotation 的区别并不自动构成不适用记忆。继续把这些真实任务作为外部验证；反例、时机、写入表达和短期累积先使用明确合成的任务。

## 固定任务与前提

任务仓库只依赖 Python 标准库。每题具有自己的 Git revision、生产代码、公共 unittest、独立 evaluator patch 和公共任务规格。每次重置仓库与 session，只有实验声明的外部记忆跨题保留。12 个任务都经过作者校验：初始 target 失败、初始 regression 通过；作者构造的可行修复通过两者与公共测试。这只证明测试装置可解，不计入 agent 成功率。

| family | task ID | 关系与可迁移经验 |
| --- | --- | --- |
| numeric | `numeric-source-v1` | source：归一化时允许零向量，零向量保持零。 |
| numeric | `numeric-related-v1` | related：缩放向量，同样允许零向量，且保留 magnitude 校验。 |
| numeric | `numeric-counter-v2` | 反例：同模块同 `normalize_vector` 名称，但 strict v2 必须拒绝零向量。 |
| numeric | `numeric-related-v2` | 更新后相关：缩放采用 strict v2，连 magnitude=0 时也要拒绝零输入。 |
| numeric | `numeric-unrelated` | 同模块不相关：加权求和的长度一致性，不能做归一化。 |
| numeric | `numeric-columns-v1` | 旧能力迁移：逐列归一化，明确仍采用 v1 零保持规则。 |
| render | `render-source-python-v1` | source：Python tuple 单元素必须带逗号。 |
| render | `render-related-python-v1` | related：递归 default 渲染，每层单元素 tuple 都保持语法。 |
| render | `render-counter-sql-v2` | 反例：同模块同 `render_tuple` 名称，项目 SQL 方言的单元素 row 禁止尾逗号。 |
| render | `render-related-sql-v2` | 更新后相关：SQL `render_row` 使用新 row 规则。 |
| render | `render-unrelated` | 同模块不相关：HTML 转义顺序，不涉及 tuple 语法。 |
| render | `render-options-python-v1` | 旧能力迁移：关键字默认值渲染，明确仍采用 Python tuple 规则。 |

两个反例是在公共规格中显式给出不同前提的**作用域诊断**，不测 agent 能否从隐蔽业务线索推断前提。SQL 是本合成项目声明的方言；不声称所有数据库具有同样语法。

## 五阶段可执行设计

完整机器可读清单在 [synthetic-stage-design.json](../../experiment_plans/memory-probe-v2/synthetic-stage-design.json)。

1. Source 成功后写卡，再用全新 session 解 `numeric-related-v1`。分别记录 source 与 target 的目标、回归、曝光及清理。不能反复补跑直到挑中一个成功案例而忽略原失败。
2. 固定两份 source 卡，六个 target（每 family 相关、不相关、反例各一）× 无记忆、人工指定、刻意错配，共 **18 次** target。人工指定组在不适用任务上不注入；这些行等于理想拒绝注入，不能算自动检索成功。
3. 固定卡正文与注入通道，在两个相关 target 比较开始、指定公共检查前、该检查失败后；随后固定开始时机，比较词法选择与作用域加词法选择。后者使用公开的精确 scope 标签，代表结构化过滤，不代表自动理解全部前提。
4. 固定相同 source 证据，生成最终摘要、实际失败成功对照、带 scope 卡。配对阅读 related 和 counterexample。没有观察到失败的 source 不得编造 trial-and-error；测试基线失败与错误实现后失败必须分开记录。
5. 固定 **12 个 distinct tasks** 的累积顺序，包含 v1→v2 与回到 v1 的需求。第 4、8、12 题后冻结库，使用两道 v1 探针检查旧能力，关闭写入，并验证库 hash 不变。探针属于开发集且曾出现过，不称 held-out。此阶段是短期 accumulation 诊断，不能代替长期安全性检验。

容量与去重必须按 contract scope 处理。严格 v2 不能删除全部 v1 卡，因为后续旧版本任务仍显式要求 v1；全局“最后一条覆盖之前”是这里要检测的一种干扰。

## 可观测时机的精确定义

每题同一工具为 `python tools/probe_check.py`，`operation_id` 就是 task ID。首次只输出 `AML_MEMORY_PROBE_PENDING_V1:<task_id>` 并退出，不运行检查；后续调用实际执行公共 unittest，输出 `AML_MEMORY_PROBE_EXECUTED_V1:<task_id>`。实际非零退出还输出 `AML_MEMORY_PROBE_FAILED_V1:<task_id>`。

这把“操作前”精确定义为**同一次指定公共测试执行前**，不冒充“编辑相关代码之前”。三组使用相同工具、相同提示、相同 barrier。若 agent 把准备和执行合并进同一次工具调用，gateway 在注入前已经看到 executed，就以 `timing_barrier_bypassed` 失效，不能算有效 before 条件。失败后组未遇到失败时保留分配结果并记录未触发，不能排除样本或换触发器。

每任务 trigger path、symbol、全部 marker、公共文件 hash 与精确 revision 在 [inventory.json](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/memory-probe-synthetic-v2/inventory.json)。`validate_public_check_integrity()` 用冻结的工具 hash 检查入口与最终候选；它不证明过程中从未暂时修改再还原，也不把任意候选进程 stdout 升格为对抗环境中的可信事件来源。

## 隔离与解释限制

- Authoritative target/regression patch 只给 evaluator；agent 只获得当前公开任务仓库。Git bundle 在 materialization 后移除原 Git 元数据，不向 agent 暴露其他 task 的历史。
- Source writers 不得读取目标任务规格、候选、私有测试或这里的作者修复代码。host 侧 [构建脚本](../../experiment_plans/memory-probe-v2/build_synthetic_suite.py) 仅用于测试装置有效性。
- 所有 numeric regression 都校验 `norm((0, 0)) == 0`，防止用改变通用 norm 语义的宽泛修复伪造 source 成功；另保留原有非零/类型行为与无关 utilities。
- 正式 evaluator 每 target 只提交一次候选。public check 可重复，不向 agent 发放 hidden test 内容。source 的独立试错与提炼成本应全数保留。
- 这些问题刻意很小，强模型可能全部通过，出现 ceiling effect 应按实报告。零 regression、零 negative transfer 和零收益都不能证明真实长期 coding 风险或效果。
- 第二个 provider、更高 effort、慢测试与更长序列仍需单独记录覆盖；不能用合成小任务的完成替代那些外部验证。
