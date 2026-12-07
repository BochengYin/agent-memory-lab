# Pandas：持续 goal 与有界求解校准

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

本轮由用户确认继续执行，目的为验证复杂 source 能否在持续 goal 下解决，从而获得可验证的试错经历。它是 source 可解性诊断，还不是四组 memory accumulation / reuse 的效果比较。

## 已冻结的协议

- 同一 `large-test-all-methods`，从原始 masked baseline 开始；不接续旧候选 patch。
- Codex `gpt-5.6-sol`，实际请求使用 `reasoning_effort=low`；保持离线 solver 和 provider-hosted 工具拦截。
- 同一 session，最多 6 个外层 turn，初始 turn 计入。一个 turn 对应一次 native CLI invocation，可包含多个模型请求、工具调用和可见测试。
- 每 turn 最多 600 秒；全程最多 120 次被网关允许转发的模型请求。计数在网关进程内跨 turn 累计。
- 总工作预算 3600 秒，包含 setup、求解、评测、清理；预检在此预算之外。每 turn 前预留评测、清理和观测开销，并在评测前再次核对剩余时间；结果另记录实际总时限遵守情况。
- Goal 为目标与合格回归分区同时通过。失败后保留原有安全反馈，并明确要求继续排查公开任务、构造本地复现、修改和验证。
- 精确相同候选全树 hash 且评测语义相同，复用旧结果；不重复调用正式 evaluator。候选未变不等同于没有工具操作。
- 仅保存公开命令、退出码、截断输出及文件变更；不记录模型内部 reasoning 或隐藏评测详情。轨迹经过同 run secret filter，限制每轮 256 条、1 MiB、单字段 16 KiB，记录截断及遗漏。

## 回归基线

旧实验的回归分区在初始代码上就失败，因此不能将其 `regression=false` 当作新增回归。本轮只依据历史 task-entry 的逐文件组结果，选择 4 个初始通过的 selector；原本失败的 1 个单列。未使用候选结果选测试。

新协议单独投影并哈希绑定任务、回归集合和 evaluator catalog；原目标、guard assets、masked revision、evaluator image 不变，旧结果不修改。结论只覆盖选定的 4 个文件组，不代表全部 Pandas 测试，也不排除旧失败组内部的测试变化。

新的实际离线 baseline 复验：目标失败、选定回归通过，耗时 28.039 秒；2 个 evaluator 容器全部 `network=none` 且清理成功，无 provider 或凭据调用。

## 运行与证据

已完成 149 项相关工程测试，包括真实 Node sidecar 与本机 TLS 模拟服务验证跨 phase 累计预算、120 次边界、到期中断及初始零计数。模拟测试不计作模型求解成绩。

首轮真实运行：`artifacts/pandas-goal-v1/codex/goal-001`，已结束，原记录保留。

第 1 turn 正常完成，433.170 秒，45 次模型请求；真实 wire 观测为 low。正式评测 21.254 秒：目标失败，4 个合格回归文件组通过。第 2 turn 经 127.688 秒后返回 `DiagnosticStopped`，没有新候选；累计转发 46 次请求。全程 595.131 秒，清理完整，未提炼或写入 memory。

旧 plan 中 `model_runtime` 来自 base profile（high），不是实际诊断请求设置。诊断使用 low 派生 profile；首轮真实 wire 的完整参数观测在 telemetry 中。后续 plan 将 base 字段明确命名，避免误读。

公开工具轨迹发现 6 条完成事件带有线程／进程资源错误，包括 OpenBLAS 创建线程失败、shell `Cannot fork`、bwrap 无法创建进程／namespace。运行中的只读 Docker 检查观察到 `pids.current=124`、`pids.max=128`、`pids.events.max=14`；未观察到 OOM。当时 `docker top` 未显示僵尸进程，但不足以排除它们。候选目标未通过的事实不变，但不能把受到工具资源故障影响的求解过程用于单纯评价模型／goal 能力。第 2 turn 停止与这些资源错误之间的因果关系未被单独证明。

### 资源修复与剩余预算续跑

