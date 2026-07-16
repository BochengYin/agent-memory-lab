# Agent Memory Lab 设计方案 v8.1

v2 的重点不是增加更多架构术语，而是让名称直接说明用途。本文统一替换了
`world / domain / port / adapter / arm / trial / gold` 等不容易直觉理解的名称，
并在目录下面写清楚每个 module 的上游、职责、下游和存在理由。

v3 冻结 MemoryMechanism 的 setup-only 模型：每个 CodingTask 开始时，机制生成一份该 CodingTask
专属且不可变的 `MemorySetupPlan`，随后把它 materialize 到当前 workspace；这个 CodingTask
的所有 Attempts 共用已准备好的 setup，不重新调用机制，也不动态询问机制应当注入
什么。实际行为由事先安装的 instructions、workspace assets、skills、tools、hooks 或
其他 contributions 驱动。ExperimentPlan 的所有 runs 封存后，再由离线
`MemoryAudit` 检查越界与泄漏。

v4 把实验平台和被它运行的 benchmark 分开命名：`Agent Memory Lab` 是组装机制、运行
受控实验、隔离执行、评估和记录证据的平台；`Coding Agent Memory Continuity Benchmark`
是平台可以运行的一套标准化 benchmark。Benchmark 内部再分为版本化的
`BenchmarkSuite`、完整的 `RepositoryScenario` 和有序的 `CodingTask`。

v5 冻结实验目标：比较完整 MemoryMechanism 在有序 coding work 中的端到端正确性、效率
和可靠性，而不是证明 memory 一般是否有用，也不是把 instructions、folders、hooks 等机制
组成部分逐项剥离。Memory 使用证据只作为诊断；机制优劣首先由任务结果决定。

v6 冻结第一版执行限制与调度授权：每个 CodingTask 最多 10 个 Attempts，每个 Attempt 的
Agent phase 独立使用 7200 秒 safety timeout；第 10 次仍未通过则整个 RepositoryScenario
fail-fast。正式 mechanism comparison 使用按 repetition 分块的平衡交错 schedule，但所有
harness/benchmark tests 通过后只生成并展示计划，必须获得用户新的明确批准才能启动付费或正式 runs。

v7 增加 Attempt 级行为回退测量，并冻结第一批机制范围。Regression 的来源不限于 hidden tests：
harness 在 CodingTask entry 和每个 Attempt 的冻结代码快照上运行稳定的 visible/hidden guard
tests，分别记录两类 `PASS -> candidate-caused non-pass`，再提供 any-source 总览。第一批计划只含
none calibration、AIWikiNoRouterMemory 和 SelfImprovementLoopMemory；最后一个使用 upstream
self-improvement 的 capture，并配套 upstream pre-flight-check 完成下一 CodingTask 的 retrieval。

v8 闭合 RepositoryScenario 与 Evaluator 的执行契约：权威 visible/hidden guards 都来自
harness-owned immutable assets，candidate 只能提供被测源码；BenchmarkSuite 拥有 canonical
AttemptPolicy 与 phase deadlines，任何 ExperimentPlan override 都只能产生 non-canonical 结果。
Evaluator、setup、cleanup 和 finalization 都有独立 safety deadline；效率指标使用明确的
CodingTaskOutcome 与独立的 first-green observation，
continue policy 通过跨 CodingTask 的 open-regression ledger 保留未恢复回退；每题结束时由
MemorySetupManager 撤销 task-scoped contributions，只保留 durable MemoryState。

v8.1 只补实现边缘，不改变 v8 架构：用原子 `PositionReached` marker 与 sealed
`CodingTaskPositionJournal` 定义 reached/NotReached；为 ExperimentContaminated 增加保守 block scope
和整块 replacement 最低规则；明确 SetupRegression 不打开跨题 episode；统一 SWEBenchEvaluator 的
deferred 状态；用 typed `FailedBetweenPositions` 承载 seal 后、下一题 reach 前的 Scored failure；并把
declared-gateways OAuth refresh 与在途 stream revoke 纳入 F0 验收。这里的 declared gateways
分别指 model reverse proxy 与 OAuth HTTPS egress proxy，不假定一个 base URL 同时承载两类流量。

Agent 生命周期以 CodingTask 为单位：一个 CodingTask 创建一个 `CodingTaskSession`，该 CodingTask 的所有
Attempts 都在同一个 session 中继续；CodingTask 结束后销毁 session，下一个 CodingTask 使用全新
session。这样 session history 只帮助当前 CodingTask；跨 CodingTask 只允许 RepositoryScenario 明确声明的
candidate-code policy 与 MemoryState，主 memory 实验应优先 reset candidate code。

## 目标

Agent Memory Lab 用来设计并运行可复现的实验，比较完整外部记忆机制在连续 coding work
中的端到端表现。它可以制作和运行 benchmarks，但平台本身不是 benchmark。

核心实验问题是：

> 在固定 RepositoryScenario、CodingAgent、model/version、任务顺序、AttemptPolicy、PhaseDeadlinePolicy、
> ExecutionEnvironment、Evaluator 和 PublicFeedback protocol 的条件下，哪一种完整的
> MemoryMechanism 能让 CodingAgent 更可靠、更高效地完成一系列有序 CodingTasks？

被比较的单位是完整 `MemoryMechanism`，包括 capture、storage、retrieval、update、maintenance，
以及它为了工作所需的 instructions、folders、skills、tools 和 hooks。主实验不把这些组成部分
当成需要从机制效果中排除的“杂质”。因此 core benchmark 不要求 placebo；如果以后要回答
“某个机制为什么有效”，再建立单独标记、可选的 ablation suite。

Agent Memory Lab 的主要目标不是再次证明“memory 一般是否有用”，也不以 memory 调用次数
给机制排名。`none` 可以作为 calibration baseline，检查机制是否反而降低表现或 benchmark
是否缺少区分度；`seeded-readonly` 是 diagnostic reference condition，不与从运行中自行
形成记忆的生产机制混进同一个排行榜。只有明确声明 seed provenance、private-information
例外和隔离规则的 BenchmarkSuite 才能把某个 seeded Variant 标为 oracle upper bound。

- 被测对象：生产 `MemoryMechanism`（AIWikiNoRouter、SelfImprovementLoop，以及后续经验证的 Chat2Skill adapter 等）；
  同一 contract 也承载 none calibration 和 seeded diagnostic conditions。
- 做题者：CodingAgent（Claude Code、Codex）。
- 标准 benchmark：Coding Agent Memory Continuity Benchmark。
- 测试场景：RepositoryScenario（一个 repo、有序 CodingTasks、隐藏测试和参考答案）。
- 执行方式：ExecutionEnvironment（本地开发模式或 Docker 正式模式）。

### 测量顺序与机制优劣判定

正式比较按照以下优先级解释，不能因为一个很早失败的机制花费较少，就把它判为更优：

1. **正确性与有序进度（primary outcomes）**
   - `ScenarioCompletionRate`：在统一 AttemptPolicy 下完成整个有序 CodingTask sequence 的
     `Scored` BenchmarkRun 比例，completion 以 audit 后的 EffectiveBenchmarkRunOutcome 为准；
   - `OrderedCodingTaskProgress`：未完成整个 scenario 时，完成的最长有序 CodingTask
     前缀长度，以及停在哪个 task position；
   - `CodingTaskPassRateByPosition`：分别报告第 1、2、3……个 CodingTask 的通过率。
2. **达到同等正确结果时的效率（secondary outcomes）**
   - `FirstAttemptPassRateByPosition` 与 `AttemptsToGreen`；
   - `AgentModelTurnCount` 与 `AgentToolActionCount`；
   - total token usage、end-to-end wall-clock latency 和 monetary cost。
3. **可靠性与资格门槛**
   - `SetupRegressionRunRate`：mechanism setup 本身是否让原本通过的 guard 变坏；
   - `AnyRegressionIntroducingAttemptRate`，以及分开报告的
     `VisibleRegressionIntroducingAttemptRate` / `HiddenRegressionIntroducingAttemptRate`；
   - `RegressionFreeRunRate`、`VisiblePersistentRegressionCountAtTaskEnd` 与
     `HiddenPersistentRegressionCountAtTaskEnd`；
   - 重复运行之间的波动；
   - scored mechanism/protocol failures、infrastructure/benchmark invalid、泄漏和跨 Run 污染率。
4. **解释性诊断（不参与主排名）**
   - memory surface 的 read/write/query/context-injection evidence；
   - captured/retrieved/applied 等只有在具体 BenchmarkSuite 提供可操作定义时才计算的指标。

总 latency 与总 cost 必须包括 mechanism setup、indexing、maintenance、hook/tool overhead 和
机制自身的模型调用，不能只计算 CodingAgent 主对话。若两个机制的完成表现没有达到预先声明
的等价范围，先报告正确性差异；达到等价范围后才比较效率。若一个机制完成更多但成本也更高，
报告 effect-cost Pareto trade-off，不强行压成一个不透明总分。

本文不使用含糊的“step 数”作为指标：有序工作单元叫 `CodingTask`；同一道 CodingTask 内的
评估重试叫 `Attempt`；Agent 内部工作量分别记录 model turns 和 tool actions。

`CodingTaskPassRateByPosition(k)` 与 `OrderedCodingTaskProgress` 使用下文经 MemoryAudit 派生的
effective CodingTaskOutcomes。主报告分母固定为该 Variant 被安排运行当前
RepositoryScenario 的全部 `Scored` BenchmarkRuns；未到达第 k 个 CodingTask 的 Run 按未通过处理。
另行报告的 `ReachRate(k)` 与 `ConditionalPassRateAmongReached(k)` 只用于诊断，后者必须与
ReachRate 成对展示，不能单独用于 mechanism 排名。

每个 CodingTask position 保存两个正交事实，不能让“代码曾通过测试”掩盖之后的 mechanism failure：

```text
first_green_attempt: int | None

CodingTaskOutcome
  = Completed
  | Exhausted(max_attempts = 10)
  | MechanismFailed(phase)
  | ProtocolFailed(actor, reason)
  | NotReached
```

RunRecorder 仍保存 append-only ordered `TerminalCodingTaskFailureEvent`；它只包含会阻止当前题完成的
`Exhausted | MechanismFailed | ProtocolFailed`。普通 Attempt non-pass、candidate TIMEOUT 与
BehaviorRegression 分别留在 EvaluationSnapshot/Attempt/regression records，不进入这个 terminal journal。
单一 terminal outcome 使用固定 precedence
`ProtocolFailed > MechanismFailed > Exhausted > Completed`，`NotReached` 只用于未开始的位置。后续
finalization/cleanup failure 因而可以把原本准备写入的 Completed/Exhausted 提升为
MechanismFailed，但不能覆盖已经发生的 ProtocolFailed；BenchmarkRunDisposition 若变成排除类型则与
该 outcome 正交保留。同一 class 内使用最早 sealed event（最小 sequence number）作为
`primary_failure_event_id`，后来的同类 event 只追加诊断；因此 setup→cleanup 的两个
MechanismFailed、runtime→audit 的多个 ProtocolFailed 都不会因实现顺序产生不同 terminal reason。

每个 position 由 RunRecorder 中的一份 `CodingTaskPositionJournal` 表示。Harness 在开始
PreSetupEvaluation phase 前，先原子 append/fsync `PositionReached(k)` 并打开该 journal；marker 一旦
存在，即使 PreSetupEvaluation 随后失败，第 k 题也算 reached。`NotReached` 的唯一定义是“该 position
从未出现 PositionReached marker”，不能用“没有 Attempt”或“没有 EvaluationSnapshot”推断。

Position journal 在本题 raw CodingTaskOutcome（Scored）或 RunAbort（excluded）、MemoryCleanupRecord、
environment/credential close evidence 与所有 terminal incidents 都已封存后，由 lifecycle step 10
append/fsync `PositionSealed(k)`；
从此禁止追加 raw position event。以后才发现属于旧题的残留或污染时写 BenchmarkRunIncident/
MemoryAudit evidence：若在下一 position reach 前形成 Scored failure，同时封存 run-level raw
`FailedBetweenPositions`；否则由 post-run audit 派生 EffectiveOutcome。两条路径都绝不重新打开或修改
旧 journal。

`FirstAttemptPassRateByPosition(k)` 的分母同样是该 Variant 被安排运行当前 RepositoryScenario 的
全部 `Scored` BenchmarkRuns；只有 effective terminal outcome 为 `Completed` 且
`first_green_attempt == 1`
进入分子。`AttemptsToGreen` 的正式效率分布也只使用 terminal `Completed` 的
`first_green_attempt`，并且必须与该 position 的 ReachRate、PassRate、`Exhausted`、
`MechanismFailed`、`ProtocolFailed` 和 `NotReached` counts 一起展示；它位于“达到同等正确结果
之后”的效率层，不能脱离 primary outcomes 单独排名。run records 保存原始 CodingTaskOutcome 与
first_green_attempt，未来的
正式 statistical protocol 可以在不重跑 Agent 的情况下增加 censored/time-to-event 分析。若代码在
Attempt n 首次 green、随后 finalization/cleanup 失败，保留 `first_green_attempt=n` 作为诊断，但 terminal
outcome 是 `MechanismFailed`，不能算 Completed 或 first-attempt pass。

BenchmarkRun 的 terminal outcome 与是否进入效果分母也保持正交：

```text
BenchmarkRunOutcome
  = Completed
  | FailedAt(task_position, CodingTaskOutcome)
  | FailedBetweenPositions(
      after_task_position,
      before_task_position,
      incident_id,
    )

EffectiveBenchmarkRunOutcome
  = Completed
  | FailedAt(task_position, EffectiveCodingTaskOutcome)

BenchmarkRunDisposition
  = Scored
  | InfrastructureInvalid
  | BenchmarkInvalid
  | ExperimentContaminated

RunAbort(
  phase,
  target_task_position | None,
  reached_task_position | None,
  partial_state,
  evidence_integrity,
)
```

CodingTaskOutcome 与 BenchmarkRunOutcome 只要求 `Scored` runs 完整产生。被排除的 Run 若在一个已经
到达但尚未得到 terminal outcome 的位置中止，不能把该位置伪装成 NotReached；RunRecorder 封存
`RunAbort` 与 partial observations，只有后续未开始的位置标为 NotReached。运行前失败的
BenchmarkInvalid 使用两个 position fields 都为 None；workspace transition 已指向第 k 题但尚未写入
PositionReached 时，使用 `target_task_position=k, reached_task_position=None`；marker 已写入后失败则
两个 fields 都为 k。

`FailedBetweenPositions` 只用于一个 Scored candidate/mechanism-attributable protocol failure 在
`PositionSealed(k-1)` 之后、`PositionReached(k)` 之前被发现的情况。它引用一条已封存、带
`earliest_affected_task_position` 的 BenchmarkRunIncident；k-1 的 raw CodingTaskOutcome 保持不变，k
及以后仍为 NotReached，因此不会虚增 ReachRate(k)。Metrics 将它确定性映射为
`EffectiveBenchmarkRunOutcome.FailedAt(incident.earliest_affected_task_position, ProtocolFailed)`。
Infrastructure/benchmark/experiment failure 仍使用排除 disposition + RunAbort，不能借用这个 variant。

`Exhausted`、candidate/mechanism-attributable `MechanismFailed`、`ProtocolFailed` 和 post-run audit
violation 都产生非 Completed 的 EffectiveBenchmarkRunOutcome 并保持 `Scored`，作为 ITT failure 留在分母，
不能通过改名成 invalid 被排除。只有 harness/
container/control-plane failure、运行前就存在的 benchmark asset/schema 错误，或无法归属且污染比较的
experiment-level state 才使用三个排除 disposition；具体 replacement policy 必须在正式 runs 前预先
声明。

RunRecorder 同时 append-only 保存 `BenchmarkRunIncident`。一旦一个 candidate/mechanism-attributable
Scored failure 及其必要证据已经 sealed，后续 cleanup/close infrastructure incident 只能作为 secondary
incident，不能把该 Run 从 Scored 分母移走；若 incident 让后续隔离无法证明，scheduler 必须停止，
把可能受影响的后续 block 标为 ExperimentContaminated。只有在任何 Scored outcome 建立前发生，或
`evidence_integrity=false` 证明既有 outcome 本身无法验证时，InfrastructureInvalid 才排除当前 Run。
BenchmarkInvalid 与 ExperimentContaminated 仍可按其自身规则排除。

Raw CodingTaskOutcome/BenchmarkRunOutcome 永远 append-only，不由 MemoryAudit 回写。运行中已写入 raw
`FailedBetweenPositions` 的 incident 直接参与同一个 effective reducer；run seal 后才发现的 Audit verdict
必须尽可能从 timestamped
evidence 给出 `earliest_affected_task_position`；metrics 据此派生 protocol-qualified effective outcomes：
该位置之前保留 raw outcome，受影响位置变为 `ProtocolFailed`，之后的位置为 `NotReached`。如果一个
run-wide candidate/mechanism violation 无法安全定位，正式 main outcomes 使用保守 fallback
`earliest_affected_task_position=1`，因此该 Run 的 qualified ordered progress/pass numerators 为零；
raw first-green 与 raw task outcomes 仍可作为明确标记的 diagnostic 展示。这样 post-run audit failure
确定性地产生 `EffectiveBenchmarkRunOutcome.FailedAt(earliest_position, ProtocolFailed)`，不会一边让
Run 失败、一边继续贡献所有 per-position passes。没有需要保留的 top-level ProtocolFailed run variant。

