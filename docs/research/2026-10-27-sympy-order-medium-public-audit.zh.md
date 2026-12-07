# SymPy order：medium 与 low 的公开生产实现对比

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-10-27。本记录是已观察 target 的事后诊断，不能进入 source writer、经验卡或未见确认集。只读取公开需求、归档生产代码、source capture 与运行元数据；未读取 hidden test / reference 正文或原始 provider trace，未修改封存代码和成绩，未调用模型。

**medium 没有引入新的可观察实现，也没有测出记忆收益。** low / medium × none / matched 四个候选改动同样的两个生产文件；计算路径在这次比较中相同。四者通过题面的正数示例及其简单对称扩展，同时都无法仅凭同一个关系假设决定对应底层比较函数。这个公开限制不能直接等同于隐藏失败原因。

| Reader 条件 | 正式 target / regression | 诊断秒数 | 实际请求数 | 整个 cell 秒数 |
|---|---|---:|---:|---:|
| low / none | FAIL / PASS | 74.83 | 15 | 87.83 |
| low / matched | FAIL / PASS | 91.05 | 15 | 103.16 |
| medium / none | FAIL / PASS | 93.78 | 21 | 106.29 |
| medium / matched | FAIL / PASS | 174.35 | 22 | 185.25 |

gateway 观测确认四者均为 `gpt-5.6-sol`，effort 分别为 low / medium；没有把请求配置当作实际观测。四个 cell 全部 cleanup_proven=true，没有达到 450 秒或 100 次请求上限。两次 matched 使用同一份 Astra source `rel-21203` 原始 capture，曝光 648 个固定代理 token；`memory_applied` 仍为 unobserved。单次配对不足以估计稳定的时间差，但本轮增加 effort 和 memory 都没有带来完成率收益。

运行记录：low cells（`artifacts/rsi-memory-v1/calibration/target-sympy-order-low-001/cells.json`）、medium cells（`artifacts/rsi-memory-v1/calibration/target-sympy-order-medium-002/cells.json`）。`medium-001` 在模型调用前因 profile admission 停止，不计作第五个候选或额外模型失败。

公开题面要求四个 order helper 与对应 predicates 接收 assumptions，并明确要求参照 equality PR #21203。四个候选均修改：

- `sympy/core/relational.py`：添加 assumptions 参数并相互转发，在 `is_ge` 中以 wrapper 查询操作数与差值的属性。
- `sympy/assumptions/relation/equality.py`：向四个 helper 转发 predicate 收到的 assumptions，沿用默认 True 转 None 的已有模式。

去除 docstrings 后，predicate 文件的 AST 四者完全相同。relational 文件仅有 `is_ge` 内 `AssumptionsWrapper` import 位置不同：low 在函数起始，medium / none 在类型检查后，medium / matched 在早期分派和数值返回后。进一步只移除这一条局部 import，四份完整改动文件的 AST 相同。这个结论限定于两个文件和上述正规化，不能扩展为全仓库、所有副作用或任意输入的语义等价。生产比较与 AST 指纹（`artifacts/rsi-memory-v1/diagnostics/sympy-order-production-comparison-001.json`）

Source 卡中可复用的 forwarding / wrapper / 三值逻辑模式确实出现在 matched 候选中，但 none 也生成同一路径，且 target 基线和题面已经提供 equality 范例。卡中额外的 finite / non-real / signed-infinity fallback 经验没有形成 matched 独有的生产代码改动。不能仅凭出现相同术语，声称模型因记忆而应用了这些事实；也不能将两臂相同解释为记忆明确造成干扰。

本次先写入 公开探针计划（`artifacts/rsi-memory-v1/diagnostics/sympy-order-public-probes-002.plan.json`），再运行原有 11 个公开检查、8 个正负号与参数反转对称检查、4 个将同一关系作为 assumptions 的检查。使用固定官方 SymPy evaluator image、network=none、只读挂载和 `-B`，确认从各自归档候选导入；没有运行 authoritative test。五份快照包含一个 task-entry 和四个候选，前后哈希保持一致，所有本次拥有的容器清理完成。完整结果（`artifacts/rsi-memory-v1/diagnostics/sympy-order-public-probes-002.json`）

| 公开行为 | task-entry | 四个候选 |
|---|---|---|
| 题面 `is_ge(x, 0, Q.positive(x))` | TypeError | True |
| 其余 unary sign / predicate 与参数反转案例 | 不接受第三参数或无法推出 | 四者相同，符合该组预期 |
| 无 assumptions 的未知比较 | None | None |
| 原有两项数值比较 | True / False | 保持 True / False |
| `is_ge(x, 0, Q.ge(x, 0))` 及 le / gt / lt 对称项 | 不接受第三参数 | 全部 None |

最后一行证明一个有界的能力限制：虽然 helper 接收 assumptions，它尚不能利用这组关系前提直接得出答案。题面没有承诺完整逻辑推理能力，因此这里记录为未解决的公开行为，不直接认定该项就是违反 contract 的 bug，更不宣称找到了正式失败断言。本次未观察到默认调用或数值行为的新 regression；少量检查不能证明 regression-free。

正式失败应原样保留。此前的 [契约别名审计](2026-10-27-task-contract-alias-audit.zh.md) 已说明，`rel-21309` 与 `rel-9384` 共享完整 PR 评测，公开例子成功不能替代该评测，也不能证明其 issue 级覆盖充分。本次新增的公开行为不用于修改卡片、提示或 selectors。

当前证据支持停止在这条边上盲目增加模型预算：reader 已反复生成近似相同实现，记忆的信息增量有限，正式质量信号仍为零。可以保留这条开发题和所有成本记录；下一步优先验证另一个预先选定任务族的基础解题能力与经验可迁移性，而不是把这四个相关候选当作四次独立的机制确认。
