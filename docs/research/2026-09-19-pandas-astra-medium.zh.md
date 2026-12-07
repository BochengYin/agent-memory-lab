# Pandas：Astra medium 完整预算校准

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

**最新结果：1800 秒单轮复跑 stage006 已结束，仍未跑通目标。** 本轮耗时 46 分 19 秒、137 次模型请求、5 个外层 turn；前 4 轮正常提交并完成评测，均为目标失败、既定回归通过。第 5 轮因 HTTP 413 请求体过大退出，并非超时或请求预算耗尽。运行清理证明完整；未启动记忆提炼或 reuse 对照。详细记录见文末。

用户明确授权本轮使用 Astra medium，将模型请求上限提高到 300 次。本轮独立于此前耗尽的 120 次预算，不改写历史成绩；其他实验的默认最低 effort 保留。

## 协议

- `gpt-6-astra` / `medium`：同时绑定 Codex CLI 参数和网关模型声明，真实请求参数另行观测。
- 新 stage `goal-astra-medium-001`，干净 Pandas baseline，同一 all-methods 任务，不注入或生成 memory。
- 同一个 session 最多 6 个外层 CLI turn，每轮最多 600 秒；累计最多 300 次模型请求、3600 秒，任一先达到即停止。总时间包括 setup、求解、正式评测和清理；工程检查和预检另计。
- 使用修复后的数值库单线程默认配置和 PID 1 回收器；保持原 128 PID / 512 MiB 限制。
- solver 互联网关闭；仅固定 model/OAuth 网关可达，禁用 hosted search / remote tools。
- 目标测试和 4 个基线已通过的回归文件组分开记录；不代表 Pandas 全套回归。
- 保留公开工具轨迹和候选快照；隐藏评测仅返回既定安全反馈。

## 预检与运行

130 项相关检查通过。累计预算测试覆盖原 120 次和新 300 次边界；真实 Node 网关与本地 TLS 模拟服务验证跨 phase 计数与超时中断。Astra 配置检查同时覆盖 CLI 模型、medium 参数、断网参数和资源策略。预检没有调用真实 provider。