### Behavior regression

这里的 regression 指行为回退，不以 hidden test 为唯一来源，也不以“文件被修改过”作为判据。
RepositoryScenario 必须声明一组具有稳定 test id 的 regression guards，并把它们标记为
`visible` 或 `hidden`。每个 authoritative guard 还必须声明 harness-owned source、content hash、
evaluator mount path、selector、role 和 flaky policy。`visible` 表示 Agent 可以读取一份相同内容的
只读公开副本，不表示 candidate workspace 中的可写文件可以成为权威测试来源；`hidden` source
始终留在 private assets。harness 把冻结的 candidate product source 与 immutable authoritative
guards 组合到 ephemeral evaluator 中运行；在两个相邻、
可比较的 `EvaluationSnapshot` 之间，同一 guard 从 `PASS` 变成由当前比较区间内的 mechanism
setup 或 candidate state 导致的 `FAIL`、`ERROR`、`TIMEOUT`、非协议预期的 `SKIP/XFAIL` 或
`NOT_COLLECTED`，就产生一个
`BehaviorRegression`。

Scenario validator 必须验证所有 authoritative guard hashes，并证明 Agent 可见的 guard copy 属于
protected assets。Evaluator 在每次运行前从 RepositoryScenario bundle 重新装入权威版本，只从
candidate snapshot 取得被测源码。candidate 内同路径 visible copy 若与 manifest hash 不同，记录
`GuardAssetDivergence`；运行前 pristine bundle 自身不匹配属于 `BenchmarkInvalid`，setup/Agent
执行后产生的 divergence 则形成 `ProtocolFailed(actor=mechanism|candidate|unknown)`，保持 `Scored` 并终止
当前 Run。两者都不能制造 PASS、recovery 或 regression-free 证据。Agent 自己新增的测试可以作为
transcript/diagnostic evidence，但不自动成为 authoritative guard。

Actor 不能只从当前 lifecycle phase 硬编码。harness 使用最近一次 clean hash、AppliedMemorySetupRecord
owner、process/tool event、hook/sidecar identity 与 workspace observer evidence 做 typed attribution：
pre-setup carry-state divergence 通常指向 previous-task candidate activity；clean pre-setup 到 task-entry
之间才可能归 mechanism setup；Attempt 内仍要区分 Agent tool 与 mechanism-owned hook/sidecar；cleanup
也使用同一 evidence。证据不足时使用 `actor=unknown` 的 Scored ProtocolFailed，不能降级成可排除的
infrastructure failure。

每个 CodingTask 至少保存这条时间序列：

```text
PreSetupEvaluation
→ TaskEntryEvaluation（post-setup、pre-Agent）
→ Attempt 1 EvaluationSnapshot
→ Attempt 2 EvaluationSnapshot
→ ...
```

`PreSetupEvaluation -> TaskEntryEvaluation` 的回退单独记为 `SetupRegression`；
`TaskEntryEvaluation` 发生在 MemorySetupPlan 已 materialize、结构性 preflight 已通过之后，但在
第一次 Agent model call 之前，因此 `TaskEntryEvaluation -> Attempt 1` 才是 Attempt 1 regression。
两者不能混算。WorkspaceManager 同时证明 setup 没有改动声明外的 candidate-code paths；即使没有
路径越界，repo-visible memory assets 若改变了行为，仍可由这对 snapshots 观察到。
Setup regression 同样分别报告 visible/hidden source rates；`SetupRegressionRunRate` 是“任一 source
出现 setup regression”的 Run-level boolean rate，不把两类 raw test counts 相加。

- `TaskEntryRegression` 比较 task-entry baseline 与当前 Attempt，回答“本题开始时正常的行为现在
  是否仍正常”；
- `NewAttemptRegression` 比较相邻 snapshots，回答“这一 Attempt 是否新引入回退”。某个测试在
  Attempt 1 被修成 PASS、Attempt 2 又被破坏，也属于后者；
- Agent 在一次 Attempt 内暂时改坏、提交前又修好，不算 Attempt-boundary regression；
- Attempt 引入的 regression 即使以后被修复，形成它的前后 snapshots 也保留在 append-only
  records 中，离线 reducer 仍会重建该事件，不能被最终绿色结果抹掉。

正式数据不能直接采用 Agent transcript 中偶然出现的 `pytest` 输出：Agent 可能只跑子集、完全
没跑或输出无法稳定解析。`visible` 的含义是 Agent 有权看到该测试，不代表观察者属于 Agent；
harness 仍要在每个冻结 snapshot 上统一重跑 visible guards，然后运行 hidden guards。core-v1
即使 visible guards 失败也继续运行 hidden guards，以保持两类 coverage 一致；若未来某 suite
采用 visible-first gating，未运行的 hidden partition 必须记录成 `NOT_RUN(reason=...)`，不能记成
“零 hidden regression”。

报告必须分开给出 `VisibleRegressionIntroducingAttemptRate` 与
`HiddenRegressionIntroducingAttemptRate`，因为两组测试数量、可见性和修复机会不同，不能把 raw
test counts 直接相加后排名。`AnyRegressionIntroducingAttemptRate` 只回答一个 Attempt 是否在任一
已观测 partition 引入至少一个 regression；只有协议要求的 partitions 都成功观测且均无回退时，
该 Attempt 才能判为 regression-free。另行报告 `RegressionFreeRunRate`、source-separated
persistent counts、恢复比例与恢复所需 Attempts；any-source 只提供“是否存在”的 boolean/rate，
不合并 raw test counts。raw count 只作诊断；正式
比较应使用 per-Attempt rate 或 per-Run macro aggregation，避免 Attempts 更多的机制因为暴露机会
更多而被机械惩罚。

```text
SourceRegressionIntroducingAttemptRate
  = 该 source 至少出现一个 NewAttemptRegression 的有效 Attempts
    / 该 source 在前后 snapshots 都可比较的有效 Attempts

RegressionFreeRunRate
  = 所有协议要求 partitions 在 setup/全部有效 Attempts 均可比较，
    且从未出现 SetupRegression 或 any-source NewAttemptRegression 的 Scored BenchmarkRuns
    / 该 Variant 的全部 Scored BenchmarkRuns
```

只要一个 Run 有协议要求的 partition 未执行、缺 baseline 或无法比较，它就不能进入
regression-free 分子；另行报告 `RegressionCoverageIncompleteRunRate`。这与“没有观察到回退”严格
区分，避免把 hidden suite 没运行误写成安全。

上述相邻 snapshot transitions 仍然是 CodingTask-local。对于 `continue` code-state policy，metrics
另外只为 candidate-caused `NewAttemptRegression` 维护 source-separated、run-level
`OpenRegressionEpisode` ledger：stable guard 第一次在可比较 snapshot 中由 PASS 变为 non-pass 时
打开 episode；只要同一 guard 在后续 CodingTasks 仍 active 且未恢复，该 episode 就继续计入
task-end/run-end persistent regression，即使新 CodingTask 的 pre-setup snapshot 已经是 FAIL。
`SetupRegression` 是 `PreSetupEvaluation -> TaskEntryEvaluation` 产生的一次 task-local
BehaviorRegression event；它不会打开 OpenRegressionEpisode。cleanup 移除 setup surface 既不是
Agent recovery，也不需要 episode closure reason；下一题若 setup 再次引入回退，就记录一条新的独立
SetupRegression。

只有观察到 PASS 才记录 `recovered`；guard 被 suite 正式退役记录 `guard_retired`，不能伪装成恢复；
`reset` boundary 以 `reset_boundary` 关闭上一题 episode并为下一题建立新 baseline，也不把 reset 记成
Agent recovery。若 active guard 出现 `NOT_RUN`、缺 snapshot 或其他 coverage gap，episode 保持 open，
`recovery_status=unknown`，同时增加 coverage-incomplete；未观察绝不关闭 episode。后来才激活的 guard
从第一次可比较 observation 建立 baseline。这样 task-local attribution 与跨题 persistence 不会互相
混淆。

Evaluator/container/provider 自身失败属于 `InfrastructureInvalid`，不算 candidate regression；
`NOT_RUN` 是未观测，不是 PASS；已知 flaky tests 必须在 scenario authoring/preflight 时排除并记录；
测试资产被删除或篡改优先属于 protected-file/protocol violation；若可归因于 candidate/mechanism，
使用 Scored `ProtocolFailed`，不能排除出分母。Regression 位于正确性与进度之后
的可靠性维度：一个什么都不改、始终做不完任务的机制，不能凭“零 regression”胜过完成更多任务的
机制。

### 公平比较协议

- 一个 head-to-head comparison block 中，Variant 之间只能改变 `MemoryMechanism`；Agent、
  model/version/parameters、RepositoryScenario、CodingTask 顺序、AttemptPolicy、PhaseDeadlinePolicy、
  Evaluator、feedback policy 和 ExecutionEnvironment 必须相同，并且来自同一 suite-owned canonical
  protocol。
- Claude 与 Codex 分层比较，不能先混成一个 mechanism 分数；reset 与 continue scenarios 也
  分开报告。reset 更容易隔离 external memory 能力，continue 更接近持续开发，两者回答不同问题。
- 所有生产机制获得相同的初始公开信息，不能读取 private facts、hidden tests 或 reference
  solutions。机制可以从公开 repo 构建自己的 index，但 setup 时间和成本必须计入总成本。
- 每个 BenchmarkRun 使用全新隔离状态；Variant 之间不共享 MemoryState。正式 comparison
  以 `CodingAgent × RepositoryScenario × repetition` 为 block，每个 block 包含各 comparison
  Variant 的一个完整 BenchmarkRun；scheduler 平衡不同先后位置，再使用记录过的 seed 决定
  等价顺序，避免时间、provider 状态、冷启动或限流与某个机制绑定。它绝不改变 Run 内部的
  CodingTask 或 Attempt 顺序。pilot、smoke 和 diagnostic runs 可以顺序执行，但必须标为
  `non-comparative`。
- 正式 BenchmarkSuite 应包含多个 RepositoryScenarios；跨 repo 的结论来自对多个独立
  scenarios 的分层汇总，不允许 MemoryState 从一个 RepositoryScenario 带到另一个。
- RepositoryScenario 的有序 CodingTasks 必须包含明确的知识复用机会，例如早期任务暴露的
  约束在后续任务再次有用、旧知识需要更新，或无关信息形成干扰；否则 workload 无法有效区分机制。

### Experiment contamination 与 replacement

`ExperimentContaminated` 必须按 comparison block 保守归属，不能在看到结果后选择性删除某个 Variant：

```text
能证明 earliest_affected_block
  -> 从该 block 起，直到下一 verified clean isolation boundary 的 blocks 全部 contaminated

只能证明 last_verified_clean_boundary
  -> 该 boundary 之后的 blocks 全部 contaminated

两者都不能证明
  -> 当前 formal ExperimentPlan 的全部 blocks contaminated
```

Contaminated records 永久保留，只从正式 effect estimation 排除。正式 runs 前的 replacement policy
至少必须冻结以下最低形态：

- 整个 comparison block 替换，不能只重跑其中一个 mechanism/表现较差的 Run；
- CodingAgent、RepositoryScenario、Variant 集合、model/version、canonical policies 与 execution image
  结构等同；
- replacement seed 由 `original_seed + original_block_id + replacement_ordinal` 确定性派生；
- replacement block 重新进入完整的平衡交错 schedule，不能按 mechanism 分组追加到末尾；
- manifest 保存 `supplemental_batch_id`、`replacement_of`、reason、ordinal、derived seed 与 planned/actual
  order；
- formal plan 预先声明有限 `max_replacement_blocks` 和 worst-case cost 时，用户对该 plan 的明确执行批准
  才覆盖额度内补跑；超过额度、改变结构或没有 allowance 时必须重新请求批准。

完整的置信区间、配对 estimator、repetition/power 依据和 supplemental-batch analysis 仍属于正式付费
gate 的 BenchmarkSuite statistical protocol；在看到 formal outcomes 后才选择这些规则是不允许的。

“下一个 CodingTask”指同一个 RepositoryScenario、同一个 repo 演进场景中的下一道题。
下一 `Attempt` 仍属于同一道 CodingTask 并继续同一个 CodingTaskSession；另一个 repo 属于新的
RepositoryScenario 和独立 BenchmarkRun，MemoryState 不跨过去。

### Memory 使用证据

不存在对所有机制都公平的单一“是否调用 memory”布尔值：AI Wiki 可能通过文件读写工作，MCP
机制通过 tool query 工作，hook 可能自动注入 context，而 prompt-only 机制甚至没有显式调用。
`MemoryMechanism` 只通过 contributions 声明自己需要安装什么；`MemorySetupManager` 从
contribution 类型确定性推导 expected integration surfaces。materialize 后由 harness-owned
observer 根据实际 CodingAgent 与 ExecutionEnvironment 计算 coverage，并把 applied contributions、
derived surfaces 与 coverage 写入 `AppliedMemorySetupRecord`。机制本身不知道 Docker/filesystem
tracing 细节，因此不能声明 observer coverage。harness 再独立记录规范化的 `MemoryUsageEvidence`，
例如 read、write、query、hook-fired 和 context-injected。

这些 evidence 用于确认 integration 正常和解释机制为什么成功或失败，不用于直接排名：调用十次
可能表示 retrieval 很差，只调用一次也可能在关键处解决问题。证据还必须携带 observer 与 coverage；
例如 MCP tool call 可以精确记录，而没有 filesystem tracing 时，文件读取只能报告可观测下界，
不能把“未观察到”误写成“没有使用”。setup 未正确安装属于 preflight failure；setup 已正确安装、
但运行中没有观察到使用证据，仍是有效实验结果，因为 discoverability 和 activation 本来就是完整
mechanism 表现的一部分。coverage 不完整只降低诊断证据强度，不单独使 Run invalid。

## 命名原则

名称应让第一次看到代码的人不阅读架构教材也能猜到用途。架构概念可以写在
文档里，但不强迫目录名使用 `domain`、`port`、`adapter` 等术语。

| 旧名称 | 新名称 | 原因 |
|---|---|---|
| `membench2` | `Agent Memory Lab` | 平台负责完整实验生命周期，不是一套 benchmark |
| `GoldAgent` | `ReferenceSolutionAgent` | 明确表示它应用已知正确答案，只用于诊断 benchmark |
| `World` / `BenchmarkCase` | `RepositoryScenario` | 它是一个 repo 随有序 CodingTasks 演进的完整场景 |
| `Task` | `CodingTask` | 明确表示这是 scenario 中的一道 coding problem，不是通用工作项 |
| `TaskAgentSession` | `CodingTaskSession` | 明确 session 的生命周期属于一道 CodingTask |
| `domain/` | `models/` | 这里放 typed data models，不是常量，也不是业务实现 |
| `ports/` | `interfaces/` | 直接说明这里定义调用契约，不放具体实现 |
| `adapters/` | `implementations/` | 直接说明这里放 Claude、Codex、Docker 等具体实现 |
| `RuntimeBackend` | `ExecutionEnvironment` | 明确表示“命令在哪里、以什么隔离等级执行” |
| `ArtifactStore` | `RunRecorder` / `run_records/` | 明确表示保存每次运行的证据，而不是泛指构建产物 |
| `Arm` | `Variant` | 表示一个实验配置变体，例如 none 与 seeded-readonly |
| `Trial` | `BenchmarkRun` | 表示某个 Variant 的一次完全独立运行 |
| `runner/` | `experiment_orchestrator/` | 明确表示它协调 Experiment 与 BenchmarkRun 生命周期 |
| `world_builders/` / `case_builders/` | `scenario_builders/` | 表示它们负责制作 RepositoryScenario |
| `spikes/` | `feasibility_checks/` | 表示这些代码只验证技术可行性，不进入正式运行 |

各 surface 使用固定形式，不自行缩写：

| Surface | Canonical name |
|---|---|
| 产品展示名 | `Agent Memory Lab` |
| repo / distribution | `agent-memory-lab` |
| Python import package | `agent_memory_lab` |
| CLI command | `memorylab` |
| benchmark 展示名 | `Coding Agent Memory Continuity Benchmark` |
| benchmark id / directory | `coding_agent_memory_continuity` |
| 第一套 suite id | `core-v1` |

## 核心术语

### Benchmark、BenchmarkSuite、RepositoryScenario、CodingTask

命名层级固定为：

```text
Agent Memory Lab
└── Coding Agent Memory Continuity Benchmark
    └── BenchmarkSuite: core-v1
        └── RepositoryScenario: flask-extension-sequence
            ├── CodingTask: add-cache
            ├── CodingTask: add-invalidation
            └── CodingTask: fix-concurrency
```

- `Coding Agent Memory Continuity Benchmark`：对外命名的评估协议，比较完整 MemoryMechanism
  能否让 agent 在连续 coding work 中更可靠、更高效地完成有序 CodingTasks。
- `BenchmarkSuite`：不可变、版本化的 RepositoryScenario id/content-hash references，
  加上一份 scoring 和 protocol manifest；例如 `core-v1`。