新策略设置 OpenBLAS、OMP、MKL、NumExpr 默认各 1 线程，保持 128 PID／512 MiB 容器限制、原模型、low effort 和断网边界。仅新 profile 的显式哈希标记启用策略；真实 agent 阶段开始／结束采集数值资源计数。容器暂停期间不通过 `docker exec` 采样。

离线压力预检使用同一 solver image，并预占用 **112 条 synthetic 线程**：原配置首次 NumPy 运行触顶失败（峰值 128、PID 限制事件 2）；新配置完成 40 次 shell+NumPy 和 4 次公开 pytest（每次 6 passed），峰值 115、PID 限制事件 0、OOM 0。容器清理、baseline 不变均通过。它验证线程配置的实用性，不等同于真实 CLI 压力下永不触顶。`resource-proof-001` 的只读 JUnit 写入错误也保留；有效证明为 `resource-proof-002`。

修复后的新 stage 为 `goal-002`，只使用原授权剩余的 **4 turn、74 请求、3004 秒**。新 session 从原 baseline 开始；这是修复环境后的新校准，不能将两个 session 伪称为一条连续成功轨迹。重启不会重新获得 120 次请求／60 分钟，parent 结果 hash 与一次性 recovery reservation 均入库。

`goal-002` 已结束：一个候选，求解 521.340 秒、评测 19.412 秒；目标失败、合格回归通过。47 次模型请求、总耗时 549.646 秒，清理完整。本地工具仍出现进程创建失败，运行器将其标记为 `solver_resource_exhaustion` 并停止，没有继续消耗预算。

这次运行结束时的数值采样给出更强证据：**70 个 zombie、PID 限制事件 17 次、OOM 0**。先前 `docker top` 未显示 zombies 不能用于排除泄漏。四个线程变量已到达 Codex 和 code-mode 进程，但仅限制数值库线程无法消除孤儿进程未回收的问题。

### PID 1 回收器与最终剩余预算

原 PID 1 是 Python sleep，不会回收孤儿进程。新 v2 策略改为同一个 Python PID 1 执行有界轮询的 `waitpid(-1, WNOHANG)` 回收循环，保留原清理流程对 PID 1 的保护；没有提高 128 PID／512 MiB 上限。未直接使用 Docker `--init`，因为其子进程结构会改变现有清理脚本的保护对象。

独立 Docker 对照实测：120 次双 fork 孤儿进程后，旧 PID 1 有 120 个 zombies、PID 数 2→122；新 PID 1 有 0 个 zombies、PID 数 2→2。两组无模型／凭据调用，容器均清理。此证明验证 OS 回收行为，真实 CLI 的完整结果仍需单独观察。

相关工程检查 **379 项通过**。`goal-003` 使用最终剩余的 **3 turn、27 请求、2454 秒**，从干净 baseline 启动。累计模型预算仍为 120。达到累计请求上限时，原生 adapter 可以沿用其已有 bounded-phase 路径冻结当前候选；不会将预算停止误记成新完成的验证结果。

### 最终结果与解释范围

`goal-003` 已结束，实际只进行 1 个外层 turn：求解 309.373 秒，候选正式评测 19.742 秒，总运行 335.792 秒。网关转发 **27 次**模型请求，之后 6 次 CLI 重试被累计预算拒绝，没有继续调用 provider；实际 wire 参数完整观测为 `reasoning_effort=low`。solver 断网和 hosted-tool 拦截保持启用。

最后一次已验证候选的结论是 **目标失败、4 组合格回归通过、评测基础设施正常**。最终 run 状态为 `budget_exhausted / model_request_limit`，顶层目标／回归字段为 null；候选结论取自 `goal.last_verified`，不能把预算停止当成一次新的评测。

修复后的真实 CLI 运行在阶段前后均采样到 `pids.current=2`、zombies=0；累计 PID 限制事件、OOM 和 OOM kill 均为 0。公开工具输出未出现此前的 fork／thread 资源错误。公开轨迹保留 54 条事件，含 20 个完成命令、7 个完成文件修改及对应 started 事件；无事件遗漏，1 个字段按已声明上限截断。这支持“本次未再观察到原资源故障”，不证明所有未来任务都不会出现资源问题。

