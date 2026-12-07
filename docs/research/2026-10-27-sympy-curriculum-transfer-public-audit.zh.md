已提交的 new-diff 代码在公开探针上表现出局部改善；四臂正式 target 结果仍全部为 FAIL，regression 全部为 PASS。本审计没有把公开探针替代正式任务计分，也没有读取 private evaluator 或 reference 正文。

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

本次比较的是同一原始 `rel-21309` task-entry、相同 pinned low reader 与预算下的四份已提交快照。三个 memory 臂分别接收新 source B 的 production diff、旧 source A 的原始 card、新 source B 的原始 card；另有 none 对照。每臂只有一次运行，不能从本次差异单独断言 renderer 的因果效果。

| 条件 | 正式 target / regression | 39 项公开诊断与语义一致的项数 | 二元前提 helper |
| --- | --- | --- | --- |
| none | FAIL / PASS | 23 / 39 | 无 |
| new-diff B | FAIL / PASS | 39 / 39 | 有，与 source B helper AST 一致 |
| old-native A | FAIL / PASS | 23 / 39 | 无 |
| new-native B | FAIL / PASS | 23 / 39 | 无 |

这里的 39 项是后验、target-aware 的机制采用诊断，包含 source equality 能力检查，不是 39 个原始 order 任务断言，更不是新的任务成功率。检查集合在执行前写入独立计划；本解释另外列明数学期望值与计数口径。

39 项由四组组成：

- 既有 19 项 unary、数值、符号及参数反转控制，四个候选均满足。
- 既有 4 项“把查询本身作为 assumptions”的 order 检查，仅 new-diff 返回预期 True；其余三臂返回 None。
- 新增 12 项有充分二元前提的检查，包括 6 项 source equality/ne 的直接或反转合取前提，以及 6 项 order 的反转、合取与相反关系前提。仅 new-diff 满足；其余三臂返回 None。
- 新增 4 项前提不足或析取控制，四臂均保留 None。

因此，观察到的 16 项改善是 **4 项既有检查 + 12 项新增充分前提检查**。不是“新增 16 项都失败”：新增检查里的 4 项 unknown 控制在四臂都通过。

这些期望限于一致的显式前提。例如 `Q.le(y, x)` 与查询 `is_ge(x, y, ...)` 描述同一关系，因此期望 True；`Q.gt(x, y) & Q.real(x)` 包含查询所需的严格大于前提，因此 `is_gt(x, y, ...)` 期望 True。相反关系如 `Q.lt(x, y)` 对 `is_ge(x, y, ...)` 期望 False。对无关符号 y，`Q.eq(x, y) | Q.eq(x, 0)` 不蕴含查询或其否定，期望 None。审计没有要求矛盾前提的行为。

production 证据与这组行为差异一致：仅 new-diff 修改了 `binrel.py`，把 `_eval_ask_assumptions` 从完整 query 路径中分离，并在 `is_ge` 与 `is_eq` 中调用。该 helper 的 AST hash 与 source B 的成功快照相同。其余三臂主要实现 assumptions 转发和 `AssumptionsWrapper`，未实现这个 helper。new-native B 的 card 包含该经验，但最终 production 快照没有出现这一实现模式；这不能证明模型没有阅读或考虑 card。

A 的额外公开控制没有找到缺失能力。signed-infinity 下的 extended-real/equality，加上 finite non-real、任意 infinity、imaginary 与 complex-infinity 控制，共 8 项，**target task-entry 已全部满足**，四个 target 候选和 source A+B 的完整成功快照也都满足。另两项 order signed-infinity 检查在四个 target 候选均满足；task-entry 与 source A+B 因其 order helper 尚不接收 assumptions 而报 TypeError。

这修正了初查时的一个候选解释：B card/diff 没有显式携带 A 的全部信息，不等于 target 缺少 A 的能力。至少本次覆盖的 A 核心公开事实已经存在于 target baseline。A+B reader composition 仍未测试，但当前证据不支持把它作为原始 target 失败的解释，也不支持据此盲目追加组合实验。

建议把这次结果保留为“新 diff 轨迹中的 source 模式采用与局部行为改善”。继续按原始任务记录四次 FAIL；另造一个覆盖已观察成功模式的窄 order 任务，信息增量有限。若以后确有独立诊断目的，应使用新版本、完整预先声明的公开合同和 development 标注，保持原始任务未解决的记录。

两批检查共执行 11 次固定官方 SymPy image 的只读、network-none 容器观测，涉及 6 份不同快照；快照前后哈希不变，本次拥有的容器均已清理，没有 provider 调用。

可复核材料：

- 39 项检查计划（`artifacts/rsi-memory-v1/diagnostics/sympy-order-curriculum-public-audit-001.plan.json`）与原始标量结果、production 元数据（`artifacts/rsi-memory-v1/diagnostics/sympy-order-curriculum-public-audit-001.json`）。
- A 公开控制计划（`artifacts/rsi-memory-v1/diagnostics/sympy-order-curriculum-A-controls-001.plan.json`）与原始标量结果（`artifacts/rsi-memory-v1/diagnostics/sympy-order-curriculum-A-controls-001.json`）。
- 独立解释：逐项期望值、计数、source helper AST、正式结果及材料 hashes（`artifacts/rsi-memory-v1/diagnostics/sympy-order-curriculum-public-interpretation-001.json`）。