- `RepositoryScenario`：一个 repo 随一系列有序 CodingTasks 演进的完整测试情境。
- `CodingTask`：RepositoryScenario 中的一道具体代码修改要求。

RepositoryScenario 至少包含：

一个完整考场，不只是被测 repo。它至少包含：

```text
repository source/base commit
+ ordered CodingTasks
+ harness-owned visible guard bundle available read-only to the Agent
+ harness-owned private evaluators/hidden guard bundle
+ stable regression-guard ids, source hashes, evaluator mount paths, visibility and flaky exclusions
+ facts and relationships
+ reference solutions
+ code reset/carry policy
= RepositoryScenario
```

### ExperimentPlan、Variant、BenchmarkRun

例如下面的 diagnostic ExperimentPlan 展示如何在 `core-v1` 的 Flask scenario 上展开
`none` 和 `seeded-readonly`，各运行三次；它只说明层级，不构成生产机制排行榜：

```text
ExperimentPlan
└── BenchmarkSuite: core-v1
    └── RepositoryScenario: flask-extension-sequence
        ├── Variant: none
        │   ├── BenchmarkRun: none-run-001
        │   ├── BenchmarkRun: none-run-002
        │   └── BenchmarkRun: none-run-003
        └── Variant: seeded-readonly
            ├── BenchmarkRun: seeded-run-001
            ├── BenchmarkRun: seeded-run-002
            └── BenchmarkRun: seeded-run-003
```

- `ExperimentPlan`：必须 pin 一个 BenchmarkSuite；可以选择该 suite 的明确 scenario subset，
  并声明准备比较什么、每个配置运行几次和 scheduling policy。正式 comparison 只能 resolve
  suite-owned canonical AttemptPolicy/PhaseDeadlinePolicy，不能静默重写。
- `Variant`：一组固定配置，通常只改变 memory mechanism。
- `BenchmarkRun`：一个 Variant × 一个 RepositoryScenario × 一次 repetition 的独立执行；
  拥有自己的 workspace 和 memory。
- `CodingTaskSession`：CodingAgent 为一道 CodingTask 建立的连续会话；只在该 CodingTask 内存活。
- `Attempt`：一道 CodingTask 的一次完整“Agent 工作 → 私有评估 → 可选公开反馈”循环；其中只有
  Agent 工作阶段通过该 CodingTask 的 CodingTaskSession 执行。

Attempt 是评估、Agent-phase 执行限制和证据记录的边界，不是新的 Agent session、进程或
container 的边界。

第一版 `core-v1` 的 scoring/protocol manifest 拥有一份 Variant 之间完全相同的 canonical typed
policies：

```python
@dataclass(frozen=True)
class AttemptPolicy:
    max_attempts_per_coding_task: int = 10
    agent_phase_timeout_seconds: int = 7200

@dataclass(frozen=True)
class PhaseDeadlinePolicy:
    agent_phase_close_timeout_seconds: int
    memory_setup_timeout_seconds: int
    evaluation_invocation_timeout_seconds: int
    evaluation_phase_timeout_seconds: int
    evaluation_overhead_margin_seconds: int
    finalization_timeout_seconds: int
    memory_cleanup_timeout_seconds: int
    environment_close_timeout_seconds: int
```

`BenchmarkSuite` 是 canonical policy 的唯一所有者。ExperimentPlan 默认只引用并 resolve suite
policy；为了让 unit、smoke、diagnostic runs 可以快速验证 timeout path，CLI 可以接受显式 override，
但必须把整个 plan 标为 `non-canonical`、`non-comparative`，在 manifest 记录 override 与原始 suite
value，且不得生成官方 suite score。正式 Variant 之间不能使用不同 policy。

`agent_phase_timeout_seconds` 只限制一次 Attempt 的 Agent phase；每个新 Attempt 都从零重新
计时，不覆盖 mechanism setup、Evaluator 或 finalization。它是防止 Agent process 无限运行的
safety ceiling，不是跨 CodingTasks 共享的评分预算。setup、indexing、hooks、evaluation 和
finalization 的 latency/cost 仍全部记录，但不消耗 Attempt 次数。Agent phase 正常返回、报错或达到
该 deadline 后，close barrier 才开始自己的 `agent_phase_close_timeout_seconds`，两只 clock 不能互相
借用或重置。

`PhaseDeadlinePolicy` 只提供其他 lifecycle phases 的 safety ceilings，不是评分预算。所有 deadline
使用 monotonic clock，子操作的实际 deadline 为自己的 ceiling 与 parent phase 剩余时间二者的较小值；
重试或进入下一 contribution/invocation 不得重置 parent clock。phase intervals 固定为：

- agent-phase close：Agent 返回、报错或达到 agent-phase deadline 后，先原子把 AttemptGrant 置为
  REVOKING 并拒绝新请求，再 freeze/stop processes；覆盖 cancel/drain 在途 stream、两侧 active count 归零、usage/transcript
  seal 和 environment quiesce；超时即为 barrier failure，随后在 environment-close deadline 下强制销毁
  environment，并使用 infrastructure-incident rule；
- setup：调用 `build_coding_task_setup()` 前开始，覆盖 plan build、journaled materialization、render 与
  structural preflight，直到 setup complete 或 failure/timeout 已封存 partial journal；失败后的 rollback
  使用独立 memory-cleanup phase；
- evaluation：创建 ephemeral evaluator 前开始，覆盖 pristine overlay、全部 manifest-declared
  invocations 与 teardown，直到 sealed EvaluationExecutionResult；
- finalization：进入 finalization lease 前开始，覆盖 `finalize()`、local hooks 与 final evidence flush；
- memory cleanup：开始 rollback/reconciliation 前开始，直到所有 task-scoped surfaces 已撤销并封存
  cleanup verdict；
- environment close：cleanup 结束/失败，或 agent-phase close barrier failure 触发 emergency termination
  后开始，直到 container/process/credential resources 已销毁。

所有执行 candidate code 的 evaluator invocation 都必须在
`evaluation_invocation_timeout_seconds` 内，并且一份完整 EvaluationSnapshot 还受
`evaluation_phase_timeout_seconds` watchdog 保护。RepositoryScenario validator 必须先从 manifests
编译确定性的 `EvaluationInvocationPlan`（stable invocation ids、顺序/并发组和 required partitions）；
core-v1 的 sequential plan 必须满足：

```text
evaluation_phase_timeout_seconds
  >= required_invocation_count * evaluation_invocation_timeout_seconds
     + evaluation_overhead_margin_seconds
```

未来的并发 plan 必须提供等价、可验证的 worst-case bound，不能只检查 phase timeout 大于一个
invocation timeout。具体 canonical 数值随 suite version pin，不能由 Evaluator adapter 自行 hardcode。

Timeout attribution 必须由 typed result 明确记录，不能仅凭 exit code 猜测：

- 已进入 harness-owned、带稳定 guard/invocation identity 的 candidate execution，因为 candidate
  import、collection 或测试代码卡死而超时，记 `TIMEOUT(attribution=candidate)`，可以构成
  correctness failure 或 BehaviorRegression；
- evaluator runner、container、transport 或 control plane 本身失败，或 whole-phase watchdog 到期后
  无法把 failure 归到一个 candidate invocation，未完成 observations 记
  `NOT_RUN(attribution=infrastructure)`，再使用统一 infrastructure-incident rule；尚无可信 Scored
  failure 时 disposition 为 `InfrastructureInvalid`；
- mechanism-owned setup、initializer、finalization hook 或 cleanup surface 超过自己的 deadline，记为可计分的
  `mechanism-failure` reliability outcome，并在 completion 的 ITT 分母中按未完成处理，不能排除成
  `InfrastructureInvalid`；
- environment close/barrier 无法在 deadline 内证明 quiescent，仍按现有 fail-closed 规则记录
  infrastructure incident 并使用统一 helper；绝不把不稳定 snapshot 交给 Evaluator。

达到 7200 秒时，ExecutionEnvironment 必须通过同一个 lease close barrier 停止 Agent activity。
若 barrier 成功，Evaluator 仍检查冻结的 candidate snapshot：通过则 CodingTask 通过；未通过则
该 timeout Attempt 计入 10 次上限。若 barrier 失败、无法证明环境稳定，则记录 infrastructure
incident、跳过不稳定 snapshot，并由统一 helper 决定 disposition，不能伪装成 mechanism 的一次正常失败。

第 10 个有效 Attempt 仍未通过时，当前 CodingTask 与整个 RepositoryScenario 失败，后续
CodingTasks 标记为 `NotReached`，不得继续执行。不存在额外的 run-level 评分预算；token usage、
monetary cost 与 latency 是结果指标，不决定是否进入下一 CodingTask。

Variant 只是配置，不能拥有可变状态。BenchmarkSuite 只负责展开与聚合，不拥有运行状态；
不同 BenchmarkRun 之间绝不共享 workspace、memory、feedback 或 credential state，
MemoryState 也不跨 RepositoryScenario。

## 可替换 interfaces 与 implementations

`interface` 的意思是“调用者和实现之间的承诺”。它只说明输入、输出、错误和
不变量，不包含 `claude` 命令、Docker 参数或 pytest 实现。

例如：

```python
# interfaces/coding_agent.py：只定义承诺
class CodingAgent(ABC):
    def start_coding_task_session(self, request: StartCodingTaskSessionRequest) -> CodingTaskSession: ...

class CodingTaskSession(ABC):
    def run_agent_phase(
        self,
        request: AgentPhaseRequest,
        transport: AgentProcessTransport,
    ) -> AgentPhaseResult: ...

    def finalize(
        self,
        request: FinalizeCodingTaskSessionRequest,
        transport: AgentProcessTransport,
    ) -> CodingTaskSessionSummary: ...

# implementations/agents/claude_code.py：履行承诺
class ClaudeCodeAgent(CodingAgent):
    def start_coding_task_session(self, request) -> CodingTaskSession:
        # 返回新的逻辑 session；首次 agent phase 创建 provider session，后续 phase 只恢复它
        ...
```

每个 Attempt 只调用一次 `run_agent_phase()`：第一次接收 initial CodingTask input；失败后的
下一次调用接收通过 FeedbackLeakGuard 的 PublicFeedback、新 Attempt id 和相同的 resolved
AttemptPolicy。它只负责
Agent 工作阶段，不运行 evaluator，也不生成 PublicFeedback。Claude/Codex implementation
可以使用长驻进程，也可以在同一 CodingTask container 内用稳定 session id 恢复 CLI；这是
implementation detail，但 contract 必须证明上下文确实连续。下一 CodingTask 调用
`start_coding_task_session()` 时必须返回全新的逻辑 session；它的第一次 Agent phase 必须创建新的
provider session，绝不能恢复上一 CodingTask。

`finalize()` 不是新的 Attempt，也不能再让 Agent 修改 candidate code。orchestrator 在 CodingTask
终止路径调用它一次，用于关闭逻辑 session、触发允许的本地收尾行为并返回最终 session
summary。第一版 finalize 严格禁止模型调用与外部网络，只能终止 provider process、解析剩余
events，并 flush 已声明的本地 memory state；未来若需要 model-assisted finalization，必须
新增独立限额、单独计费的 typed grant，不能复用 AttemptGrant。

调用者只依赖 `CodingAgent`，因此切换 Claude Code、Codex 或诊断用的
ReferenceSolutionAgent 时，不需要修改 execute_run。

| Interface | 具体 implementations |
|---|---|
| CodingAgent | claude_code / codex / reference_solution（diagnostic only） |
| MemoryMechanism | none（calibration）/ seeded_readonly（diagnostic）/ AIWikiNoRouterMemory / SelfImprovementLoopMemory / 后续经验证的 Chat2Skill adapter（production） |
| ExecutionEnvironment | local / docker |
| Evaluator | PytestEvaluator / SWEBenchEvaluator（deferred；不注册、不进入 core-v1/batch-1） |
| FeedbackProjector | sanitized_failure_feedback；后续可增加其他公开策略 |

## 目录

```text
agent-memory-lab/
├── src/agent_memory_lab/
│   ├── models/                       # typed data structures；零 I/O
│   ├── interfaces/                   # 调用契约；不放具体实现
│   │   ├── coding_agent.py
│   │   ├── memory_mechanism.py
│   │   ├── execution_environment.py
│   │   ├── evaluator.py
│   │   └── feedback_projector.py
│   ├── experiment_orchestrator/
│   │   ├── execute_experiment.py     # 展开 suites/scenarios/variants/repetitions
│   │   └── execute_run.py            # 一次 BenchmarkRun 的生命周期控制器
│   ├── benchmark_suite/              # suite manifest loader + validator
│   ├── repository_scenario/          # scenario loader + validator
│   ├── memory/
│   │   ├── registry.py               # mechanism id -> factory；只负责选择
│   │   ├── setup_manager.py          # 每个 CodingTask build + materialize 一次
│   │   ├── setup_plan.py             # per-CodingTask 不可变 MemorySetupPlan
│   │   ├── integration_points.py     # 可扩展的机制嵌入面
│   │   ├── contributions.py          # provider-neutral setup contributions
│   │   ├── contribution_appliers.py  # 每类 contribution 的安装策略
│   │   ├── state_observer.py         # snapshot/diff/read/write attribution
│   │   └── audit.py                  # ExperimentPlan 全部 runs 后的 memory/leak audit
│   ├── implementations/
│   │   ├── agents/
│   │   │   ├── claude_code/          # coding-task session/resume/parser/instruction+hook renderers
│   │   │   ├── codex/                # coding-task session/resume/parser/instruction+hook renderers
│   │   │   └── reference_solution.py
│   │   ├── memory_mechanisms/
│   │   │   ├── none.py
│   │   │   ├── seeded_readonly.py
│   │   │   ├── ai_wiki.py
│   │   │   └── self_improvement_loop.py
│   │   ├── execution/                # local / docker
│   │   └── evaluators/               # PytestEvaluator；SWEBenchEvaluator deferred
│   ├── workspace/                    # 候选代码状态、reset、patch、checkpoint
│   ├── feedback/                     # private evaluation -> public feedback
│   ├── authentication/               # per-CodingTask 最小认证 + Attempt grants
│   ├── model_gateway/                # Docker agent 唯一允许的模型网络出口
│   ├── run_records/                  # transcripts、patches、results、manifest
│   ├── metrics/                      # 从 run records 计算指标
│   ├── reports/                      # 把指标渲染成 Markdown/JSON/HTML
│   └── cli/
│       ├── main.py                   # 解析命令行
│       └── build_application.py      # 选择并组装具体 implementations
├── benchmarks/
│   └── coding_agent_memory_continuity/
│       ├── repository_scenarios/     # benchmark-level immutable scenario store
│       └── suites/
│           └── core-v1/
│               └── suite.yaml        # versioned ids + content hashes + scoring protocol
├── experiment_plans/                 # 要比较的 variants 与重复次数
├── tools/
│   ├── scenario_builders/             # 离线制作 RepositoryScenario
│   └── feasibility_checks/           # OAuth、gateway、hook、session extraction 等验证
└── tests/                             # unit / interface contract / integration / smoke
```

## 目录逐项说明

### `src/agent_memory_lab/models/`

- **上游**：interfaces、experiment_orchestrator 和所有 implementations 都会引用。
- **负责**：保存不可变 typed data structures，例如 `ExperimentPlan`、`Variant`、
  `BenchmarkRunId`、`AttemptResult`、`TestObservation`、`EvaluationSnapshot`、
  `TestVisibility`、events 和 typed errors。
- **下游**：无；不读文件、不运行 Docker、不调用网络。
- **为什么需要**：让所有 module 对字段含义达成一致，避免跨层传裸 `dict`。

这里不是 constants。真正的固定字面值若存在，应放进明确命名的 enum 或
`constants.py`；`models/` 保存的是有结构、有语义的数据。

### `src/agent_memory_lab/interfaces/`

- **上游**：experiment_orchestrator 调用这些 interfaces；implementations 实现它们。
- **负责**：定义输入、输出、错误类型、调用顺序和安全不变量。
- **下游**：只依赖 models。
- **为什么需要**：让高层流程不依赖 Claude、Codex、Docker 或 pytest 的细节。

这里不允许出现 `subprocess.run(["claude", ...])`、`docker run` 或 pytest 命令；
这些属于 implementations。

### `src/agent_memory_lab/experiment_orchestrator/`

- **上游**：cli 或 integration tests。
- **负责**：决定实验和单次运行的执行顺序。
- **下游**：interfaces、benchmark_suite、repository_scenario、memory、workspace、feedback
  和 run_records。
- **为什么需要**：生命周期顺序本身是 benchmark protocol，不能散落在各实现中。

`execute_experiment.py`：

```text
读取 ExperimentPlan
→ resolve 并验证指定的 BenchmarkSuite version
→ resolve suite-owned canonical AttemptPolicy/PhaseDeadlinePolicy；若存在显式 override，整份 plan
  强制标为 non-canonical/non-comparative
→ 选择 suite 内的 RepositoryScenarios（完整 suite 或明确标记的 subset）
→ 展开 RepositoryScenarios × Variants × repetitions
→ 为每个组合创建独立 BenchmarkRun
→ 编译 ExperimentSchedule：正式 comparison 按 repetition block 平衡交错；
  pilot/smoke/diagnostic 可顺序执行但标为 non-comparative
→ 调用 execute_run
→ 等所有 runs 封存后运行 MemoryAudit
→ 汇总 run IDs 与 audit verdicts
```