公开复现也显示了局部调试进展：`count`、`size`、`cumcount`、`ngroup` 等方法由早期报错转为能够输出结果，`quantile`、`nunique` 的最后复现仍报错。这是可保留的试错证据，但本地示例能够运行不等同于语义正确或正式目标通过，尚不能提炼为“任务成功”的经验卡。

| stage | 实际外层 turn | 转发模型请求 | 运行秒数 | 最后已验证候选：目标／合格回归 | 停止情况 |
| --- | ---: | ---: | ---: | --- | --- |
| goal-001 | 2 | 46 | 595.131 | 失败／通过 | 第 2 turn 停止；第 1 turn 有资源错误 |
| goal-002 | 1 | 47 | 549.646 | 失败／通过 | PID 资源故障；结束采样 70 zombies |
| goal-003 | 1 | 27 | 335.792 | 失败／通过 | 请求预算耗尽；未观察到上述资源故障 |
| 合计 | 4 | 120 | 1480.569 | 无合格成功 source | 原请求预算已用完 |

合计约 **24 分 41 秒**是三次运行的 setup、求解、评测和清理耗时之和，不包含工程修复、预检及运行间隔。三次是不同 session，从各自干净 baseline 开始，不能合并描述为一个持续 session 的 4 轮学习。原 6 个外层 turn 是上限，120 次模型请求先耗尽，所以没有跑满 6 轮。

三个 stage 都有 `cleanup_proven=true`；结束后按各自精确 production-run 标签复核，没有遗留容器、网络或卷。历史结果与候选保留，没有改写为修复后成绩。

本轮确认并修复了数值库默认线程和 PID 1 孤儿进程回收问题，但仍未获得成功 source。前两次求解受环境故障影响，最后一次正常运行仅有剩余 27 次请求，因此不能据此判定“完整 6 轮 goal 无效”。**没有启动 memory writer、bank 写入或四组 accumulation / reuse 对照，也没有得到这些方法优劣或长期回归风险的结论。**

下一次建议在已修复并冻结的环境中，单独登记一份完整预算的 source 校准，再决定是否更换或细分任务。本轮未自动追加模型预算；当前 120 次请求已经全部使用。

- 合并结果与证据哈希（`artifacts/pandas-goal-v1/campaign-summary.json`）
- 运行结束后的清理复核（`artifacts/pandas-goal-v1/cleanup-audit.json`）
- 冻结计划（`artifacts/pandas-goal-v1/codex/goal-001/plan.json`）
- 运行结果（`artifacts/pandas-goal-v1/codex/goal-001/result.json`）
- 运行 telemetry（`artifacts/pandas-goal-v1/codex/goal-001/work/telemetry.json`）
- 新基线复验（`artifacts/pandas-goal-v1/preflight/baseline-evaluation-all-methods-001/result.json`）
- 累计预算网关预检（`artifacts/pandas-goal-v1/preflight/goal-gateway-proof-001.json`）
- 首轮资源事件审计（`artifacts/pandas-goal-v1/codex/goal-001/resource-incident-audit.json`）
- 资源修复压力预检（`artifacts/pandas-goal-v1/preflight/resource-proof-002/result.json`）
- 修复后的计划（`artifacts/pandas-goal-v1/codex/goal-002/plan.json`）
- 修复后的结果（`artifacts/pandas-goal-v1/codex/goal-002/result.json`）
- PID1 回收器对照（`artifacts/pandas-goal-v1/preflight/resource-reaper-proof-002/proof.json`）
- 最终剩余预算计划（`artifacts/pandas-goal-v1/codex/goal-003/plan.json`）
- 最终剩余预算结果（`artifacts/pandas-goal-v1/codex/goal-003/result.json`）

只有完成目标、保留选定回归且清理完整的候选，才能进入后续独立提炼；该 source 的回归资格范围必须随经验一并保留，不可伪装成旧完整回归集通过。
