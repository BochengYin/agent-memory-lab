# sign/Abs：公开例子已解决，完整任务仍失败

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

当前三臂 `diff / native / none` 的正式结果都是 **target FAIL、regression PASS**。此前独立的无记忆能力校准也得到相同正式结果。对四份已提交代码的离线检查显示，它们都能把题面中的实数表达式 `Abs(x)*sign(x)` 化简为 `x`；任务初始代码和成功的 source 最终代码则保留原式。这说明 low reader 已能解决这个具体公开例子，当前实验仍未观察到完整任务上的记忆增益。正式三臂记录（`artifacts/rsi-memory-v1/calibration/target-sympy-sign-abs-low-001/cells.json`）、独立校准记录（`artifacts/rsi-memory-v1/calibration/target-sympy-sign-abs-capability-low-001/cells.json`）、公开探针原始输出（`artifacts/rsi-memory-v1/diagnostics/sympy-sign-abs-public-target-audit-001.json`）

source `exp-19487` 学到的是 `sign(u).rewrite(Abs)` 的零值处理：`u=0` 返回零，其余分支使用 `u/Abs(u)`。成功 source 的代码用 `Piecewise` 保留这个区别。target `rel-19484` 的初始代码已经含有语义相同的分支，target 还需要实现乘积在化简路径中的约消。成功 source 本身也没有完成 target 的公开例子，因此不能把 source 的正式成功直接当作这项能力已经形成。[source 题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/exp-19487.md)、[target 题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/rel-19484.md)、实现与快照证据（`artifacts/rsi-memory-v1/diagnostics/sympy-sign-abs-public-target-audit-001.json`）

| 已提交快照 | 生产代码改动 | 实数题面例子的输出 | 正式结果 |
| --- | --- | --- | --- |
| 独立 capability none | `radsimp.py` 的 `collect_abs` 配对相同参数的 `Abs/sign` 因子 | `x` | FAIL / PASS |
| 当前 diff | 同一位置配对，要求参数 `is_extended_real` | `x` | FAIL / PASS |
| 当前 native | 在 `simplify.py` 的 `signsimp` 遍历乘积并配对因子 | `x` | FAIL / PASS |
| 当前 none | 在 `radsimp.py` 的 `collect_abs` 配对因子 | `x` | FAIL / PASS |

四份候选都没有修改已有的 `sign` rewrite。最终生产代码没有显示出 source 独有实现被移植；无记忆候选也保留了零值行为。代码本身无法证明模型是否在推理时使用过记忆。生产改动清单与函数哈希（`artifacts/rsi-memory-v1/diagnostics/sympy-sign-abs-public-target-audit-001.json`）

本次探针固定了以下解释边界：

- **实数题面要求。** `x` 为实数，包含零。四份候选都返回精确的 `x`，在化简前后代入零也都返回零。
- **有限复数观察。** 对 `complex=True` 的 `z`，当前 diff 保留 `Abs(z)*sign(z)`，其余候选返回 `z`。这些式子在有限复数域具有相同数学值；本次零和 `1+I` 代入检查均一致。题面只要求实数例子，因此这个规范化差异不能直接算作正式任务缺陷。
- **幂的观察。** 四份候选都保留 `x**2*sign(x)**2` 与 `x**2*sign(x)` 两个输出。它们展示了本次局部配对实现覆盖的表达式形状，不能据此断言隐藏失败原因。

以上输出来自固定脚本；每个快照的七项零值和有限复数控制都通过。有限样本没有覆盖全部复数、无穷量或其他假设组合。预先冻结的本次探针脚本与期望值（`artifacts/rsi-memory-v1/diagnostics/sympy-sign-abs-public-target-audit-001.plan.json`）、原始输出（`artifacts/rsi-memory-v1/diagnostics/sympy-sign-abs-public-target-audit-001.json`）

现在可以区分两个事实：公开题面中最小例子的求解能力已在无记忆条件下观察到；完整固定评测的覆盖仍未达标。此次审查没有检查私有测试或参考实现正文，因而既没有定位隐藏失败原因，也没有建立评测错配。正式分数保持原样。解释记录（`artifacts/rsi-memory-v1/diagnostics/sympy-sign-abs-transfer-public-interpretation-001.json`）

我的建议是停止在当前假设下继续筛选这组 source→target。source 的零值经验合法，但 target 初始代码已经具备它；继续换记忆表达或提高 reader effort，难以回答“新增经验是否带来增益”。以后若重开，应先声明一个新的可检验假设，并说明合法 source 增加了 target 初始代码尚未具备的哪项信息。这是实验选择判断，不是已经验证的失败因果解释。

离线核验使用固定 SymPy 镜像，运行了六个只读、无网络容器，耗时约 10.59 秒。六份快照的前后树哈希相同，容器清理均有证据；没有调用模型，也没有把这些事后观察写入 source 记忆或 reader 输入。执行记录（`artifacts/rsi-memory-v1/diagnostics/sympy-sign-abs-public-target-audit-001.json`）