`execute_run.py`：

加载一个 RepositoryScenario，并严格执行下文“一次 BenchmarkRun 的生命周期”这一份
canonical state machine。这里不维护第二份步骤清单，避免安全顺序、finalization 或
evidence 规则发生漂移。

`execute_run` 只在每个 CodingTask setup 阶段调用 `MemorySetupManager`。Attempt 期间可能触发
Claude/Codex 原生 hooks，但那是 CodingTask 开始前已经安装好的 runtime behavior，不是
orchestrator 再次调用 MemoryMechanism。

同一 CodingTask 的 Agent session history 是允许的短期状态；它必须在下一 CodingTask 前销毁，不能
成为未经声明的跨 CodingTask memory carrier。candidate code 是否跨 CodingTask 则完全由
RepositoryScenario policy 决定，并记录在 manifest。

一个 BenchmarkRun 只属于一个 RepositoryScenario；完成后销毁其 workspace、MemoryState
和 credentials。BenchmarkSuite 只展开 runs 与聚合分数，不允许成为跨 scenario 的隐式
memory carrier。运行 scenario subset 时，报告必须标记为 subset，不能冒充完整 suite score。

### `src/agent_memory_lab/memory/`

- **上游**：execute_run 在每个 CodingTask 开始时调用；execute_experiment 在所有 runs 封存后
  调用 audit。
- **负责**：让一个 MemoryMechanism 为当前 CodingTask 生成不可变 `MemorySetupPlan`，在该 CodingTask 的
  workspace 中安装 provider-neutral contributions；CodingTask finalization 后按
  `AppliedMemorySetupRecord` 撤销 task-scoped surfaces、保留 durable MemoryState；观察声明过的
  memory state，并在
  ExperimentPlan 的所有 runs 封存后审计泄漏和越界。
- **下游**：MemoryMechanism interface、WorkspaceManager、agent renderers、
  ExecutionEnvironment 和 RunRecorder。
- **为什么需要**：让生命周期不需要理解 AI Wiki、skills 或具体 hook 文件，同时确保
  所有机制使用同一条 setup、记录和审计路径。

这个 module 不拥有具体 memory 策略。capture、store、retrieve、writeback 和 maintenance
仍然由具体 MemoryMechanism 定义；它只负责安装和记录机制已经声明的方案。
`registry.py` 只把 mechanism id 解析成 factory；它不 materialize files，也不管理
BenchmarkRun state。选择和安装保持两个职责。
`MemorySetupManager` 只协调 desired/applied contribution reconciliation 并选择 contribution
applier；真正改写 canonical workspace 的唯一所有者仍是 WorkspaceManager，agent-specific
rendering 仍由对应 CodingAgent 实现。撤销 task-scoped surfaces 是 harness cleanup，不会再次调用
MemoryMechanism，也不会清空 mechanism-owned durable state。

### `src/agent_memory_lab/implementations/`

- **上游**：只有 `cli/build_application.py` 和 implementation contract tests 直接选择它们。
- **负责**：提供 interfaces 的具体可运行代码。
- **下游**：CLI tools、Docker Engine、filesystem、provider-specific JSON parsers。
- **为什么需要**：把经常变化的外部工具细节留在局部，不污染 experiment_orchestrator。

子目录：

- `agents/`：Claude Code、Codex 和 ReferenceSolutionAgent。
- `memory_mechanisms/`：none、seeded-readonly、AI Wiki、SelfImprovementLoop 等机制定义；每个实现只负责
  生成 `MemorySetupPlan`，不直接掌握 BenchmarkRun 的执行顺序。
- `execution/`：LocalExecutionEnvironment 与 DockerExecutionEnvironment。
- `evaluators/`：core-v1 只实现 PytestEvaluator；SWEBenchEvaluator 明确 deferred，不进入 batch-1。

所有 Evaluator implementations 必须把一个冻结代码状态归一化成 typed
`EvaluationSnapshot`：每个 observation 包含稳定 test id、`visible | hidden`、outcome、执行状态和
candidate/infra attribution。Evaluator 可以分两阶段先执行 visible 再执行 hidden，但不能把
Agent 自己声称运行过的测试当成权威 snapshot。`PrivateEvaluationResult` 包含该 snapshot 与 task
correctness verdict；具体 pytest node id、SWE-bench 结果和错误输出只留在 implementation/private
records 中。

Evaluator 只接受 WorkspaceManager 冻结的 candidate product-source snapshot，以及
RepositoryScenario loader 验证过的 immutable authoritative guard bundle。它必须按 manifest hash
装入 visible/hidden guard code，不能从 candidate snapshot 读取权威断言。每个 candidate-executing
invocation 与整个 phase 都使用 resolved PhaseDeadlinePolicy；adapter 返回 typed timeout attribution，
不能自行决定把 timeout 排除为 infrastructure failure。

Docker evaluator materialize guard 时，必须用 `O_NOFOLLOW` 打开一次 authoritative source，基于
同一个已验证 regular-file descriptor 同时计算 manifest hash 与复制字节，并在复制后复核 source
identity/type/mode 以及 target identity/hash；禁止先按路径 hash、再重新按路径 copy 的 TOCTOU seam。
所有进入 Docker `--mount` grammar 的宿主 source（candidate、visible guard view、authoritative guard
overlay 与 memory mount）都必须在 render 参数前统一拒绝逗号。

### `src/agent_memory_lab/benchmark_suite/`

- **上游**：execute_experiment、`validate-suite` CLI 和 suite contract tests。
- **负责**：加载并验证不可变的 BenchmarkSuite manifest、scenario membership、版本、canonical
  AttemptPolicy/PhaseDeadlinePolicy 和 scoring/protocol metadata。
- **下游**：repository_scenario loader 和 models。
- **为什么需要**：让公开 benchmark 的成员与评分协议可以被 hash、版本化和复现，避免
  experiment plan 临时拼目录后仍声称得到官方 suite score。

它不执行 CodingTask，也不拥有运行状态；只把一个 suite 展开为明确的
RepositoryScenario references。

### `src/agent_memory_lab/repository_scenario/`

- **上游**：benchmark_suite、execute_run、`validate-scenario` CLI 和 scenario builder tests。
- **负责**：根据 suite manifest 中的 id/hash，从 benchmark-level
  `repository_scenarios/<id>/` 加载并预先校验 RepositoryScenario。
- **下游**：filesystem 和 models。
- **为什么需要**：确保 repo source、CodingTask specs、visible/hidden authoritative guard
  ids/source hashes/mount paths、flaky exclusions、reference solutions、reset policy 在花钱运行 agent
  之前已经完整且一致，并证明可写 candidate paths 不能成为权威测试来源。

它不保存可写代码；可写副本属于 workspace。

### `src/agent_memory_lab/workspace/`

- **上游**：execute_run。
- **负责**：管理一个 BenchmarkRun 的 canonical candidate code state。
- **下游**：RepositoryScenario、git 和 ExecutionEnvironment。
- **为什么需要**：把“代码现在应该是什么状态”与“代码在哪里执行”分开。

职责包括 materialize、CodingTask reset/continue、安装 per-CodingTask memory overlay、冻结
evaluator submission、计算 patch、protected-file guard 和 checkpoint。Evaluator 使用
私有副本，不能把 hidden tests 注入 canonical workspace。

每次 fresh/reset materialization 还由 WorkspaceManager 创建一个 deterministic isolated Git
baseline：使用固定 harness identity/time、空 template、禁用 system/global Git config，不读取宿主 Git
身份或 hooks。continue 必须继承一个仍为 real directory 的 `.git`；它在题间缺失或变形属于
workspace protocol divergence，并发生在下一次 `PositionReached` 之前。

### `src/agent_memory_lab/feedback/`

- **上游**：Evaluator 产出的 `PrivateEvaluationResult`。
- **负责**：projection、sanitization 和实时 `FeedbackLeakGuard`。
- **下游**：输出 `PublicFeedback` 给下一次 Attempt。
- **为什么需要**：这是 private hidden-test information 唯一允许变成 agent-visible
  information 的位置。

```text
PrivateEvaluationResult
→ FeedbackProjector
→ sanitize + FeedbackLeakGuard
→ PublicFeedback
```

`FeedbackLeakGuard` 必须在 PublicFeedback 交给下一 Attempt 前通过；它保护 private-to-public
seam。它不同于所有 runs 结束后才执行的 MemoryAudit，也不属于 contribution-phase 检查。
Visible guard 的名称和输出只有在 BenchmarkSuite feedback 白名单允许时才可投影；hidden guard
的 id、路径、断言和原始输出永远不能直接进入 PublicFeedback。Regression reducer 读取 sealed
private snapshots，不得绕过 FeedbackProjector 把 hidden regression 细节送回 Agent。

### `src/agent_memory_lab/authentication/`

- **上游**：DockerExecutionEnvironment 在创建 CodingTaskEnvironment 前调用。
- **负责**：通过 provider 官方支持的 isolated credential materialization，为一个
  CodingTaskSession 生成最小、独立、可销毁的 credential material。
- **下游**：CodingTask container 的 tmpfs credential directory；gateway 另外按 Attempt 划分
  budget、usage 和 rate-limit records。
- **为什么需要**：防止 agent implementations 各自复制整个 `~/.claude` 或 `~/.codex`，或把
  macOS Keychain 等宿主 secret store 当作可隐式导出的普通文件。

禁止把真实 credential 放进 image、workspace、run records 或长期 volume；是否需要
公开的 Authentication interface，在 container authentication feasibility checks 后决定；
在证据出现前不预先把它放进 `interfaces/`。per-CodingTask
credential 在 CodingTask 结束时与 CodingTaskSession 一起销毁，绝不带到下一 CodingTask。
Claude 的 macOS Keychain credential 不做隐式导出或文件复制；Linux tmpfs credential store
只能由官方 browser/code-assisted login，或经明确批准的 refresh-token secret source 与精确
scopes materialize。credential bootstrap 可以在正式 Agent phase 前由用户辅助；进入 Agent phase
后，两次 Attempts、session resume 与 refresh 验收必须完全 headless、零交互。若 bootstrap 本身也要求
零交互，就必须使用 provider 官方支持的非交互 secret source；`setup-token` 不能替代 forced-refresh 证据。

### `src/agent_memory_lab/model_gateway/`

- **上游**：Docker agent container。
- **负责**：提供两个分别声明和控制的网络出口：model reverse proxy 限制模型目标、预算和速率，
  OAuth HTTPS egress proxy 限制 authorize/token/refresh 目标；两者分别记录 429/latency、路由和
  denial metadata。
- **下游**：Anthropic/OpenAI endpoint。
- **为什么需要**：agent CLI 和它启动的 shell 共享网络；没有 gateway 就无法同时允许
  模型调用并阻止 curl、pip、npm 访问一般 Internet。

两个 gateway surface 可以由同一部署提供，但 route、lease、logs 和 denial evidence 必须分别声明；
model base URL 不能被当作 OAuth endpoint 已受控的证据。OAuth forwarding gateway 是当前待验证方案，
不视为不可逆的最终结论。

### `src/agent_memory_lab/run_records/`

- **上游**：execute_run、ExecutionEnvironment、Evaluator、WorkspaceManager、
  MemoryStateObserver 和 UsageLedger。
- **负责**：原子记录 transcripts、normalized events、workspace patches、private results、
  CodingTaskPositionJournal/PositionReached/PositionSealed、task-entry/Attempt evaluation snapshots、
  first_green_attempt/CodingTaskOutcome、
  TerminalCodingTaskFailureEvent sequence、raw BenchmarkRunOutcome/BenchmarkRunDisposition/RunAbort/
  BenchmarkRunIncident、guard divergence、
  open regression episodes、
  AppliedMemorySetupJournal/AppliedMemorySetupRecord/MemoryCleanupRecord、public feedback、memory diffs、
  usage 和 manifest。
- **下游**：filesystem；metrics 只读这些 records。
- **为什么需要**：让指标可以离线重算，不必重新花钱运行 agent。

RunRecorder 由 harness 拥有，绝不挂载到 agent container。Agent 只产生 stdout/stderr
和 candidate code；harness 捕获后写入 records。

`records.jsonl` 必须以 `O_NOFOLLOW | O_APPEND` 打开并持有该 descriptor；初始化与每次 append
前后都复核它仍是同一个 regular inode，且 mode/owner 未变化；初始 mode 不得包含 `0o077`。
预存 symlink、非 regular file、
路径替换或 seal 漂移一律 fail closed，不能通过重新按 pathname 打开而把 evidence 写入外部目标。

每个 CodingTask 记录一个稳定 `agent_session_id`，同时按 Attempt 切分 raw provider stream、
normalized events、usage 和 feedback。这样既能证明后续 Attempt 继续了同一 session，
又能分别计算每次 Attempt 的成本与结果。

每个 CodingTask 还必须先后记录 `PreSetupEvaluation` 与 post-setup `TaskEntryEvaluation`，随后按
Attempt 保存 visible/hidden partitions 的稳定 test observations。完整原始 hidden details 留在
private record；公开 report 只使用经 metrics 聚合后的 counts/rates。原始 snapshot sequence 保持
append-only；一次 regression 后续被修复时，离线重算仍会从旧 snapshots 得到原 transition，不会被
最终 PASS 抹掉。

每个 Attempt 还记录 resolved `agent_phase_timeout_seconds`、`agent_phase_close_timeout_seconds`、各自的
started/deadline/ended timestamps、实际 duration、termination reason 与 close-barrier verdict。Experiment manifest 记录 scheduling
policy、seed、block id、planned order、actual order、每个 Run 的 start/end time 和偏离计划的原因。
每次 setup、evaluation invocation/phase、finalization、memory cleanup 和 environment close 同样记录
resolved deadline、policy source、started/deadline/ended timestamps、termination reason 与 attribution。

MemoryAudit 也只读封存后的 records 和 snapshots；它不会在 Agent 执行途中改变机制行为。

`BenchmarkRunSummary` 只是由 append-only `records.jsonl` 确定性派生的 metrics cache，不是新的
事实源。summary 必须携带原始 record bytes 的 SHA-256、byte count 与 record count source seal；
RunRecorder 必须在全部事实封存后 append/fsync 恰好一个末尾
`BenchmarkRunSummaryCommitment`：它绑定 commitment 之前原始 JSONL prefix 的 SHA-256、byte count、
record count，以及排除最终 source seal 后完整、版本化 summary semantic projection 的 SHA-256；
commitment 后拒绝任何 append。`memorylab score/report` 必须单次安全读取每份对应 records，先校验
source seal、严格 payload 类型、末尾 commitment 与 exact prefix，再重算已加载 summary 的 semantic
SHA-256；全部一致后才允许计分。summary 始终只是 cache，records 是唯一事实源。

### `src/agent_memory_lab/metrics/`

- **上游**：CLI 的 score/report 命令。
- **负责**：从 run records 计算 scenario completion、ordered CodingTask progress、
  raw/effective BenchmarkRun/CodingTask outcomes、per-position pass/reach/conditional-pass rates、
  per-position first-attempt pass、typed outcome counts 与 conditional attempts-to-green、
  model turns、tool actions、total token usage、end-to-end latency、total cost 和
  setup/visible/hidden/any-source regression rates、regression-free/coverage-incomplete run rates、
  task-local transitions、continue-mode source-separated open/persistent/recovered regression episodes 和
  scored-failure/disposition counts；MemoryUsageEvidence 与
  captured/retrieved/applied 作为可选诊断结果单独输出，并按 RepositoryScenario、CodingAgent、
  code-state policy 与 BenchmarkSuite 分层聚合。
- **下游**：run_records；输出 typed metric results 给 reports。
- **为什么需要**：评分规则变化时可以重算已有 runs，不必重跑模型。

metrics 必须先读取 MemoryAudit verdict。`Scored` runs（包括 Exhausted、MechanismFailed 与
ProtocolFailed）进入 ITT 分母；`InfrastructureInvalid`、`BenchmarkInvalid` 与
`ExperimentContaminated` 只进入 disposition/invalid counts，不进入机制效果估计，并由预声明的 block
replacement policy 决定是否补足。任何实现都禁止用字符串包含 `invalid` 作为统一排除条件。

### `src/agent_memory_lab/reports/`

- **上游**：metrics results。
- **负责**：生成 Markdown、JSON 或 HTML 报告。
- **下游**：output files。
- **为什么需要**：把“数字怎么算”和“数字怎么展示”分开。

### `src/agent_memory_lab/cli/`

- **上游**：用户执行 `memorylab plan/run/validate-suite/validate-scenario/score/report`。
- **负责**：解析参数、加载 ExperimentPlan、选择具体 implementations。
- **下游**：experiment_orchestrator 和 implementations。
- **为什么需要**：它是唯一同时知道 interface 和具体 implementation 的组装位置。

`main.py` 只解析命令；`build_application.py` 在 core-v1 创建 Claude/Codex、none/seeded/AIWiki/
SelfImprovementLoop、local/docker 与 PytestEvaluator 等对象并注入 execute_experiment/execute_run；
SWEBenchEvaluator deferred，不注册到 batch-1 composition root。