[官方模型文档](https://developers.openai.com/api/docs/models/gpt-6-astra)确认模型标识及 medium 支持；账号实际可用性以本次运行证据为准。

- 预检证据（`artifacts/pandas-goal-v1/preflight/goal-gateway-proof-002.json`）
- 冻结计划（`artifacts/pandas-goal-v1/codex/goal-astra-medium-001/plan.json`）
- 运行结果（`artifacts/pandas-goal-v1/codex/goal-astra-medium-001/result.json`）

首次启动 `goal-astra-medium-001` 在正式模型调用前被冻结的 CLI 模型校验器拒绝；0 次模型请求，7.649 秒，清理完成。这不构成一次任务求解失败。原始失败记录保留。

修复方式：保留原始 CLI 校验，在已明确启用并哈希绑定的 Astra 策略中，仅替换已经验证的模型参数位置；普通最低 effort 实验不受影响。最终 129 项相关检查通过，证据为 proof003（`artifacts/pandas-goal-v1/preflight/goal-gateway-proof-003.json`）。先前 proof002 保留，并不代表它覆盖了首次启动才发现的兼容问题。

续跑 `goal-astra-medium-002` 从干净 baseline 开始，继承 Astra medium，扣除首次启动的时间和轮次后剩余 **300 请求、5 turn、3592 秒**。没有重置预算。恢复记录绑定父结果与父计划。

- 续跑计划（`artifacts/pandas-goal-v1/codex/goal-astra-medium-002/plan.json`）
- 续跑结果（`artifacts/pandas-goal-v1/codex/goal-astra-medium-002/result.json`）

后续 stage 002 与 003 也在 provider 转发前停止，每次 0 请求、清理成功。第三次留存的 CLI 错误明确报告缺少 Astra model metadata。同一镜像内的断网、无凭据本地 mock 复现：即使命令参数为 medium，原请求仍是 `reasoning=null` 且没有 verbosity，因而不符合网关声明。

最终修复只针对已哈希绑定的 Astra profile：启用 `model_supports_reasoning_summaries=true`、设置 `model_reasoning_summary="none"`，移除 CLI 未发送的 verbosity 声明。本地 mock 实际观测到 `model=gpt-6-astra`、`reasoning.effort=medium`、`parallel_tool_calls=false`，随后以预设 HTTP 400 拒绝请求，未连接任何 provider。CLI 仍使用 fallback model metadata，这是本轮 scaffold 的限制，不能声称已升级到原生 Astra 元数据配置。

最终预检 **150 项通过**，proof004（`artifacts/pandas-goal-v1/preflight/goal-gateway-proof-004.json`） 保留原生 CLI wire 检查与实现哈希；此前所有失败和预检版本保留。

`goal-astra-medium-004` 扣除前三次启动后，用剩余 **300 请求、3 个外层 turn、3574 秒** 从干净基线启动。前三次没有模型请求，但已计入外层轮数和总运行时间。

- 当前计划（`artifacts/pandas-goal-v1/codex/goal-astra-medium-004/plan.json`）
- 当前结果（`artifacts/pandas-goal-v1/codex/goal-astra-medium-004/result.json`）

stage 004 实际发出 10 次模型请求，公开轨迹显示读取了 Pandas groupby 代码。185.320 秒时监督器触发 `no_progress_timeout`，最后可确认进展是一个已完成模型响应，之后 120 秒没有新的可确认进展。没有冻结候选，因此没有正式目标／回归结论。总运行 192.285 秒，清理完成，最终 PID 限制事件、zombies、OOM 均为 0。

这暴露了每轮 600 秒之外继承的 120 秒无进展限制。对于本轮 Astra 校准，将该阈值显式绑定为 **599 秒**，保留 **600 秒绝对上限**；没有把原来的超时改写为模型失败或测试失败。其他 probe 默认仍为 120 秒。151 项相关检查通过，证据为 proof005（`artifacts/pandas-goal-v1/preflight/goal-gateway-proof-005.json`）。

`goal-astra-medium-005` 使用剩余 **290 请求、2 个外层 turn、3381 秒** 从干净基线启动。所有此前启动成本、轮数与 10 次请求继续计入本轮总预算。

- stage 005 计划（`artifacts/pandas-goal-v1/codex/goal-astra-medium-005/plan.json`）
- stage 005 结果（`artifacts/pandas-goal-v1/codex/goal-astra-medium-005/result.json`）

## 最终结果

stage 005 在约 600 秒时返回 `DiagnosticStopBlocked`，没有提交完成候选。随后的网关观测因其已不可用而返回 unknown，旧运行器抛出的异常又遮住了完整停止证据。总运行 607.089 秒，最终状态 `infrastructure_failed / cleanup_unproven`；这些历史字段没有被修改。该时点与单轮 600 秒上限一致，但这次未完整保留 stop lifecycle，不能进一步断言哪个关闭步骤最先失败。

结束后的精确 run 标签核查确认五个 Astra stage 均没有残留容器、网络或卷；stage 005 紧急清理也记录为 continuation safe。不过，“之后资源不存在”和“原运行的全部生命周期证明完整”是两件事，后者仍为 false。

最后一次运行内资源采样：zombies=0、PID 限制事件=0、OOM=0。公开轨迹有 95 条事件、47 个完成命令；代码修改通过 shell 完成，所以不能以 file_change 事件为 0 推断没有改动。最终 diff 涉及 9 个文件，529 行新增、7 行删除。一批 agent 自选公开测试曾报告 **1888 passed、6 failed、3 skipped**，这是该子集的一次中间结果，不是正式目标成绩，也不能用来估算总体成功率。

### 超时后代码复验

在确认 solver 资源已不存在之后，将保留的工作区独立复制、计算 hash，并在原有 evaluator image、相同目标和既定 4 组回归下评测。没有模型或凭据调用，两个 evaluator 容器均 `network=none`。

- 目标：**失败**。
- 既定回归：**通过**；仅覆盖 4 个初始通过的文件组。
- evaluator 基础设施：正常；清理、静止状态均已证明。
- 保留代码与评测副本：前后 hash 一致，`f503de51048f7c99c8224c94302b4aa1dabf19c5b2bf3d6d6bacee756ed03166`。
- 复验耗时：19.899 秒。
- 性质：超时后代码诊断，不补造 completed candidate，不升级 source gate，也没有写 memory。

### 本轮消耗与停止边界

| stage | 外层 turn | 转发模型请求 | 运行秒数 | 结果 |
| --- | ---: | ---: | ---: | --- |
| Astra 001 | 1 | 0 | 7.649 | CLI 模型校验拒绝；清理通过 |
| Astra 002 | 1 | 0 | 8.619 | CLI 启动退出；清理通过 |
| Astra 003 | 1 | 0 | 8.454 | 记录到元数据兼容问题；清理通过 |
| Astra 004 | 1 | 10 | 192.285 | 120 秒无进展停止；无候选；清理通过 |
| Astra 005 | 1 | 至少 43，最终精确值未知 | 607.089 | 约 600 秒停止；生命周期证明不完整 |

五个阶段累计运行 **824.097 秒（约 13 分 44 秒）**，加离线复验约 **14 分 4 秒**。不包括开发、无凭据预检及阶段间隔。阶段彼此是新 session，不是同一 session 的连续 5 轮学习。

本轮累计确认 **至少 53 次模型请求**。stage 005 停止前一次只读网关观测为 43 次，其最终计数丢失；不能将 43 当成最终值，也不能声称“300 次用完了”。各阶段沿用扣减预算，因此累计上界仍为 300。由于剩余请求额度无法可靠核实，没有自动启动第 6 个外层 turn，也没有重置预算。

### 已修补与仍待验证的运行器问题

运行结束后已修补：先保存停止生命周期，再读取附加观测；`DiagnosticStopBlocked` 也保存停止证据；网关丢失时保留 unknown 和单列的最近观测值，禁止将陈旧值用于续跑。Goal 提示词残留的“configured low effort”也改为“configured effort”；历史请求的实际 medium 配置不受这段旧文本影响，但历史提示词不改写。

相关工程检查 **153 项通过**，proof006（`artifacts/pandas-goal-v1/preflight/goal-gateway-proof-006.json`） 绑定最终代码。没有再启动真实模型验证这些收尾改动，所以不能声称超时关闭问题已经端到端修复。后续还需要用无凭据长进程验证硬超时关闭流程，并在销毁网关前持久化最终预算证据。

下一轮最有价值的调整是先修通超时后的候选冻结、评测与同 session 继续，再考虑延长单轮时间；目前单纯把请求上限从 120 提高到 300，不能解决这些时间与生命周期限制。Astra 接入、effort、预算、无进展阈值均发生变化，本轮只用于可解性／运行器校准，不与历史 Sol low 做因果效果比较。

- 汇总及各阶段证据哈希（`artifacts/pandas-goal-v1/astra-campaign-summary.json`）
- 超时后离线复验（`artifacts/pandas-goal-v1/posthoc/astra-medium-005/result.json`）
- 资源清理审计（`artifacts/pandas-goal-v1/astra-cleanup-audit-001.json`）



## 后续配置调整：单轮 1800 秒

用户在本轮结束后明确将单轮上限从 600 秒提高到 **1800 秒（30 分钟）**。Pandas goal runner 的 source/reader phase 均使用此上限；Astra 无进展阈值相应从 599 秒提高到 1799 秒，避免旧阈值提前终止。其他 probe 的默认无进展阈值仍为 120 秒。累计 3600 秒、最多 6 个外层 turn 和 Astra 300 请求设置保持原有语义，并不保证每轮都能用满 1800 秒。

相关检查 **153 项通过**，新实现封存为 proof007（`artifacts/pandas-goal-v1/preflight/goal-gateway-proof-007.json`）。原生 CLI wire 证据来自 proof006，本次未重复调用原生 CLI 或真实 provider。历史计划、结果和 proof006 均保留。此次只修改后续运行配置，没有启动新实验，也没有修复超时后的候选冻结、继续运行和最终预算持久化问题。

## 1800 秒单轮复跑：stage 006

用户确认继续后启动独立新一轮 `goal-astra-medium-006`，run id `pandas-goal-8b8e0e06d6084479`。干净 baseline，Astra medium，最多 300 请求、6 个外层 turn、累计 3600 秒；单轮 1800 秒，idle 1799 秒，互联网关闭。此轮不继承 stage005 的未知剩余预算，不改写历史结果。

- 冻结计划（`artifacts/pandas-goal-v1/codex/goal-astra-medium-006/plan.json`）
- 运行结果（`artifacts/pandas-goal-v1/codex/goal-astra-medium-006/result.json`）
- 运行中定时记录纯数值请求观测；这些只代表观测时的下界，不替代最终预算证明。

### stage006 最终结果

本轮实际耗时 **2779.302 秒（46 分 19 秒）**，5 个外层 turn，最终观测精确转发 **137 次模型请求**；300 次请求与 3600 秒总预算均未耗尽。第 5 轮 CLI 返回 `HTTP 413 Payload Too Large`，重连 5 次后退出，运行分类为 `infrastructure_failed / diagnostic_failed`，具体异常 `AgentTransportError`。没有自动重启。

| 轮次 | 求解耗时（秒） | 本轮转发请求 | 目标 | 既定回归 |
|---|---:|---:|---|---|
| 1 | 1068.93 | 63 | 失败 | 通过 |
| 2 | 504.22 | 31 | 失败 | 通过 |
| 3 | 455.34 | 24 | 失败 | 通过 |
| 4 | 466.91 | 14 | 失败 | 通过 |
| 5 | 212.33 | 5 | 未提交正式候选 | 未提交正式候选 |

前四轮使用同一个 provider session，正式评测各耗时约 15–19 秒。单轮 1800 秒是上限，后续轮次仍受总时间与 480 秒收尾预留限制，实际 supervisor 上限依次为 1800、1800、1506、1036、554 秒。第五轮未达到其时间上限，也没有请求预算拒绝。

第五轮保留代码与第四次评测快照不同；独立断网复验仍为 **目标失败、回归通过**，耗时 15.20 秒，评测基础设施正常、保护文件验证通过、原工作区与副本哈希不变、两个评测容器已清理。该结果仅为事后诊断，不把第五轮改写为正常完成候选。

- 本轮简明结果（`artifacts/pandas-goal-v1/codex/goal-astra-medium-006/summary.json`）
- 第五轮 CLI 错误（`artifacts/pandas-goal-v1/codex/goal-astra-medium-006/public-tool-trace/turn-05.cli-failure.json`）
- 清理审计（`artifacts/pandas-goal-v1/astra-cleanup-audit-002.json`）
- 第五轮保留代码离线复验（`artifacts/pandas-goal-v1/posthoc/astra-medium-006/result.json`）

网关代码 `MAX_MODEL_REQUEST_OBSERVATION_BYTES` 为 1 MiB，超过时有显式 413 分支；长会话请求体增长是当前优先排查方向。但本轮没有保留失败请求的尺寸或精确拒绝来源，不能仅凭 CLI 错误断定是本地上限还是上游限制。下一步应通过无凭据 mock 验证请求体边界、明确字节数与拒绝来源的数值遥测，并核对 fallback Astra metadata 下的上下文压缩行为，再决定调整容量或压缩策略。不要在未排除相同故障时反复消耗模型调用。

所有轮次结束时的资源观测均无 zombie、PID 上限事件或 OOM；runtime `cleanup_proven=true`，精确 run 标签审计确认容器、网络、卷全部消失。公开工具轨迹共 240 条事件，无条目遗漏。第三轮可见测试有一批 23846 passed / 5 failed，这是模型选择的中间测试子集，不能当作正式目标通过或全库回归证明。

运行中前半段的人工进度更新只看顶层状态与计数，误称一直处于第一轮；读取阶段 telemetry 后已更正。上表以最终不可变运行记录为准。当前仍无成功 source，不具备据此比较 memory accumulation/reuse 的前提。