`memorylab plan` 是只读操作：解析并验证 ExperimentPlan，展示 policy source、resolved
AttemptPolicy/PhaseDeadlinePolicy、canonical/non-canonical verdict、完整 BenchmarkRun 数、平衡
schedule、执行顺序、各 phase 最大时限与预计总运行时间，但不启动 Agent。`memorylab run`
才执行 schedule。测试、实施步骤或自动化通过不等于获得正式运行授权；所有 harness/benchmark
tests 通过后必须停在 plan 输出，等待用户一次新的明确批准，才可以由 Agent 代为启动任何付费或
正式 BenchmarkRuns。用户亲自执行 `memorylab run` 本身视为明确执行动作。

### `benchmarks/coding_agent_memory_continuity/`

- **上游**：benchmark_suite、repository_scenario loader 和 scenario builders。
- **负责**：保存 Coding Agent Memory Continuity Benchmark 的版本化 suites，以及每个
  suite 固定引用的 RepositoryScenarios。
- **下游**：无运行逻辑；只作为输入数据。
- **为什么需要**：把公开 benchmark 资产与 Agent Memory Lab 的通用实验代码分开，并让
  suite membership、scenario content 和 scoring protocol 可以一起 hash 与发布。

推荐结构：

```text
benchmarks/coding_agent_memory_continuity/suites/core-v1/
└── suite.yaml                       # scenarios + canonical policies + scoring protocol

benchmarks/coding_agent_memory_continuity/repository_scenarios/
└── flask-extension-sequence/
    ├── scenario.yaml               # tasks + visible/hidden authoritative guard descriptors
    ├── public/                      # 可 materialize 给 agent
    │   ├── repository/
    │   ├── coding_tasks/
    │   └── visible_guards/          # harness-owned immutable source；可只读展示给 agent
    └── private/                     # 只允许 evaluator/harness 读取
        ├── hidden_tests/
        ├── reference_solutions/
        └── facts/
```

`scenario.yaml` 是 visible/hidden 两个 partition 的 authoritative guard descriptors 的唯一 canonical
source；每条 descriptor 声明 visibility、target/guard role、authoritative source content hash、
evaluator mount path、selector、预期执行阶段和 flaky exclusions。descriptor 的 `source_path` 仍分别
指向 `public/visible_guards/` 或 `private/hidden_tests/`，保持 visibility 隔离。原始 repo 可以自带
开发者测试，但位于可写
`public/repository/` 的文件不能直接作为 authoritative guard source；若要用于评分，scenario builder
必须把固定版本放进 `public/visible_guards/`，Evaluator 再从该 bundle overlay 到私有 evaluation
copy。Agent 可以读取一份 read-only visible guard view，hidden bundle 永不 materialize 给 Agent。
Scenario validator 必须证明 task-entry baseline 可执行、guard id 在同一 scenario 内唯一、所有 hashes
匹配、Agent-visible copy 受保护，并且 private bundle/path 从未 materialize 给 Agent。

### `experiment_plans/`

- **上游**：用户编辑，cli 读取。
- **负责**：pin 一个 BenchmarkSuite，可选该 suite 内的 scenario subset，并声明 Variants、
  每个运行多少次、scheduling policy 与 randomization seed；默认 resolve suite-owned canonical
  policies。显式 policy override 只允许 smoke/diagnostic，并强制 non-canonical/non-comparative。
- **下游**：execute_experiment。
- **为什么需要**：让“实验计划”可版本控制并与运行代码分离。

### `tools/scenario_builders/`

- **上游**：RepositoryScenario 作者手动运行。
- **负责**：导入 repo/dataset、生成 CodingTasks、private evaluators、facts 和 reference solutions。
- **下游**：写入 benchmark-level `repository_scenarios/`；suite manifest 只按 id/hash 引用，
  仍需独立 authoring 与验证。
- **为什么需要**：制作考场是离线 authoring workflow，不应混入正式 benchmark run。

### `tools/feasibility_checks/`

- **上游**：架构冻结前由开发者手动运行。
- **负责**：单独验证 OAuth-in-container、gateway enforcement、Stop hook 等未知问题。
- **下游**：只输出结论文档；正式代码不能依赖这些 scripts。
- **为什么需要**：先用可丢弃小实验回答高风险问题，避免凭猜测冻结 interface。

### `tests/`

- **上游**：开发者和 CI。
- **负责**：验证 harness 自身，不是保存 RepositoryScenario 的 hidden tests。
- **下游**：所有 source modules 和 test doubles。
- **为什么需要**：确保重构 harness 时不改变 benchmark protocol。

建议分为：

- `unit/`：纯 models、projection、metrics。
- `interface_contract/`：所有 CodingAgent/CodingTaskSession、MemoryMechanism、
  MemoryContributionApplier、ExecutionEnvironment、Evaluator implementations 必须遵守的共同契约。
- `integration/`：Docker、git、filesystem、gateway。
- `smoke/`：mini RepositoryScenario 的端到端运行。

## ReferenceSolutionAgent

ReferenceSolutionAgent 是 diagnostic implementation，不是正式被测 agent，也不进入
Claude vs Codex 的实验结论。它读取 RepositoryScenario 的 private reference solution，
应用到独立诊断 run，然后走完整 evaluator/feedback/recording 流程。

它仍实现同一个 CodingTaskSession contract；正常情况下第一 Attempt 应直接通过，因此不会
进入 continuation，但 harness 不为它建立第二套特殊生命周期。

它回答：

> 已知正确答案通过同一套 pipeline 时，RepositoryScenario 和 harness 能否正确判定为通过？

- ReferenceSolutionAgent 失败：优先怀疑 scenario、reference solution、依赖或 evaluator。
- ReferenceSolutionAgent 通过但真实 agent 失败：harness 基本正常，失败才可能归因于 agent。

它不能验证 memory 效果；ReferenceSolutionAgent 运行不进入正式 mechanism metrics。

## MemoryMechanism setup interface

当前正式机制都是 setup-only：在 Agent 开始做题前把所需的文件、instructions、skills、
tools、hooks 和 state mounts 准备好；Agent 开始运行后，harness 不再询问机制“现在要
setup 什么”。因此 interface 不提供通用 `handle(event)` 或 `after_attempt()` callback。

```python
class MemoryMechanism(ABC):
    def build_coding_task_setup(
        self,
        context: MemorySetupContext,
    ) -> MemorySetupPlan: ...
```

`MemorySetupContext` 是给 mechanism 的不可变、只读输入，只暴露 run/scenario/CodingTask
identity、公开的 CodingTask specification、selected-agent capabilities 和属于当前 run 的
MemoryState view。它不提供 workspace mutation、provider-specific path、credential 或
Docker capability；mechanism 只能返回声明，不能自行安装。

每个 BenchmarkRun 从 registry factory 获得一个独立的 MemoryMechanism 实例。这个实例
不与其他 runs 共享；它可以读取属于当前 run 的 `MemoryState`，但只允许在 CodingTask 开始时
构建 setup。`MemorySetupPlan` 是当前 CodingTask 内不可变的声明：

```python
@dataclass(frozen=True)
class MemorySetupPlan:
    mechanism_id: MechanismId
    coding_task_id: CodingTaskId
    contributions: tuple[MemoryContribution, ...]
    state_scopes: tuple[MemoryStateScope, ...]
    required_agent_capabilities: frozenset[AgentCapability]
    audit_policy: MemoryAuditPolicy
```

每个 CodingTask 开始、WorkspaceManager 已按 RepositoryScenario policy reset/continue 之后，
`MemorySetupManager` 调用一次 `build_coding_task_setup()` 并立即 materialize。该 CodingTask 后续所有
Attempts 重用 frozen setup output。开始下一 CodingTask 时可以生成不同的 plan，但不会清空
该 BenchmarkRun 已积累的 durable memory state。

Materialize 不能等“全部成功”后才记录结果。`MemorySetupManager` 在第一个 side effect 前创建
append-only `AppliedMemorySetupJournal`；`ContributionApplyContext` 只暴露 journal-aware transactional
operations，每个 managed path/block/mount/process 的 prior state、owner、content hash 与 typed cleanup
descriptor 必须在对应 externally visible mutation 之前持久化并 fsync，成功后再追加 applied status，
随后才允许处理下一个 contribution。v1 不提供“side effect 与 journal 大概同时发生”的例外；只有未来
某个 same-store ACID primitive 能提供并通过 crash test 证明真正原子提交时，才可作为单独 capability
加入。Applier 不能绕过 journal-aware operations 直接改 host/workspace。

Workspace-visible contribution 的 target 也必须由 WorkspaceManager 在 `prepare()` 时先做逻辑预留，
并把每个 target 的 prior state 及将由 harness 创建的 parent paths 写进上述 cleanup descriptor。
prior state 只有两种合法形式：明确 absent，或已由 `lstat` 证明为 regular file 且 type、mode、
content hash 全部精确匹配。absent target 在 `apply()` 时由 WorkspaceManager 创建并拥有只读
placeholder；已有 target 永远不转移 owner。Docker open 前还必须用 `lstat` + `O_NOFOLLOW` 打开
staged source，重验 inode、mode 与 content hash，再把该 exact source seal 交给 execution adapter。
cleanup 只能移除 record 证明由 harness 创建且 identity 未变化的 placeholder/parents；重启恢复必须
仅从 sealed journal hydration 同一 reservation，不得依赖原进程内状态。

Setup 完成、失败或 timeout 后，journal 封存为 immutable `AppliedMemorySetupRecord`，包含 complete/
partial entries 与 setup status。若 apply 到一半失败，立即进入 bounded memory-cleanup phase，按该
record 逆序 rollback prepared/applied entries，并另行封存 immutable `MemoryCleanupRecord`，结果明确为
`cleaned | rolled_back | cleanup_failed`。rollback 成功时当前题仍是 Scored
`MechanismFailed(setup)`；mechanism-owned cleanup 拒绝/timeout 是 Scored
`MechanismFailed(cleanup)`；harness transaction/control-plane 无法恢复则记录 infrastructure incident
并使用统一 helper。任何 setup failure 都 fail-fast，不启动 Agent 或下一 CodingTask。

正常 CodingTask finalization 及最终 memory evidence 捕获完成后，`MemorySetupManager` 使用完整 record
做一次 idempotent desired-state reconciliation：task-scoped `WorkspaceOverlay`、
`AgentInstructions`、`SkillBundle`、`ToolBundle`、`AgentHookBundle`、`SidecarRequirement` 和 mount
binding 都恢复到“未安装”状态；`MemoryStateMount` 对应的 durable state contents 仍保存在本
BenchmarkRun 的 state store，只解除本题 view/mount。下一 CodingTask 因而从干净 integration
surfaces 开始，再只安装新 plan 声明的内容；reconciliation 结果另行封存为
`MemoryCleanupRecord`，不修改 AppliedMemorySetupRecord。

Cleanup/reconciliation 是 harness 根据 AppliedMemorySetupRecord 执行的生命周期操作，不会再次调用
MemoryMechanism，也不是 Attempt runtime callback。managed block 只能按稳定 owner/id/hash 精确移除，
不能覆盖 Agent 或 repository 原有内容。若 cleanup 时 current hash 与 record 不同，applier 必须拒绝
覆盖，封存 `MemoryCleanupRecord(cleanup_failed, attribution=protocol_divergence)`，并根据 observer
evidence 产生 Scored `ProtocolFailed(actor=candidate|mechanism|unknown)`；随后只允许 bounded
environment/workspace destruction，不得
进入下一 CodingTask。Run 异常恢复时也必须先根据 sealed record 完成或验证 cleanup；
无法证明旧 task-scoped surface 已移除时，不得开始下一 CodingTask。

```text
create one isolated MemoryMechanism instance + durable MemoryState per BenchmarkRun
→ for each CodingTask:
   prepare/reset candidate workspace
   build one per-CodingTask MemorySetupPlan
   materialize it once
   render AgentInstructions / skills / hooks for the selected CodingAgent
   start one CodingTaskSession
   run all Attempts in that session without copying setup or calling MemoryMechanism again
   finalize session and capture final memory evidence
   reconcile AppliedMemorySetupRecord to empty task-scoped surfaces
```

CodingTaskEnvironment 在 CodingTask 开始时 bind/mount 已准备好的 frozen memory bundle，并在
该 CodingTask 的所有 Attempts 中保持不变；不会为每个 Attempt 复制 setup。`materialize(plan)`
专指 CodingTask setup，后续 Attempts 只继续使用同一个 CodingTaskSession 与 environment。

### Memory integration points

`touchpoint` 在这里表示“setup 可以嵌入到哪里”，不是运行时 event callback，也不要叫
`checkpoint`（checkpoint 已表示 Workspace 的代码快照）。第一版提供这些
provider-neutral integration points：

| MemoryIntegrationPoint | Contribution | 用途 |
|---|---|---|
| workspace assets | `WorkspaceOverlay` | 创建不属于 durable MemoryState 的只读索引、配置或其他 repo-visible assets |
| agent instructions | `AgentInstructions` | standing instructions；由 Agent renderer 决定具体文件 |
| agent skills | `SkillBundle` | 安装 Agent 可发现的 skills |
| agent tools | `ToolBundle` | 声明 CLI/MCP 等可用 memory tools |
| agent-native hooks | `AgentHookBundle` | 在 Agent 启动前安装 Session/Prompt/Tool/Stop hooks |
| external runtime | `SidecarRequirement` | 声明机制需要的独立进程、服务或受控网络能力 |
| durable state | `MemoryStateMount` | 声明跨 CodingTask、但不跨 BenchmarkRun 的 state root；可带只在空 state 上应用一次的 deterministic initializer |

`MemoryStateMount` initializer 只在该 BenchmarkRun 的 state root 首次创建且为空时应用；后续
CodingTasks 只能复用现有内容，绝不能用模板覆盖已经捕获的 memory。它仍属于同一种 durable-state
contribution，不为每个文件格式增加新的 touchpoint。

`AgentInstructions` 是 `AGENTS.md` / `CLAUDE.md` 的 generic 名称。AI Wiki 返回带稳定
managed-block ID 的 instruction contribution；Claude renderer 把它写入 `CLAUDE.md`，
Codex renderer 把它写入 `AGENTS.md`。机制不能覆盖整个 instruction file。

v1 为避免同一 provider config 的合并顺序产生歧义，对每个 `MemorySetupPlan` fail-fast 限制为：
最多一个 `AgentInstructions` contribution，且最多一个 `AgentHookBundle` contribution。

Agent-native hooks 是 `AgentHookBundle` 内部的配置。它们在 CodingTask setup 时安装，之后由
Claude/Codex runtime 自己在该 provider 支持的 `SessionStart`、`UserPromptSubmit`、
`PreToolUse`、`PostToolUse`、`Stop` 等时刻触发；Claude 另有 `SessionEnd`，不能假定 Codex
提供同名事件。它们不是 execute_run 的额外 callback。

Hook matcher 在 provider-neutral contribution 中使用 `ToolCategory`，例如
`ToolCategory.SHELL_COMMAND`，不能写 Claude 专用的 `Bash`。Claude/Codex renderer 根据 pin 住的
CLI contract 解析成 native matcher，并把 resolved event/matcher 写入 AppliedMemorySetupRecord；
无法无损解析就 preflight fail，不能静默扩大或缩小覆盖面。

v1 正式 `AgentHookBundle` handler 必须 local-only：可以读写已声明的 MemoryState，也可以向
正常 Agent turn 注入 context，但不能自行发起额外模型或网络请求。需要独立模型调用的未来机制
必须先增加单独限额、单独 usage ledger 的 `MechanismModelGrant`，不得借用 AttemptGrant。

Agent Memory Lab 的逻辑 CodingTaskSession 只 start/finalize 一次，但 provider-native
hook cadence 不得
假定完全相同：如果 implementation 每个 Attempt 都启动 CLI 并 `resume` provider session，
原生 `SessionStart`/`SessionEnd` 可能重复触发。hook handler 必须按 CodingTask/session/event id
幂等；每次向同一 session 发送 initial CodingTask 或 PublicFeedback 会形成新 turn，因此
`UserPromptSubmit` 和 `Stop` 可以在每个 Attempt 触发。container execution feasibility
checks 必须把 pin 版本的实际 cadence 固化成 contract evidence。

### Generic extension model

`MemorySetupManager` 不使用按 mechanism 名称展开的 `if/elif`。每种 contribution 由一个
`MemoryContributionApplier` 处理：

```python
class MemoryContributionApplier(ABC):
    contribution_type: type[MemoryContribution]

    def prepare(
        self,
        contribution: MemoryContribution,
        context: ContributionApplyContext,
    ) -> PreparedContributionRecordEntry: ...  # frozen + serializable + side-effect free

    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: ContributionApplyContext,
    ) -> AppliedContributionRecordEntry: ...

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: ContributionRemovalContext,
    ) -> RemovedContribution: ...
```

`ContributionApplyContext` 则由 harness 拥有，只提供安装一种已验证 contribution 所需的
窄能力，例如 WorkspaceManager mutation、agent renderer、state-mount allocator 和
RunRecorder sink。它不向 applier 暴露完整 MemoryMechanism。MemorySetupContext 与
ContributionApplyContext 故意不是同一类型：
前者负责“安全地生成 plan”，后者负责“安全地执行 plan”。

`ContributionRemovalContext` 比 apply context 更窄，只提供从 sealed
AppliedMemorySetupRecord 恢复/撤销所需的 typed operations。manager 对 record 中逆序的
`ContributionSetupRecordEntry` 派生 frozen `ContributionRemovalRequest(cleanup_descriptor,
was_applied)`；`was_applied` 只能由 sealed `applied_sequence_number` 得出，没有默认值，也不能藏在
context 内。`remove()` 不能依赖原进程内的 Prepared/Applied object、closure、container object 或
未记录 host state。只有 `was_applied=False` 时，fully-absent cleanup 才可幂等成功；同一 sealed plan
路径下由 prepare/apply 中断留下的 readonly provisional regular file 可以不校验最终 content hash 而安全
移除，但 symbolic link、特殊文件、可写 mode 或未声明 sibling 仍必须拒绝。`was_applied=True` 时任一
expected staging file 或 workspace placeholder 缺失（包括 multi-file contribution 只缺一个）都必须在
任何删除前 fail closed 为 protocol divergence。进程重启和 partial setup crash 后仍须得到相同结果。

增加一种新的嵌入方式时，新增一个 frozen typed contribution 和能够 prepare/apply/remove 的对应 applier，并在
composition root 注册；不修改已有 mechanisms 或 execute_run。禁止使用裸 `dict`、
任意 callable、任意 shell string 或 host path 作为“通用扩展”。

所有 setup contributions 只在 CodingTask setup 阶段应用，因此不再存在
“FeedbackPublished 时返回 Stop hook”这种运行时组合。当前协议也不会在 AgentFinished、
FeedbackPublished 或 AttemptFinished 时重新调用 MemoryMechanism。未来若真实机制确实
需要新的 runtime integration point，先用可执行 spike 证明需求，再增加新的 typed
contribution + applier；不预先建立一个任意事件总线。

### AIWikiNoRouterMemory

batch-1 不使用含糊的 `ai_wiki` alias，而是固定当前 toolkit 的默认 no-router production profile：

`AIWikiNoRouterMemory` 是 Python adapter class / profile 名；record、Variant 与 schedule 中的
canonical `mechanism_id` 必须精确为 `ai_wiki_no_router@b6607b0-default-v1`。两种记法不是可互换的
runtime aliases。

```text
AIWikiNoRouterMemory
  = BochengYin/ai-wiki-toolkit 0.1.40
  @ b6607b01140b095481a0aeaf733ae8553fea94e9
  profile: default no-router / main-thread read+writeback
```

对应 setup plan 至少包含：

```text
MemoryStateMount   -> repo ai-wiki/**；initializer 只在空 state 时 materialize starter tree
MemoryStateMount   -> isolated per-Run home ai-wiki/system/**；绝不读取宿主真实 home memory
WorkspaceOverlay   -> 只读 `.env.aiwiki`，固定 benchmark actor identity
AgentInstructions  -> managed no-router read/writeback workflow
SkillBundle        -> package-owned ai-wiki skills，只读安装
ToolBundle         -> pinned aiwiki-toolkit CLI 与允许的 local commands
```

两个 state roots 均跨 CodingTask 保留、跨 BenchmarkRun 隔离，且各自只有一个
`MemoryStateMount` owner；root 内部的 writable/package-managed paths 由 state schema 声明，不再叠加
同路径 WorkspaceOverlay。正式 image vendor 上述 commit；run container 不联网安装。adapter 使用 pin
住的 toolkit materialization logic 生成 typed contributions，不能在 `MemoryMechanism` 内直接改 workspace。

这个 profile 不安装 AgentHookBundle：当前 default path 由 managed instructions、repo-local skills 和
同一 task thread 完成 bounded read、reuse evidence 与小规模 writeback。任何 hook-enabled AI Wiki
必须另用 mechanism id，属于后续 ablation，不能在 batch-1 中和 no-router profile 混名。

### SelfImprovementLoopMemory

用户指定的 upstream `self-improvement` skill 本身主要是 capture/promotion 层：Agent 按
SKILL.md 把 corrections、errors、best practices 和 feature requests 写入 `.learnings/*.md`；
`UserPromptSubmit` activator 与 `PostToolUse(Bash)` error detector 只注入提醒，不会自动替 Agent
写 memory。upstream 同一仓库把 `pre-flight-check` 定义为下一 session 的 surface/retrieval activation
层，并明确说明缺少它时新的 session 看不到累积 learnings。当前 `pre-flight.sh` 只注入 counts/
signals 与“去检查 learnings”的提醒，不自动注入 memory 正文；是否继续读取仍是 mechanism
discoverability 的一部分。因此第一批 production adapter 使用一个
明确命名的完整配方，而不把 capture-only skill 冒充完整 loop：

```text
SelfImprovementLoopMemory
  = pinned upstream self-improvement
  + pinned upstream pre-flight-check

SkillBundle            -> 两个 upstream skill trees，只读安装
MemoryStateMount       -> .learnings/**；initializer 含 upstream templates 与 PROMOTED.md；
                          跨 CodingTask 保留、跨 BenchmarkRun 隔离
AgentInstructions      -> 先回看 learnings；把 promotion 写到 durable guidance
AgentHookBundle        -> SessionStart: pre-flight.sh
AgentHookBundle        -> UserPromptSubmit: activator.sh
AgentHookBundle        -> PostToolUse(ToolCategory.SHELL_COMMAND): error-detector.sh
```

第一批 pin `pskoett/pskoett-ai-skills` commit
`20e64cec1529d9c371fdcc20c751b7ef10b68af7`，并在 manifest 记录两个 subpaths/tree hashes、
启用的 hooks 与 adapter profile。正式 image 构建时 vendor 固定内容；run container 不执行
`gh skill install`、`npx skills add` 或任何联网安装。

第一批 `SkillBundle` 不是口头声称“禁用”后仍原封不动复制 upstream。它由 pinned upstream trees
加一份 deterministic adapter transform 生成：把所有 promotion targets 改成
`.learnings/PROMOTED.md`，从 bundle 删除 `extract-skill.sh` 及 automatic-extraction 指令，并加入
同义的 provider-neutral policy。manifest 必须同时保存 upstream tree hashes、transform id/hash 与
final bundle hash；contract test 对最终 bundle 做 golden/hash 验证。这样 `skill_extraction_enabled=false`
是实际安装事实，不是一个没有执行力的 flag。

Upstream 允许把成熟规则直接写入 `CLAUDE.md` / `AGENTS.md`，但这些文件同时含 harness-managed
instructions，且 reset policy 会丢掉普通 candidate-code 修改。provider-neutral adapter 因而把该
语义映射到 mechanism-owned `.learnings/PROMOTED.md`：Agent 在 Attempt 中写 durable state，下一
CodingTask 的 `build_coding_task_setup()` 再通过 frozen `AgentInstructions` 注入稳定的读取指令；
durable 正文仍由 Agent 在正常 turn 从已挂载的 `.learnings/PROMOTED.md` 主动读取，不复制进
`MemoryStateView` 或 setup plan。未读取仍是该机制 discoverability 的可测结果。skill extraction
同理只能写到声明过的 durable state，并在下一 CodingTask 由 `SkillBundle` 重建；第一批 profile
实际移除 extraction helper 并声明 `skill_extraction_enabled=false`。这是记录在 manifest 的 adapter semantics，不是
harness 在 Attempt 后替 mechanism 总结，也不需要新的 runtime callback/touchpoint。

三个 hooks 都是 local-only shell scripts，不独立调用模型、网络或 sidecar；Agent 对内容的判断与
写入发生在正常 model turns 中，所有提醒注入造成的 tokens、latency、tool activity 和成本都属于
mechanism overhead。未观察到 read/write 仍是有效结果。Codex renderer 必须遵循 pin 住的官方
hooks contract（当前 canonical feature key 是 `features.hooks`，旧 `codex_hooks` 只是 deprecated
alias），并在 headless container 中预先解决 project trust/hook-hash trust；未通过 feasibility
check 时该 Agent stratum 不得静默降级成 instructions-only profile。

若以后要严格测试只安装用户链接中的单个目录，单独命名为
`SelfImprovementStandaloneMemory` 并标为 capture-only diagnostic。它不能与上述 production
profile 共用 mechanism id。

详细源码审计见 `docs/self-improvement-skill-integration.zh.md`。

### SessionExtraction / Chat2Skill

v1 只有一个 “chat2skill-shaped” 的 post-attempt extractor，不是经过验证的真实
Chat2Skill adapter。setup-only interface 不为这个假设提前保留 `after_attempt()`。

真正接入前必须先确认 Chat2Skill 的 storage、skill discovery、native hook、extractor
和 maintenance loop：

- 如果它通过 Agent-native `SessionEnd` hook 工作，使用 `AgentHookBundle` +
  `SkillBundle` + `MemoryStateMount`。
- 如果它需要独立 sidecar，使用 `SidecarRequirement`。
- 如果它确实要求 harness 在 agent exit 后调用 processor，再新增明确命名的 typed
  contribution 和 applier，而不是恢复通用 `handle(event)`。

在此之前，概念验证实现只称 `SessionExtractionMemory`，不能声称等同 Chat2Skill。
prototype 只放在 `tools/feasibility_checks/session_extraction/`，不进入
`implementations/memory_mechanisms/` 或正式 registry；它必须等自己的真实 execution
requirement 被建模后才可成为正式 mechanism。

### Preflight 与执行后审计

每个 CodingTask setup 后、第一次模型调用前只做一次结构性 preflight：plan schema、
sandbox-relative paths、path collisions、Agent capabilities、hook renderer 支持和
state isolation；同时验证 applied contributions 与 plan 一致、expected surfaces 已安装且每个
surface 的 observer coverage 已记录，并证明除声明的 overlay/state/instruction surfaces 外，
candidate-code paths 与 setup 前 hash 相同。它不是每个 Attempt 的动态 contribution-phase 检查。

Agent 执行期间不做 contribution phase validation，也不改变 mechanism behavior。
RunRecorder 只记录实际发生的文件、hook、tool、network 和 usage evidence。一个
ExperimentPlan 的所有 BenchmarkRuns 封存后，离线 `MemoryAudit` 检查：

- memory 或 transcript 是否包含 hidden-test/private path/credential material；
- 是否写出声明的 state scopes；
- managed instruction/hook files 是否被篡改；
- 是否出现跨 BenchmarkRun/Variant 的可变状态污染；
- 同一 CodingTask 的 Attempts 是否保持同一 agent session，下一 CodingTask 是否确实更换 session；
- setup plan、实际安装内容和记录到的 mechanism identity 是否一致。

MemoryAudit 必须返回 typed attribution/disposition，不能返回一个含糊的 `invalid` boolean：可归因于
candidate/mechanism 的越界、泄漏、managed-file tampering 或 identity mismatch 形成 Scored
`ProtocolFailed`，并携带可从 timestamped evidence 定位的 earliest affected CodingTask；仍留在 ITT
分母但绝不能贡献受影响位置及之后的 qualified completion；无法定位的 run-wide violation 从 position
1 保守计算。harness/record corruption 使用
`InfrastructureInvalid` 或 `BenchmarkInvalid`；真实跨 Run/Variant 污染把受影响 comparison block 标为
`ExperimentContaminated`，并按正式 runs 前预声明的 replacement policy 处理。事后审计不能代替
运行时安全隔离：hidden tests 不进入 agent phase；宿主原始 credential 不进入 candidate
workspace 或 agent-controlled tools，agent CLI 只获得 per-CodingTask 最小材料；gateway
仍按 Attempt 记录预算与 usage；网络只走受控 gateway。这些约束仍必须由
ExecutionEnvironment 强制。

第一批用于 contract 验证的 mechanisms 是 none + seeded-readonly。contract tests 使用确定性的
SyntheticSetupMechanism 覆盖 workspace overlay、generic instructions、hook rendering、
跨 CodingTask state persistence、Attempt 内不重复 setup 和离线 MemoryAudit。这里的
seeded-readonly 是 diagnostic reference，不因此进入生产机制的正式排行榜；只有 seed protocol
明确声明 oracle 信息来源和隔离例外时才能称为 upper bound。正式 head-to-head 至少需要两个使用
相同公开信息起点的生产 MemoryMechanisms。

Contract conditions 与第一批真实机制比较不是同一份 Variant 列表。计划中的 batch-1 为：

```text
none                                                     # calibration only
ai_wiki_no_router@b6607b0-default-v1                    # production mechanism 1
pskoett_self_improvement_loop@20e64cec-full-hooks-v1    # production mechanism 2
```

seeded-readonly、placebo、Chat2Skill、codebase-memory-mcp 不进入 batch-1；ReferenceSolutionAgent
只验证 scenario/harness。两种 production mechanisms 已足以形成 head-to-head，不为凑数量增加第
三个生产机制。batch-1 先在通过 hook/session contract 的 CodingAgent stratum 内运行；Claude 与
Codex 仍分层报告，任何一方未通过 pinned feasibility checks 都不会用 silent fallback 混入同一结果。
AI Wiki 的纯 no-router 与 hook-enabled profile 如果以后都要测，必须使用不同 mechanism ids 并属于
后续 ablation，不能随机落到同一个 alias。SelfImprovementLoop 同样固定上述 full-hooks-v1 profile，
不能在某些 runs 静默少装 pre-flight 或 hooks。

## ExecutionEnvironment interface

ExecutionEnvironment 对 execute_run 暴露高层操作，不暴露 Docker container ID、mount
或 docker exec 细节。目标形状：

```python
open_coding_task_environment(request) -> CodingTaskEnvironment
run_evaluation_phase(request) -> EvaluationExecutionResult

class AgentProcessTransport(ABC):
    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult: ...

class CodingTaskEnvironment(ABC):
    def agent_phase(
        self,
        request: OpenAgentPhaseRequest,
    ) -> ContextManager[AgentProcessTransport]: ...

    def finalization_phase(
        self,
        request: OpenFinalizationPhaseRequest,
    ) -> ContextManager[AgentProcessTransport]: ...

    def close(self) -> None: ...
```

`CodingTaskEnvironment` 在一个 CodingTask 内持续存在，承载同一个 CodingTaskSession 的 HOME、
provider session metadata 的 filesystem representation、process/cache state 和 prepared
memory setup。Evaluator 每个 Attempt 仍使用独立、无网络、无模型凭证的临时环境。

`run_evaluation_phase()` request 必须携带 verified authoritative guard descriptors 与 resolved
PhaseDeadlinePolicy；implementation 负责对每个 candidate-executing invocation 和 whole phase
执行 deadline，返回 typed observation/attribution。它不能接收 candidate-controlled test source，
也不能用 adapter default 覆盖 suite policy。

两者的所有权边界必须明确：`CodingTaskSession` 拥有逻辑 session id、provider session
reference、turn 顺序和 transcript/parser state；`CodingTaskEnvironment` 拥有 container、
process、filesystem、HOME 和实际执行命令的 `AgentProcessTransport`。Agent implementation
只在 phase context 内获得 transport，不能直接学习 Docker container id 或 mount 细节。

`agent_phase()` 是 Attempt 的原子 execution lease，而不是三个可被 orchestrator 分开调用的
`resume / revoke / quiesce` helpers：

`OpenAgentPhaseRequest` 携带 ExperimentPlan 已解析的 7200 秒 Agent-phase deadline 与
`agent_phase_close_timeout_seconds`；两个 timeout 都由 ExecutionEnvironment 统一强制，不允许
Claude/Codex adapters 各自 hardcode 不同默认值。

Agent process 的 stdout/stderr 必须在宿主侧流式读取，并受一个严格的 aggregate byte quota；禁止
`capture_output=True` 后再截断。每条 stream evidence 至少保存 retained bytes、observed byte count、
observed SHA-256 与 truncation verdict。quota 越界时立即终止并回收宿主 process group；若该终止证据
与下述 close barrier 都可信，它是 typed Agent `resource_limit` failure（不是 deadline，也不是
infrastructure failure），仍冻结 candidate snapshot、运行 Evaluator 并进入 Scored 路径。只有
kill/reap、stream drain 或 close barrier 无法证明时，才按 infrastructure incident 处理。

```text
enter:
  open attempt transcript + usage segment
  → activate this AttemptGrant
  → resume agent processes and expose transport

exit（无论正常返回、timeout、parser error 或 transport exception，都在 finally 执行）:
  atomically mark lease closing
  → AttemptGrant ACTIVE -> REVOKING（立即拒绝新请求）
  → freeze/stop every agent-owned process + cancel/close in-flight streams
  → verify gateway/process active_request_count == 0
  → seal transcript + usage segment
  → AttemptGrant REVOKING -> REVOKED
  → return environment to quiescent state
```

关闭 barrier 必须 fail closed。只有 context exit 完整成功后，WorkspaceManager 才能冻结
submission，Evaluator 才能读取该私有快照；若在独立 close deadline 内无法完成上述任一步，environment
必须在 environment-close deadline 下被强制终止、Attempt 标记为 infrastructure failure，并跳过
evaluator。下一 Attempt
只通过新的 `agent_phase()` lease 恢复，因此恢复后的全部活动都属于新 Attempt 并被记录。

CodingTask 正常通过、达到 AttemptPolicy 上限或发生仍可安全收尾的 Agent failure 时，不从 quiescent state 直接
销毁 container。
orchestrator 打开一次 `finalization_phase()`：candidate-code paths 只读、model gateway 与外部
网络不可用，只有已声明的 MemoryStateMount/hook state 可写；随后在该 context 内对逻辑
`CodingTaskSession` 调用一次且仅一次 `finalize()`，捕获最终 transcript、memory evidence 和
session summary，最后关闭 environment。逻辑 finalize 必须幂等；provider-native
`SessionEnd` 的实际次数仍取决于长驻进程或 CLI resume 实现，不能把它误写成“一定只触发一次”。
若 agent-phase close barrier 本身失败并已强制终止 environment，则 finalization 不可伪造：
跳过 `finalization_phase()`，封存 partial evidence，并使用下述 infrastructure-incident rule。
finalization environment/context 自身故障也使用该 rule；如果 context 健康而
mechanism-owned finalize/hook 超过 canonical deadline，则保持 `Scored`，terminal
CodingTaskOutcome 设为 `MechanismFailed(finalization)`，不能排除为 infrastructure failure。

所有 lifecycle branches 共用一个 `record_infrastructure_incident()` 规则：先 append-only 封存
BenchmarkRunIncident；若尚无可信 Scored failure，或 incident 明确令已有 failure evidence
`evidence_integrity=false`，才设置 `InfrastructureInvalid` 并产生 RunAbort。若可信 Scored failure 已经
sealed，则 disposition 保持 Scored，infra incident 只作为 secondary evidence；任何 isolation uncertainty
仍须停止 scheduler，并把可能受影响的后续 blocks 标为 ExperimentContaminated。下文写“处理
infrastructure incident”都指这一个规则，不允许 adapter 自行覆盖 disposition。

所有 lifecycle code 只能 append TerminalCodingTaskFailureEvent 后调用统一
`reduce_terminal_coding_task_outcome(events)`；禁止直接覆盖已有 terminal outcome。Reducer 使用前述
class precedence 与同类 earliest-sequence tie-break。

每个 candidate/mechanism-attributable Scored failure 必须在进入任何后续 finalization、rollback、cleanup
或 close 操作前先 append/fsync 对应 TerminalCodingTaskFailureEvent/BenchmarkRunIncident；只有已经这样 sealed
且 evidence integrity 可验证的 failure 才触发“后续 infra incident 不移出分母”的规则。

Docker implementation 内部可以让 CLI process 长驻，也可以在同一 CodingTask container 内用
session id 恢复多个非交互 CLI 进程；它还可以使用 exec、tar import/export、tmpfs 和
snapshot。这些都是内部 seam，不是 experiment_orchestrator 必须学习的 interface。

## 一次 BenchmarkRun 的生命周期

```text
加载并验证 RepositoryScenario
→ 为 BenchmarkRun 创建独立 MemoryMechanism 实例和 workspace/memory/credential state
→ 任一 InfrastructureInvalid/BenchmarkInvalid branch 若尚无可信 Scored terminal outcome，必须封存
  RunAbort(phase, target_task_position, reached_task_position, partial_state, evidence_integrity)；已到达的
  当前题不得标 NotReached；任一已 reached branch 都必须在 bounded cleanup/close 后封存 position journal
→ 对每个 CodingTask：
   1. 在 position 尚未 reached 时，验证上一 CodingTask 的 task-scoped contributions 已撤销，再按
      scenario policy reset 或继续 candidate code
      - 发现上一题遗留 contribution：不得重开上一题 raw journal；记录 origin_position=k-1 的 Scored
        BenchmarkRunIncident/ProtocolFailed evidence，封存
        `BenchmarkRunOutcome.FailedBetweenPositions(k-1, k, incident_id)`；当前 k 及以后保持 NotReached，
        终止 Run
      - WorkspaceManager/reset/control-plane failure：使用 infrastructure-incident rule，封存
        RunAbort(phase=workspace_prepare, target_task_position=k, reached_task_position=None, ...)，当前 k
        及以后为 NotReached
      - scenario reset/schema 本身错误：设 BenchmarkInvalid，并使用同样 target/reached position fields
   2. 原子 append/fsync `PositionReached(k)` 并打开 CodingTaskPositionJournal；随后冻结 pre-setup code
      snapshot，harness 依次运行 visible/hidden regression guards，保存
      PreSetupEvaluation
      - candidate-attributable test TIMEOUT 是普通 observation；继续 protocol
      - candidate-visible guard/surface divergence：使用 evidence-based actor attribution；pristine source
        mismatch = BenchmarkInvalid，否则 Scored ProtocolFailed，终止 Run
      - evaluator/harness failure：封存 partial snapshot；asset/schema 问题设 BenchmarkInvalid，其他使用
        infrastructure-incident rule，
        不调用 mechanism、不启动 Agent，bounded close 后终止 Run
   3. 调用一次 build_coding_task_setup()；保留已有 durable memory state
   4. materialize 并冻结本 CodingTask 的 AgentInstructions/skills/tools/hooks 配置，完成结构性
      preflight，并证明声明外 candidate-code paths 未被 setup 修改
      - setup/initializer timeout 或 mechanism-owned failure：append/fsync 唯一一条
        MechanismFailed(setup) terminal event 并调用 reducer；随后封存 partial setup journal 并逆序
        rollback；disposition 保持 Scored，后续 tasks = NotReached，终止 Run
      - rollback/cleanup 的 mechanism failure：append MechanismFailed(cleanup) event 并调用 reducer，保持 Scored；
        harness transaction/control-plane failure：使用 infrastructure-incident rule
   5. 在第一次 Agent model call 前冻结 post-setup task-entry code snapshot；harness 依次运行 visible/hidden
      regression guards，保存 TaskEntryEvaluation（不向 Agent 暴露 private partition）
      - evaluator infrastructure failure：封存 partial snapshot 并使用 infrastructure-incident rule，
        不发布 feedback、不启动 Agent；bounded
        cleanup 后终止 Run
      - GuardAssetDivergence：使用 evidence-based actor attribution，append ProtocolFailed event 并调用
        reducer，保持 Scored，cleanup 后终止 Run
   6. 创建一个 per-CodingTask Agent container/environment，再创建新的逻辑 CodingTaskSession
   7. 对每个 Attempt：
      a. 选择 initial CodingTask 或上一轮 PublicFeedback，并分配本轮 Attempt id
      b. 打开原子 agent_phase lease；它激活新 AttemptGrant 后才恢复 environment
      c. 在 lease 内把 transport 交给同一个 CodingTaskSession.run_agent_phase()
      d. 离开 lease 时，无论成功或异常，都先原子进入 REVOKING 拒绝新请求，再冻结 Agent processes、
         cancel/drain streams；两侧 active count 归零后才封存 segment 并进入 REVOKED
      e. 只有关闭 barrier 成功，才冻结 candidate submission
         - barrier 失败：使用 infrastructure-incident rule，不运行 Evaluator、不发布 feedback、不开始新 Attempt；
           封存 partial evidence 并进入 bounded cleanup/close
      f. ephemeral evaluator container 只取冻结的 candidate product source，并按 manifest hash
         overlay harness-owned authoritative tests；在 PhaseDeadlinePolicy 下先运行 visible
         guards/target tests，再运行 hidden guards/target tests；core-v1 不因 visible failure 跳过
         hidden partition
         - candidate-attributable invocation TIMEOUT：普通 failed Attempt，可生成 sanitized feedback
         - evaluator infrastructure/whole-phase unattributed failure：封存含 NOT_RUN 的 partial snapshot，
           使用 infrastructure-incident rule，不发布 PublicFeedback、不消费后续 Attempts，进入 bounded cleanup/close
         - GuardAssetDivergence：使用 evidence-based actor attribution，append ProtocolFailed event 并调用
           reducer，保持 Scored，
           不发布 feedback、不开始新 Attempt
      g. 生成 typed EvaluationSnapshot；regression transitions 由 metrics 从封存的 snapshot sequence
         离线推导，orchestrator 不理解 pytest/SWE-bench 的 test identity
      h. PrivateEvaluationResult -> FeedbackLeakGuard -> PublicFeedback
      i. RunRecorder 原子记录 attempt evidence、snapshot、session id、feedback 和 usage
      j. 通过则记录/保留 first_green_attempt 并进入 CodingTask 收尾；未通过且尚未达到 10 Attempts
         则开始下一 Attempt；第 10 次仍未通过则 append/fsync Scored Exhausted event 并调用 reducer
   8. 若 environment 已安全 quiesce，打开一次 local/network-free finalization_phase；
      candidate code 只读，并对 CodingTaskSession 调用一次 finalize()
      - 若 close barrier 已强制终止 environment，则跳过 finalization 并保留 incident rule 已决定的 disposition
      - mechanism-owned finalize/hook timeout：append MechanismFailed(finalization) event 并调用 reducer，保留
        first_green_attempt 仅作诊断，disposition 保持 Scored
      - finalization environment/control-plane failure：使用 infrastructure-incident rule
   9. 捕获可用的 final 或 partial memory/session evidence；按 AppliedMemorySetupRecord 撤销全部
      task-scoped contributions，只解除 durable MemoryState mount/view 而不删除其内容；销毁
      environment 和本题 credential
      - mechanism-owned cleanup timeout/refusal：append MechanismFailed(cleanup) event 并调用 reducer，保持 Scored
      - managed surface hash divergence：拒绝覆盖，MemoryCleanupRecord 记录 evidence-based actor，
        append ProtocolFailed(actor=candidate|mechanism|unknown) event 并调用 reducer，保持 Scored，并只做
        workspace destruction
      - harness/applier/control-plane cleanup failure：使用 infrastructure-incident rule
      - environment/credential close 超过 deadline 或无法证明销毁：使用 infrastructure-incident rule
   10. 只有 terminal failure event 为空、first_green_attempt 存在且 finalization/cleanup 成功时 outcome 才是
       Completed；否则使用 reducer 结果或 excluded RunAbort。封存 raw outcome/abort、cleanup/close evidence
       后 append/fsync `PositionSealed(k)`，关闭该 position journal。Completed 才进入下一 CodingTask；
       否则后续 CodingTasks = NotReached，终止 Run
→ 封存 BenchmarkRun 与最终 memory snapshots
→ 所有 runs 完成后离线 MemoryAudit；candidate/mechanism-attributable violation 产生 Scored
  ProtocolFailed，真正的 infrastructure/benchmark/experiment contamination 才使用排除 disposition
→ metrics 读取 raw terminal CodingTaskOutcome、first_green_attempt、BenchmarkRunOutcome 与
  BenchmarkRunDisposition，并在 MemoryAudit 后派生 EffectiveCodingTaskOutcome/
  EffectiveBenchmarkRunOutcome
```

跨状态规则：

| 状态 | 下一 Attempt | 下一 CodingTask | 下一 BenchmarkRun |
|---|---|---|---|
| CodingTaskSession history | 保留 | 不保留 | 不保留 |
| CodingTaskEnvironment（container/HOME/tmp/cache） | 保留；两轮之间保持 quiescent，只由新 lease 恢复 | 不保留 | 不保留 |
| candidate code | 保留 | 按 RepositoryScenario policy reset/continue | 不保留 |
| mechanism memory | 保留 | 保留 | 不保留 |
| CodingTask setup plan | 不变 | 生成下一 CodingTask 的新 plan | 独立 mechanism 生成 |
| materialized task-scoped contributions | 保留 | 当前题 finalization 后按 AppliedMemorySetupRecord 全部撤销；下一题只安装新 plan | 不保留 |
| 当前 PublicFeedback input | 成为下一 turn 的输入；随后更新当前指针 | 清空 | 不保留 |
| 已进入 session history 的 feedback | 随 session history 保留 | 不保留 | 不保留 |
| provider credential / CodingTask gateway identity | 保留到 CodingTask 结束 | 不保留 | 不保留 |
| server-side AttemptGrant | agent_phase lease 退出时必撤销；下一 Attempt 新建 | 不保留 | 不保留 |
| finalization model/network grant | 不存在；finalize 严格 local/network-free | 不存在 | 不存在 |
| evaluator container/private copy | 当前 Attempt 后销毁；下一 Attempt 新建 | 不保留 | 不保留 |
| pre-setup/task-entry/Attempt EvaluationSnapshots | 当前 CodingTask 内 append-only；用于 setup 与相邻 Attempt 比较 | 随 run records 保留；continue policy 的 open regression episodes 延续 | 独立封存 |
| run records | harness append-only | harness append-only | 独立封存 |

## 认证与网络

- container authentication feasibility checks 先验证 Claude/Codex OAuth 在 Linux
  container 中的官方认证路径，以及 declared-gateways topology 中没有 provider 直连时的 refresh。
  credential bootstrap 可在 Agent phase 前使用一次官方 browser/code-assisted flow；两次 Agent
  Attempts、session resume 和 refresh 验收必须 headless。若组合拓扑失败，正式实现必须走 D2 保留的
  provider token/API-key 路径或修订拓扑，不能把各项分别成功当成组合成功。
- 原始宿主 credential 不 RW mount；每次检查只使用通过官方路径 materialize 的 tmpfs/scratch store。
- 正式运行的最小 provider credential material 只活到 CodingTask 结束。
- gateway 模式下，container 可以在 CodingTask 内持有稳定且最小的 `CodingTaskGatewayIdentity`；gateway
  server 由 `agent_phase()` lease 在每个 Attempt 开始前激活新的 `AttemptGrant`，并由 lease
  的 fail-closed exit barrier 撤销它。这样长驻 CLI 不需要轮换环境变量，但旧进程不能在
  评估期间继续消费模型预算；usage 和 budget 仍严格按 Attempt 分段记录。
- `AttemptGrant` 的撤销状态机固定为 `ACTIVE -> REVOKING -> REVOKED`。进入 `REVOKING` 后，gateway
  必须拒绝新请求、主动取消或关闭仍在传输的 stream，并把任何迟到 usage 归入原 Attempt；只有
  gateway 与 agent process 两侧的 active-request count 都归零，才可写 usage seal 并进入 evaluator。
  若在 resolved `agent_phase_close_timeout_seconds` 内无法归零，该 Attempt 按 infrastructure incident
  规则终止，且不得运行 Evaluator 或开始下一 Attempt；未知的迟到 usage 不得转嫁给下一 Attempt。
- `finalization_phase()` 不创建 AttemptGrant 或其他网络授权；即使 CodingTask credential 尚未销毁，
  environment 也必须阻断 model gateway 和外部网络，并记录 finalize 的 model usage 为零。
- OAuth forwarding gateway 是 provisional 方案，不从 OAuth 直接推导为唯一方案。
- agent container 无一般 Internet route，只允许访问固定且分别声明的 model reverse proxy 与 OAuth
  HTTPS egress proxy；两者都不得成为 provider direct route 或 general-purpose proxy。
- credential redaction 属于 RunRecorder 的 secret-filtering pipeline，不属于 feedback sanitizer。

## 可复现性

- image pin 到 digest；记录 resolved platform、CLI、Python、Node 和 dependency versions。
- manifest 记录 benchmark id、BenchmarkSuite version/hash、RepositoryScenario hash、
  Variant config hash、model request parameters、canonical policy hashes、resolved
  AttemptPolicy/PhaseDeadlinePolicy、policy source/override verdict、scheduling policy、
  randomization seed、block id、planned/actual order、Run timestamps 和日期。
- raw provider streams 保存原文并记录 producer/parser version；normalized records 带
  `schema_version`。
- LocalExecutionEnvironment 结果标记为 non-isolated，不能与正式 Docker runs 混算。

## Decision Log

D1-D15 保留决定形成时使用的历史术语；D16 起定义当前 canonical language。Decision Log
中的 `Task`、`TaskAgentSession` 或 `BenchmarkCase` 不是仍可用于 active code 的 alias。

| # | 决定 | 日期 |
|---|---|---|
| D1 | agent 使用 Task-scoped Docker environment；evaluator 每 Attempt 使用独立 ephemeral container | 2026-07-11 |
| D2 | 实测优先验证 OAuth；interface 保留 API-key 路径 | 2026-07-11 |
| D3 | PrivateEvaluationResult 与 PublicFeedback 保持独立 interfaces/types | 2026-07-11 |
| D4 | 代码目录使用 interfaces/implementations，不使用 ports/adapters 作为目录名 | 2026-07-11 |
| D5 | internal network + forwarding model gateway 为 provisional OAuth MVP 方案 | 2026-07-11 |
| D6 | F0 OAuth feasibility checks 先行，完成后冻结 authentication/execution interfaces | 2026-07-11 |
| D7 | 首批 contract conditions 使用 none + seeded-readonly，并加入 SyntheticSetupMechanism；“正式机制”角色由 D18 修正 | 2026-07-11 |
| D8 | mini-smoke 先验证 harness；Flask 是第一个真实 BenchmarkCase（现称 RepositoryScenario） | 2026-07-11 |
| D9 | GoldAgent 改名 ReferenceSolutionAgent，仅用于诊断 case/harness | 2026-07-11 |
| D10 | World/Arm/Trial 改名 BenchmarkCase/Variant/BenchmarkRun | 2026-07-11 |
| D11 | 每个 BenchmarkRun 使用独立 MemoryMechanism；每个 Task build/materialize 一次 frozen setup plan；Attempts 内不 setup | 2026-07-11 |
| D12 | contribution phase 不在 Attempt runtime 动态检查；所有 runs 后 MemoryAudit 产生 typed audit outcome/disposition，安全隔离仍实时强制 | 2026-07-11 |
| D13 | 一个 Task 只创建一个 TaskAgentSession；所有 Attempts 继续该 session；下一 Task 必须全新 session | 2026-07-11 |
| D14 | Agent phase 只能通过 fail-closed execution lease 开关；grant、process 与 evidence segment 不由 orchestrator 分步操作 | 2026-07-11 |
| D15 | 第一版 finalization 严格 local/network-free 且 candidate code 只读；未来模型辅助收尾必须使用独立 typed grant | 2026-07-11 |
| D16 | 平台定名 Agent Memory Lab；标准 benchmark 定名 Coding Agent Memory Continuity Benchmark；BenchmarkCase/Task 改名 RepositoryScenario/CodingTask，并引入 BenchmarkSuite | 2026-07-11 |
| D17 | 一个 BenchmarkRun 只运行一个 Variant × 一个 RepositoryScenario × 一次 repetition；BenchmarkSuite 只展开与聚合，MemoryState 不跨 scenario | 2026-07-11 |
| D18 | 正式目标是比较完整 MemoryMechanism 的端到端正确性、效率和可靠性；memory usage 只作诊断，placebo 仅属于可选 ablation suite，none 为 calibration baseline，seeded-readonly 为 diagnostic reference | 2026-07-11 |
| D19 | core-v1 每个 CodingTask 最多 10 Attempts；每个 Attempt 的 Agent phase 独立限时 7200 秒；第 10 次未通过后整个 RepositoryScenario fail-fast，后续 CodingTasks 为 NotReached | 2026-07-12 |
| D20 | 正式 comparison 按 CodingAgent × RepositoryScenario × repetition 分块并平衡交错完整 BenchmarkRuns；pilot/smoke/diagnostic 可顺序执行但必须标为 non-comparative | 2026-07-12 |
| D21 | 所有 tests 通过后只生成并展示 formal plan；启动任何付费或正式 BenchmarkRuns 仍需用户新的明确批准 | 2026-07-12 |
| D22 | BehaviorRegression 定义为相邻可比较 EvaluationSnapshots 中稳定 visible 或 hidden guard 的 PASS→non-infrastructure non-pass；pre/post setup 与相邻 Attempts 分开归因，两类 visibility 分开报告，并提供 any-source Run/Attempt 总览 | 2026-07-12 |
| D23 | batch-1 机制范围为 `none` calibration + canonical mechanism ids `ai_wiki_no_router@b6607b0-default-v1` + `pskoett_self_improvement_loop@20e64cec-full-hooks-v1`；对应 adapter classes 分别为 AIWikiNoRouterMemory 与 SelfImprovementLoopMemory；后者 pin upstream self-improvement + pre-flight-check，并把 promoted guidance 保存在 mechanism-owned durable state | 2026-07-12 |
| D24 | BenchmarkSuite 是 canonical AttemptPolicy 与 PhaseDeadlinePolicy 的唯一所有者；ExperimentPlan override 只产生 non-canonical/non-comparative runs | 2026-07-12 |
| D25 | authoritative visible/hidden guards 都来自 hash-pinned harness-owned assets；Evaluator 只组合 candidate product source，candidate-visible test divergence 不能制造评分证据 | 2026-07-12 |
| D26 | setup/evaluation/finalization/cleanup/close 各有 suite-pinned safety deadline；candidate、mechanism 与 infrastructure timeout 使用 typed attribution，candidate/mechanism timeout 不得伪装成可排除的 infrastructure failure | 2026-07-12 |
| D27 | 每个 CodingTask position 分开保存 first_green_attempt 与 terminal CodingTaskOutcome；first-attempt 只计 Completed+first_green=1，attempts-to-green 只在与 reach/pass/terminal outcomes 同时展示时作为条件效率指标 | 2026-07-12 |
| D28 | continue policy 使用跨 CodingTask 的 open-regression ledger；reset boundary 与 guard retirement 关闭 episode 但不伪装成 Agent recovery | 2026-07-12 |
| D29 | task-scoped contributions 在 CodingTask finalization 后按 AppliedMemorySetupRecord 撤销；durable MemoryState 内容保留，下一题只安装新 plan | 2026-07-12 |
| D30 | setup 在首个 side effect 前开启 AppliedMemorySetupJournal；partial failure 逆序 rollback，并把 setup/cleanup failure 与 infrastructure failure 分开归因 | 2026-07-12 |
| D31 | raw/effective BenchmarkRunOutcome 与 BenchmarkRunDisposition 正交；disposition 区分 Scored、InfrastructureInvalid、BenchmarkInvalid、ExperimentContaminated，candidate/mechanism failure 与 protocol violation 保持 Scored ITT failure | 2026-07-12 |
| D32 | Excluded run 使用 RunAbort 保存 reached partial state；sealed Scored failure 不会被后续 teardown incident 从 ITT 分母抹掉，除非其证据本身被证明不可验证 | 2026-07-12 |
| D33 | MemoryAudit 从 earliest affected task 派生 EffectiveCodingTaskOutcome 与 EffectiveBenchmarkRunOutcome.FailedAt；无法定位的 run-wide protocol failure 在正式 main outcomes 中保守从 position 1 起算失败 | 2026-07-12 |
| D34 | contribution setup 使用严格 write-ahead journal；crash recovery 的 remove interface 只消费 sealed、可序列化 cleanup descriptor，不依赖原进程对象 | 2026-07-12 |
| D35 | PositionReached(k) 在 PreSetupEvaluation 前原子打开 CodingTaskPositionJournal；NotReached 仅表示 marker 不存在；step 10 seal 后的发现不再写 raw position event，而进入 incident + boundary raw outcome 或 post-run effective outcome | 2026-07-12 |
| D36 | ExperimentContaminated 使用 earliest affected block / last clean boundary / full-plan 保守 scope；replacement 必须整块、结构等同、确定性 seed、重新交错并受预批准额度约束 | 2026-07-12 |
| D37 | SetupRegression 是 task-local BehaviorRegression event，不打开 OpenRegressionEpisode；移除 setup surface 不是 recovery 或 episode closure | 2026-07-12 |
| D38 | core-v1/batch-1 只注册 PytestEvaluator；SWEBenchEvaluator deferred | 2026-07-12 |
| D39 | F0 必须验证 declared-gateways topology（model reverse proxy + OAuth HTTPS egress proxy）中的 OAuth refresh，并验证无 provider direct route、更新只发生在 tmpfs credential store、宿主源不变、records 无 secret；同时验证 AttemptGrant 对在途 stream 的 REVOKING/cancel/drain/usage attribution；Agent 工作与 close barrier 使用两只独立 typed deadline clocks | 2026-07-12 |
| D40 | seal 后、下一题 reach 前发现的 Scored protocol failure 使用 raw FailedBetweenPositions 引用 BenchmarkRunIncident；不重开旧 journal、不把下一题标 reached，effective reducer 映射到 incident 的 earliest affected position | 2026-07-12 |

## Container execution feasibility checks

代码使用描述性目录名放在 `tools/feasibility_checks/container_execution_*`，结论写入对应
docs。每个检查只回答一个高风险问题：

1. 无凭证安全骨架：per-CodingTask tmpfs HOME、无 RunRecorder mount、CodingTask 结束销毁、外网 denial。
2. Claude OAuth/headless：使用官方路径 materialize 的隔离 Linux tmpfs credential store，在同一
   CodingTask environment 内完成两次 Attempt 并证明第二次恢复同一 provider session；观察 refresh
   行为。credential bootstrap 可以在 Agent phase 前 user-assisted，但两次 Attempts 与 refresh 必须零交互。
3. Codex OAuth/headless：最小临时 CODEX_HOME，在同一 CodingTask environment 内完成两次
   Attempt 并证明 thread/session 连续；观察 auth.json refresh。
4. internal network + declared-gateways OAuth refresh：拒绝 direct provider/general Internet；对每个选择
   OAuth 的 provider，在 model reverse proxy + OAuth HTTPS egress proxy topology 中跨两个 Attempts
   强制触发 refresh，证明 auth/model routes 都只能经过各自声明的 gateway、refresh 后第二个 Attempt
   成功、更新只写入 per-CodingTask credential
   store、宿主原 credential 不变且 logs/records 无 secret。组合验收失败时不得冻结
   authentication/execution interfaces；必须回到 D2 保留的 API-key/provider-supported token path，或先修改
   gateway topology 后重跑。
5. hooks：记录长驻进程与 CLI resume 两种实现下 `SessionStart`/`SessionEnd` 的实际 cadence，
   验证 `Stop` 每 Attempt/turn 可用、handler 对重复事件幂等、只读 harness config、
   block/timeout 和 agent 无法修改 hook。对 SelfImprovementLoop 另外 pin 并验证
   `SessionStart -> pre-flight.sh`、`UserPromptSubmit -> activator.sh`、
   `PostToolUse(ToolCategory.SHELL_COMMAND) -> error-detector.sh` 的 resolved native matcher、
   payload/context injection；Codex 使用官方
   `features.hooks` contract，并预先解决 exact hook hash trust，不能依赖交互式 `/hooks`。
6. CodingTask isolation：下一 CodingTask 使用新 session id、干净 HOME/tmp/cache，但能看到同一
   BenchmarkRun 的 durable MemoryState。
7. agent-phase lease：Agent 启动后台 writer 后，正常退出、timeout、parser error 与 transport
   exception 都必须执行同一个 close barrier；它先进入 REVOKING 拒绝新请求，再停止 Agent processes、
   cancel/drain streams，归零后封存 evidence segment 并进入 REVOKED。barrier 成功时 evaluator snapshot 稳定并可恢复同一 provider
   session；barrier 失败时强制终止 environment，且绝不运行不稳定的 evaluator snapshot。
   后一种路径必须封存 partial evidence、跳过 finalization，并把 run 标记为
   `InfrastructureInvalid`、排除出正式 metrics。
   contract test 分别使用 1–2 秒的 non-canonical Agent-phase 与 close-barrier override，验证 7200 秒
   production Agent deadline 不包含也不重置 close-barrier clock，禁止测试真的等待 7200 秒；Agent
   timeout 且 barrier 成功时 evaluator 检查 frozen snapshot，barrier failure 时 disposition 为
   `InfrastructureInvalid`。
8. AttemptGrant 与在途 stream：同一 CodingTask 使用稳定 gateway identity，但每轮 grant 独立；lease
   exit 必须执行 `ACTIVE -> REVOKING -> REVOKED`。进入 REVOKING 后拒绝新请求，cancel/close 已在途
   streaming requests，所有晚到 token/usage 仍归旧 Attempt；gateway 与 process observer 都证明
   `active_request_count == 0` 后才 seal usage segment 并进入 REVOKED。resolved
   `agent_phase_close_timeout_seconds` 内无法归零时不得运行 Evaluator 或开始下一 Attempt，记录
   infrastructure incident 并使用统一 disposition rule；
   未知晚到 usage 绝不能记到下一 Attempt。
9. finalization：从 quiescent state 进入只读 candidate-code 模式，逻辑 finalize 恰好一次，
   本地 memory state 成功 flush；所有 model/external-network 请求被拒绝且 model usage 为零，
   最终 memory/session evidence 仍被捕获。
10. evaluation authority/deadlines/snapshots：篡改 candidate 内 visible test copy，证明 Evaluator
    仍从 hash-pinned pristine bundle 运行且记录 GuardAssetDivergence；用短 non-canonical policy 让
    candidate 在 import/collection/test invocation 中分别卡死，证明 candidate TIMEOUT 与
    evaluator infrastructure NOT_RUN 的归因不同。随后在同一 CodingTask 构造
    pre-setup→post-setup 的 SetupRegression，并让
    post-setup task-entry、Attempt 1/2/3 依次形成 `PASS -> FAIL -> PASS -> FAIL`，证明
    visible/hidden partitions 分开保存、相邻回退与恢复可离线
    重算；同时覆盖 flaky exclusion、`NOT_RUN`、candidate timeout、infra-invalid 和 hidden-detail
    feedback leak rejection。
11. setup transaction 与 terminal outcomes：SyntheticSetupMechanism 先成功安装一个 contribution，
    第二个分别 timeout/失败，证明 journal 已在 side effect 前落盘、逆序 rollback、无 stale surface，
    mechanism cleanup failure 与 harness cleanup failure 使用不同 disposition；另构造代码在 Attempt 1
    first-green 后 finalization/cleanup 失败，证明 first_green_attempt 保留但 CodingTaskOutcome 不是
    Completed。
12. position lifecycle：证明 `PositionReached(k)` 在 PreSetupEvaluation 前原子写入，evaluation 随后失败
    时 k 仍 reached；workspace_prepare/reset 在 marker 前失败时 k 为 NotReached 且 RunAbort 保存 target k/
    reached None；k-1 journal seal 后发现旧 contribution 时拒绝 raw append，改写 BenchmarkRunIncident 并
    封存 `FailedBetweenPositions(k-1, k, incident_id)`，保持 k 为 NotReached，再由 effective reducer 派生
    incident 声明的 earliest affected position 的 ProtocolFailed。

任何 credential materialization 都需要用户明确授权。授权允许调用 provider 官方 CLI 和把最小凭证
materialize 到隔离 tmpfs/scratch store，但不等于允许原始 secret 被导出、打印、记录或写入 run
artifacts；禁止修改宿主原始凭证。

## 实施顺序

采用可执行的 vertical slices，而不是先把所有 interfaces 横向写完：

1. Container execution feasibility checks，先不进入 production code。
2. 最小 models + BenchmarkSuite/RepositoryScenario validators + Agent/transport interfaces +
   RunRecorder envelope + canonical AttemptPolicy/PhaseDeadlinePolicy + authoritative guard
   descriptors + CodingTaskPositionJournal/RunAbort/BenchmarkRunIncident/FailedBetweenPositions + raw/effective
   CodingTaskOutcome/BenchmarkRunOutcome/BenchmarkRunDisposition + `MemorySetupPlan`/
   AppliedMemorySetupJournal/AppliedMemorySetupRecord/MemoryCleanupRecord + none，先走通 suite
   expansion、CodingTask build、policy resolution、guard hash validation 和 CodingTask materialization。
3. `minimal-harness-scenario` + ReferenceSolutionAgent + none + DockerExecutionEnvironment
   + PytestEvaluator + MemoryAudit，使用 pristine guard overlay 与短 non-canonical deadlines 跑通一个
   CodingTask、一个 Attempt 和严格 local/network-free 的只读 finalization，并证明 candidate test
   tampering 无法制造 PASS、timeout attribution 正确且 finalize model usage 为零。SWEBenchEvaluator
   保持 deferred。
4. 在同一个 CodingTask 增加失败后的第二 Attempt，验证 PublicFeedback 回到同一个
   CodingTaskSession、session id 不变、setup 不重复；同时覆盖正常、timeout、parser error
   和 transport exception，证明 phase exit 后 snapshot 稳定、旧 AttemptGrant 已撤销、
   evidence segment 已封存、恢复后使用新 grant，且 evaluation 仍是独立容器。用 harness-owned
   visible/hidden guards 建立 task-entry 与每 Attempt snapshots，先验证 PASS→FAIL regression、
   再验证后续 Attempt 恢复不会删除旧 transition evidence。
5. 再增加第二个 CodingTask、seeded-readonly 和 SyntheticSetupMechanism，验证 CodingTaskSession
   已更换、HOME/cache 已清空、repo reset 后生成新 CodingTask plan、MemoryState 跨 CodingTask 保留、
   上一 CodingTask 已完成一次逻辑 finalize、AppliedMemorySetupRecord 已撤销旧 task-scoped surfaces、
   observer diff、continue open-regression ledger、audit 和 run-record isolation。
6. 接 Claude/Codex OAuth implementations，继续使用 `minimal-harness-scenario`，并 contract-test
   AgentInstructions 与 AgentHookBundle renderer。
7. 接 pin 住的 `AIWikiNoRouterMemory`（canonical mechanism id
   `ai_wiki_no_router@b6607b0-default-v1`）；hook-enabled AI Wiki 留给后续 ablation。
   随后接 pin 住的
   SelfImprovementLoopMemory（self-improvement + pre-flight-check + durable promoted guidance）。
   setup 仍只发生在 CodingTask 开始，native hooks 的实际触发不算重复 setup。
8. 移植 Flask RepositoryScenario，加入 `core-v1` suite；先用 ReferenceSolutionAgent 验证
   suite/scenario，不启动真实 mechanism comparison。
9. 完成 metrics（含 CodingTaskOutcome/disposition、visible/hidden/any-source regression reducers）、reports、`memorylab plan`、平衡 scheduler 与 CLI；用 fake agent、短 timeout
   和免费 fixtures 测完 schedule/manifest/10-Attempt fail-fast。所有 tests 通过后只展示 resolved
   Run 数、顺序、7200 秒 Attempt 上限与预计总运行时间，然后停在 formal execution gate。
10. 只有获得用户新的明确批准，才执行任何付费 pilot 或正式 BenchmarkRuns；没有批准时不得因
    实施顺序、tests 通过、schedule 已生成或旧授权而自动开始。
11. 真实 Chat2Skill 的 integration requirements 经 spike 验证后再决定是否增加新的 typed
    contribution。

每个 module 在实现前单独评审 interface；每个阶段结束时必须有可运行的端到端证据。
