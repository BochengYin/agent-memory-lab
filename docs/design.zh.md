# Agent Memory Lab 设计方案 v8.3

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

v8.2 把正式运行阶段统一命名为 **formal benchmark execution**，并把其调度提升为
manifest-bound experiment protocol：Claude 与 Codex 各自进入一条 provider-isolated FIFO lane，
总并发上限为 2、每 provider 上限为 1。任一 `BenchmarkRunOutcome.FailedAt` 原子触发
experiment-level `PAUSE_REQUESTED`；另一条 lane 只能在安全 lifecycle seam 中止并封存 neutral
partial evidence，不能把用户/协议请求的暂停伪装成任何 invalid disposition。只有全部 manifest runs
到达协议允许的终态后，才可运行 MemoryAudit、完整 summary 与正式 score。恢复必须绑定原 manifest、
pause status、records commitments 与 remaining suffix 的 exact bytes，并取得新的精确授权。控制目录与
paused/blocked archive 必须在 pinned artifact root 下逐级 no-follow 打开，并在 retry/并发 mkdir winner
情形也于发布或 move 前重新 fsync 每个父链接；恢复的 `RunAbort` 必须重证 incident
kind/actor/integrity 到 excluded disposition 的精确映射。

v8.3 新增独立的 `learning-v1` evaluation-driven learning protocol，不改写 `core-v1` 或
`long-v1`。它把实验问题从“在 fail-fast Attempt 上限内一次解出”改成“权威失败是否形成 durable
memory，并在下一道 CodingTask 的全新 session 中被回忆和应用”。每题最多三次 medium-effort
diagnostic（absolute 1200 秒、trusted no-progress 600 秒），每次失败公开 target/regression 两类固定
behavior-only feedback；exact candidate 与 evaluator semantics 未变时复用 sealed evaluation，连续两次
未变即停止 diagnostic。仍未解出时执行一次 low-effort、90 秒、candidate-read-only capture phase，封存
`Unsolved` 后继续下一题。任一 evidence/lifecycle failure 产生 scoreless partial；只有完整 sequence 与
experiment all-terminal barrier 都满足时才允许生成明确标注的 non-formal method-performance report；
它们只是正式评分的必要条件，不是授权。production position open 按 workspace materialization、memory
setup、environment open、Agent-session start、task-entry snapshot 与 adapter handoff 投影固定无 payload
reason；任一已分配资源的 cleanup/credential/isolation 无法证明时覆盖为
`POSITION_OPEN_CLEANUP_UNPROVEN`。当前 `formal_score_allowed=false`；任何新 production dispatch 仍须
current phase-specific evidence、新 exact runtime/manifest commitments 与该 manifest 的新精确授权。详细
协议见 [`learning-v1.md`](learning-v1.md)。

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
environment/credential close evidence 与所有 terminal incidents 都已封存后，由 `PositionSealed`
lifecycle seal 原子 append/fsync `PositionSealed(k)`；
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

### Formal benchmark execution lanes、pause 与 resume

formal benchmark execution 的调度 seam 位于 experiment scheduler，处在完整 BenchmarkRun lifecycle
和 `BenchmarkRunOutcome` reducer 之上。它不修改 Attempt、CodingTask 或 BenchmarkRun 的 outcome
precedence，也不把调度状态写回已封存的 raw outcomes。production-bound manifest 必须精确记录：

- `dispatch_policy=provider_lanes_fifo`；
- 每条 lane 的 `lane_id`、`lane_ordinal`、CodingAgent/provider identity 与 lane-local
  `ordered_run_ids`；
- `max_concurrent_benchmark_runs=2`、`max_concurrent_per_lane=1` 与
  `strict_serial_per_provider=true`。单 provider manifest 相应使用总并发 1；
- 两条 lane 的 OAuth lease、gateway、container、workspace、recorder、candidate evidence 与所有
  cleanup/credential-destruction evidence 必须分别拥有独立 identity，不得共享可变资源。

scheduler 只允许每条 lane 领取其 FIFO head。任何一条 lane 封存 `FailedAt`（包括
`Exhausted(max_attempts)`）时，必须在同一原子 scheduler transition 中进入
`PAUSE_REQUESTED`，从此所有 lane 的新 run claim 都返回空。触发 lane 不得领取下一
BenchmarkRun；正在执行的 peer lane 不得开始下一 Attempt、下一 CodingTask 或下一 BenchmarkRun。
peer 在下一个安全 lifecycle seam 撤销 active grant，停止/reap processes，取消 inflight work，
drain streams，关闭 gateway/session、credential store 与 environment，并封存 recorder prefix、resource
cleanup、credential destruction 和 lane-isolation evidence。该 peer 的终态是 neutral partial pause，
`run_abort_recorded=false`、`failure_disposition_recorded=false`；暂停本身不得产生
`InfrastructureInvalid`、`BenchmarkInvalid` 或 `ExperimentContaminated`。

并发 race 使用确定性规则：若两条 lane 在 scheduler lock 取得前都已封存 `FailedAt`，两份 failure
都作为 completed run 保留，最小 manifest ordinal 是唯一 pause trigger；若 pause 到达时 peer 已经封存
terminal outcome，它保持 completed，不再构造 neutral partial；若 peer 仍 active，则必须完成上述安全
close。只有所有当时 active lanes 都变为 completed 或 neutral partial 后，scheduler 才从
`PAUSE_REQUESTED` 进入 `PAUSED`。

若 peer 已封存结构有效的 neutral pause graph，但 cleanup / credential destruction / lane isolation
无法证明，或 completed `FailedAt` trigger 自身缺少 isolation proof，scheduler 必须等所有 active lane
都关闭后进入 typed `PAUSE_BLOCKED` / `ExperimentPauseBlocked`。它保留 blocked partial records 与
NotStarted partition，不得伪造 `RunAbort` 或 failure disposition；固定 `resume_permitted=false`，且不得
生成 `ResumeAuthorizationRequest`。

若 bounded pause-drain deadline 到期，parent 必须先保持全局 start gate 关闭，再对所有仍 active 的
lane worker process group（包括 leader 已退出后仍存活的 descendants）执行独立、短时限的
TERM/KILL/reap；所有 writer 停止后才观察 records。interrupted records 的 opaque 观察有固定 64 MiB
protocol ceiling；超限源在 open/hash/decode 前直接归为 `UNSAFE_OR_UNSTABLE`，不得拖延 pause sealing。
已在 race 中封存的合法 BenchmarkRun terminal 或 neutral pause 优先按其真实 evidence 处理；其余 active
run 进入专用 timed-out partition。该 evidence 只证明 worker process 已回收，并在可行时绑定 opaque
records bytes 的 digest/size；它固定 `safe_lifecycle_seam_proven=false`、credential/environment/isolation
proof=false、`resumable=false`，不得借用 neutral pause seam，也不得合成 RunAbort 或 failure disposition。
该 run 不属于 NotStarted，只有它之后的 lane suffix 保持 NotStarted；最终状态只能是
`PAUSE_BLOCKED`，不生成 resume request、audit、summary 或 score。
parent 的 wait set 必须同时包含各 worker sentinel 与 process-shared pause gate 的 one-shot wake
handle。child 在 durable `FailedAt` 后发布 gate 必须唤醒原本无期限的 wait，并从该时点建立 drain
deadline；这次空 ready wake 不是 deadline expiry，不能立即 force-stop 或伪造 timed-out evidence。

已退出 worker 的 ready batch 必须做两阶段归约，且所有尚未 committed 的 raw records recovery
统一受 64 MiB ceiling 约束。任何已 reap worker（包括 `BaseProcess.start()` 在实际 fork 后抛错的
uncertain start）都必须先通过 artifact-root anchored/no-follow path 恢复 durable records：accepted
`Completed`、`FailedAt`、`RunAbort` 或 neutral pause 保持真实含义；随后先封存 batch 内全部可验证
`FailedAt`，再处理其他 terminal 或
unresolved peer，不能让较小 manifest ordinal 的 worker error 抢先遮蔽 `FailedAt`。若 peer process 已
reap、但没有可接受的 BenchmarkRun/neutral-pause terminal，则先归档 bounded opaque records 观察，再以
`WorkerExitedUnsealedRunEvidence` 记录真实 exit code；safe seam、credential destruction、environment
close、isolation、resumable、RunAbort 与 failure disposition 一律为 false，experiment 只能进入
`PAUSE_BLOCKED`，不得生成 score 或 resume request。若整个 batch 没有可恢复 `FailedAt`，则保留原
worker/recovery error，不得凭空制造 pause。

pause-or-start reservation 是 lifecycle start 的线性化点，但 cross-process lock 只能保护短暂的
reservation decision，不得包住 `BaseProcess.start()`、Agent 或 container lifecycle I/O。只有显式证明
异常发生在调用 `BaseProcess.start()` 之前时，scheduler 才能释放该 claim、保持 run 为 `NotStarted`，
并让 concurrently recovered `FailedAt` 优先生成 pause。只要 process creation 可能已经开始，start /
cleanup error 就不得把该 run 写成 `NotStarted`；pool 必须继续持有该 process，即使第一次 discard
失败也要再次 bounded stop/reap。partial-start process group 最终确定回收后必须先恢复其 records；
只有确实没有 accepted terminal、且存在另一份可恢复 `FailedAt` 时，该 run 才以
`WorkerExitedUnsealedRunEvidence` 进入 non-resumable `PAUSE_BLOCKED`；若不存在
真实 trigger，则原 launch error 保持权威。最终 reap 仍无法证明时不得发布任何声称 worker cleanup
完成的 pause status。

`ExperimentPaused` 是 canonical、owner-only、atomic-no-replace 的 partial status artifact。writer 先在
同目录完成 private staging file 的 write/fsync，再原子发布 final epoch name，因此 mid-write crash 只能
留下不可见 staging，不能暴露 truncated commit marker。它绑定
原 manifest exact-byte seal、trigger run 与 allowlisted outcome projection、同时观察到的 `FailedAt`
runs、completed run ids 与 records commitments/canonical paths、trigger-time closing runs、最终 neutral
paused runs，以及每条 lane 的严格
NotStarted manifest suffix。remaining runs 保持 `NotStarted`，不是 failure；neutral partial run 也不得
混入 NotStarted suffix。partial status 必须固定
`memory_audit_completed=false`、`summary_generated=false`、`formal_score_generated=false`。
只有 manifest 中每个 BenchmarkRun 都到达协议允许的 terminal state，experiment-level all-terminal
barrier 才允许 MemoryAudit、完整 summary 和正式 score/report。
`ExperimentPauseBlocked` 同样固定上述三个 false flag，并且永远不能越过 resume 或 all-terminal
barrier。

status/resume 的控制面不得复制 raw outcome detail：`Exhausted.max_attempts`、
`MechanismFailed.phase`、`ProtocolFailed.actor` 可进入封闭投影，但任意 `ProtocolFailed.reason`、raw
provider/evaluator detail 只由 exact committed records source 约束，绝不进入 status/request bytes。每个
paused run 必须有 matching closing evidence。可恢复 pause operation 先完成并 atomic-no-replace publish
request，再把同 epoch status 作为公开 commit marker；两个文件各自通过 atomic no-replace rename 发布，epoch
allocation 同时检查两个 namespace，因此 crash 或冲突最多留下不可见的 staging/orphan request，不会
留下缺少 request 或只写入部分 bytes 的 canonical paused status。

resume 不是旧 process/session 的 continuation，而是另一个明确授权的 formal operation。canonical
`ResumeAuthorizationRequest` 必须同时验证原 manifest bytes、`ExperimentPaused` status bytes、completed
run ids、每份 completed/neutral-partial `records.jsonl` commitment/path，以及每条 lane 的 paused prefix
和 NotStarted suffix；manifest、status、records、completed ids 或 suffix 任一 drift 都 fail closed。所有
先前 exact-manifest 与 resume authorizations 均视为已消耗，resume 必须取得对当前 canonical request
bytes 的 fresh exact authorization，不能隐式复用历史批准。

runtime preflight 是可逆且不启动 BenchmarkRun 的 validation seam：失败时 current resume request 不标记
为 consumed，用户必须再次显式提交 exact request digest 才能重试。preflight 成功后必须再次验证
manifest/status/request bytes、completed/partial records commitments/path 与 suffix；随后在任何 lane
dispatch 前 exclusive-create consumption artifact。只有已越过这个 revalidated dispatch boundary 的
resume authorization 才视为 one-shot consumed。
status/request 必须从 pinned artifact-root dirfd 开始，对每层 ancestor 使用 no-follow openat；preflight
前后比较完整 ancestor/file identity，而不能用会同时跟随 supplied/expected symlink 的 resolve 比较。
CLI 也必须在 hash authorization bytes 前验证 canonical epoch path，并以相同 1 MiB ceiling 做 rooted read。
live worker records 的首次 seal 同样必须从 pinned artifact-root dirfd 开始，不得只对最终
`records.jsonl` 使用 `O_NOFOLLOW`。`runs/<id>` 到 `paused-runs` / `blocked-runs` 的归档必须验证所有
ancestor 为 owner-controlled real directories，并以跨 pinned dirfd 的 atomic no-replace rename 发布
epoch；预置 symlink 或并发占用 epoch 只能 fail/retry，不能覆盖或把 workspace/candidate evidence
移出 artifact root。

resume 永不重跑 terminal-sealed completed BenchmarkRun。neutral partial BenchmarkRun 的旧 epoch 与
exact record prefix 永久保留；只有其 grant/process/gateway/credential/environment/workspace cleanup 全部
证明完成后，才可在同一 lane 以全新隔离资源开启新 epoch，并从该 BenchmarkRun 的初始状态重新执行。
这是必要的 restart，而不是恢复 candidate state：协议禁止持久化或迁移 candidate patch、raw provider
payload、provider session 或 raw credentials。新 epoch 后才继续 lane-local NotStarted suffix。
若 completed prefix 的 terminal 是 `RunAbort`，resume 在 runtime preflight 与 authorization consumption
之前还必须从 records 重建 live continuation proof：只允许首位置未 reached 的 workspace-prepare
abort、不得存在任何 `PositionReached` prefix，并要求唯一匹配的 excluded disposition、safe emergency
resource cleanup 与 `batch_continuation_safe=true`。fresh authorization 不能覆盖这些 isolation/continuation
条件。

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

## learning-v1 evaluation-driven learning protocol

`core-v1` 与 `long-v1` 的 ordered-progress protocol 回答“在 Attempt 上限内能完成多少有序工作”；
`learning-v1` 回答另一个问题：一次权威评估失败后，Agent 是否得到足够而安全的行为反馈，机制是否把
它写入 durable memory，下一道 CodingTask 的全新 session 是否回忆并应用了这份信息。它是 schema-2
`LearningBenchmarkSuite`，不是给 `long-v1` 临时覆盖 AttemptPolicy，也不回写任何历史 outcome 或 score。

retained D97 execution 能证明前 9 个 BenchmarkRuns 都在 position 1 耗尽 5 Attempts，却不能证明
“hidden tests 天生太难”或“所有 memory mechanism 都无效”。旧协议在 miss 后终止观察窗口，也没有把
failure projection、capture、fresh-session recall 与 application 分成可验证 evidence。安全 aggregate
timing metadata 还显示：68 个已完成 evaluation phases 合计约 205.9 秒、均值约 3.028 秒；48 个已观察
candidate-work intervals 合计约 472 秒、均值约 9.833 秒；另有一个 Agent phase 用满 7200 秒并支配
wall-clock。这些只是 historical descriptive aggregates，不读取 private evaluator detail，也不形成新的
mechanism comparison。它们说明 retained sample 的主要 workflow 风险是无效重复与巨大 stall ceiling，
不是 evaluator 自身的平均执行时间。

canonical learning policy 固定为：

| Policy field | `learning-v1` value |
|---|---:|
| `max_diagnostic_attempts_per_coding_task` | 3 |
| diagnostic effort | `medium` |
| diagnostic absolute / no-progress deadline | 1200 / 600 seconds |
| `unchanged_candidate_limit` | 2 |
| capture effort / absolute deadline | `low` / 90 seconds |
| capture no-progress deadline | `null`（不适用） |
| `ordinary_unsolved_continues` | `true` |
| feedback policy | `structured_target_and_regression` |

### Structured behavior-only feedback

Private evaluator 仍运行 hash-pinned authoritative assets，并保留完整 private result。每次 diagnostic
evaluation 未通过时，唯一允许越过 private-to-Agent seam 的
`StructuredDiagnosticFeedback` 只有两个有序 partition：

```text
target:     pass | fail
regression: pass | fail
```

projection 可以给出固定 action hints：“重新检查 requested behavior 与 edge cases”和“修改时保留
existing behavior”。它不能包含 hidden test id/name、selector、path、assertion、source、raw output、
trace、private evaluator implementation、provider payload、credential 或 candidate patch。这样 Agent
能知道失败属于 target behavior、regression behavior 或两者，而不会得到 hidden suite 的答案。
`infrastructure_failure` 不允许投影成 feedback；该路径产生 typed partial，不能伪装成普通行为失败。

### Diagnostic、exact reuse 与 Unsolved continuation

一个 position 使用同一个 CodingTaskSession 执行最多三次 diagnostic Attempts；每轮依次封存 Agent
phase、candidate evidence，以及 fresh evaluation 或 exact reuse。通过必须同时满足 target 与 regression。
未通过则发布本轮 structured feedback 供下一 Attempt 使用。

diagnostic Agent phase 不是 scheduler thread 内不可取消的同步 provider call。每轮先取得
`LearningDiagnosticHandle`，其 `start_async` 必须把 Agent 放到独立 execution context 后立即返回；只有在
harness 已 freeze evaluator snapshot 且撤销该 invocation 的 candidate-write grant 后，handle 才能发布
candidate completion。`LearningDiagnosticSupervisor` 独占 monotonic clock、completion timestamp、trusted
progress sequence 与 deadline race：600 秒 no-progress 只允许严格连续的
`model_response_completed` / `authoritative_tool_action_completed` / frozen-CLI structured
`agent_session_tool_completed` 重置，1200 秒 absolute 不因任何 progress
延后。completion 必须严格早于两条 deadline；在 deadline 时刻或之后到达的 late candidate 一律关闭
ingress、拒绝 evaluator，不得在 cleanup race 中重新进入结果。

observability 与 liveness 必须分离。production diagnostic adapter 从 harness-owned control plane 发布
payload-free activity：Agent process start/output/completion、model request admitted、response
started/rate-limited activity/completed/failed/cancelled、authoritative tool 与 hook lifecycle。每项只含
supervisor monotonic timestamp、source/kind、严格 source/aggregate sequence 与可选 trusted-progress link；
不得含 provider message、tool name/arguments、command/path、candidate、private evaluator、credential 或 raw
stdout/stderr。process output 与 streaming 只证明 activity，不得重置 600 秒；只有 exact completed events
原子生成 trusted progress。gateway cursor 只回收 observer 已确认的 events，任何真实 history gap 必须
fail closed。dispatcher 将 accepted activity 逐条 append/flush/fsync 到 run-owned public diagnostic JSONL；
该 live journal 仅供非正式诊断，Attempt terminal 后同一 allowlisted trace 还必须进入 candidate/partial seal。

任一 diagnostic deadline 触发固定且 exactly-once 的 `revoke → stop → reap → drain`。manifest 绑定
`equal-four-step-bounded-v1`，把 `agent_phase_close` 总预算固定均分为四个顺序 control-operation budgets；
supervisor 必须在 revoke 前锚定一条共享 aggregate start/deadline，每一步同时受 quarter-share 与剩余
aggregate budget 约束。这两个 aggregate timestamps 进入 allowlisted lifecycle evidence，step 间空档不得
把总预算外的四步伪装成 completed；某一步 unproven 后仍依次尝试其余安全 cleanup，但不得认证为完整关闭。
每一步都必须异步启动并通过 bounded wait 返回 typed completion。四步全 proven 时产生 scoreless
`DIAGNOSTIC_LIVENESS_STOPPED` partial；任何一步 timeout、operation failure、completion 类型/step 不匹配或
无法证明时产生 scoreless `DIAGNOSTIC_STOP_BLOCKED` partial。二者都不是 ordinary `Unsolved` 或 evaluator
infrastructure failure，也不会启动 evaluator/capture。stop evidence 绑定 exact Attempt id、position/Attempt
number、Agent session、provider-session generation 与 session-start MemoryState；随后同步 session-close seam
复用这份 lifecycle evidence：`agent_phase_close` 必须记录指向该 exact lifecycle evidence id 的
`ReusedTiming`，不得再次执行或再占一份 Agent-close timeout budget；close aggregate 只覆盖后续
finalization、memory、credential、environment 与 isolation surfaces，不能把 late candidate 写入 partial。
close evidence 还必须逐项复制 lifecycle 的 completed、grant revoked、process stopped/reaped 与 streams
drained facts；seal/status 重验两者完全一致。若 exact reused lifecycle 不完整、逐项 facts 一致且后续 close
surfaces 全部安全，partial 保留 `DIAGNOSTIC_STOP_BLOCKED`；若后续 close 不安全，或 started work 缺少可用
close evidence，则升级为 `POSITION_CLOSE_UNPROVEN`。两者都不能伪装成 infrastructure failure。

exact reuse 只接受立即前一 Attempt 的下列全部事实：

- current delta lineage 的 base 等于前一 evaluator snapshot tree；
- current 与 source candidate product-tree SHA-256 完全相等；
- evaluator id/runtime/configuration/invocation plan/authoritative guard assets 的
  `EvaluationSemanticCommitment` 完全相等；
- source evaluation 已完成、可计分且没有 infrastructure failure。

满足时记录 `EvaluationReuseEvidence`、source evidence id 与 `ReusedTiming`，并明确
`evaluator_not_invoked=true`；任何 tree、lineage、semantics 或 source eligibility drift 都重新执行
evaluator，不能猜测结果。Attempt 2 exact-unchanged 形成 streak 1；Attempt 3 再次 exact-unchanged
形成 streak 2 并以 `consecutive_unchanged_limit` 停止。all-unchanged 三轮路径因此只运行一次 evaluator，
但仍完整保留三轮 Agent/candidate evidence。

`EvaluationSemanticCommitment` 不能由 caller 以 opaque hashes 自报。harness 必须从实际 typed
`EvaluationPhaseRequest` 用 domain-separated canonical JSON 编译：evaluator id/runtime/configuration、
invocation identity/visibility/order/phase/target-regression partition 与 required partitions；每个 authoritative
guard 的 id、visibility、source/mount path、content hash、selector、role、flaky policy、expected phase、active
positions 及安全的 repository-test routing 字段；另以 `evaluation_request_context_sha256` 绑定 request phase、
candidate Python path、repository source bundle/revision/upstream、policy resolution id 与完整 resolved policies。
公开 evidence 只保留这些 canonical payload 的 digest，不披露 private evaluator 内容。candidate、manifest
expectation 与 evaluator result 必须同时等于 compiled commitment，任一 request field drift 都 fail closed。

若三轮上限或 unchanged cutoff 后仍未通过，position 的普通终态是 `Unsolved`。它不是 legacy
`Exhausted`、`BenchmarkRunOutcome.FailedAt` 或任何 invalid disposition。只要后述 capture 与 close
evidence 完整，scheduler 必须进入下一 CodingTask，不能因“这题没解出”终止对 memory learning 的观察。

### Capture-only 与 fresh-session N+1 evidence

最后一份 failed structured feedback 触发恰好一次 `LearningCaptureRequest`。capture 是独立的
low-effort 90-second Agent phase，不是第四次 Attempt，不运行 evaluator，也没有 no-progress clock。
它只把 behavior-level diagnostic 写入机制声明的 durable MemoryState；candidate code 在此阶段只读，
manifest 绑定 `candidate-read-only-workspace-lease-v1`；harness 在 Agent start 前为 exact session、capture id
与 candidate tree 签发 read-only lease，并封存 lease/enforcement ids、pre-start activation、全阶段没有
candidate write capability、zero write attempts 与 lease close。`candidate_tree_before_sha256` 必须等于
`candidate_tree_after_sha256`，但这只是 secondary integrity check：中途写入后复原仍违反 lease 并 fail
closed。evidence 另行绑定 final Attempt/
feedback ids、memory before/after hashes、measured timing、grant revoked、process reaped 与 streams
drained。capture timeout、code mutation、identity drift 或 close-barrier 缺失都使 sequence partial，不能
降级为普通 `Unsolved`。memory before/after 未变化仍是一条真实完成的 capture attempt，但
`memory_write_observed=false`，不能提升为 captured learning signal。

Production capture 也必须经过 cancellable operation supervisor。Agent process、model gateway、
authoritative tool、hook 与 coarse provider-session envelope 只以 allowlisted kind、单调时间和严格序号进入
`capture-activity.jsonl`；不得保留正文、raw id、tool 名称/参数、命令、路径、candidate patch、evaluator
detail、credential 或 provider output。supervisor 每 30 秒发布一次 untrusted checkpoint，只证明 monitor/writer
仍活着；model response 或 authoritative tool completion 可链接 trusted-progress sequence，但 capture 没有
no-progress clock，任何 activity 都不能移动固定 90 秒 absolute deadline。deadline 且四步 stop 完整使用
`CAPTURE_DEADLINE_STOPPED`；stop lifecycle unproven 使用 `CAPTURE_STOP_BLOCKED`；deadline 前 operation 主动
失败使用 `CAPTURE_OPERATION_FAILED`；只有 operation 正常完成后 memory/lineage/read-only/close evidence
校验失败才使用 `CAPTURE_EVIDENCE_INVALID`。四者都 scoreless、不得保留 raw exception，也不得折叠成一个
无法判断 timeout 与 validation 的 generic reason。

position N 完整关闭后销毁其 CodingTaskSession、credential/environment 和 task-scoped surfaces；position
N+1 必须使用未出现过的新 session id 与 provider-session generation；同一 position 的全部 Attempts 必须
绑定相同 generation 与 session-start MemoryState。每个 position close（包括 solved 与 unchanged-capture
路径）都必须封存 `terminal_memory_state_sha256`；存在 capture 时该值必须等于
`capture.memory_after_sha256`，并且 N 的 terminal hash 始终必须等于 N+1 的 session-start hash。只有
capture id 能否成为 learning signal 取决于 observed write。跨题只保留该 BenchmarkRun 声明的 durable
MemoryState。
N+1 的 candidate evidence 用可用 capture-id 闭集记录 `recalled_capture_ids` 与
`applied_capture_ids`，后者必须是前者子集。对 memory state 确实发生变化的 capture，
finished/partial evidence reducer 必须按 position 顺序重建该闭集：candidate 只能引用更早且
`memory_write_observed=true` 的 capture，不能引用本 position、future、foreign 或未写入的 capture；所有
capture、read-only lease 与 enforcement evidence identity 在整个 sequence 内必须唯一。该检查不能只依赖
runner 的瞬时内存列表，seal/status 时也要重新验证。
`LearningSignalTrace` 把 N 的 signal 映射到 N+1 的
`observed | not_observed | unknown` recall/application；如果 N 已是最后一个 position，没有 N+1
opportunity，就诚实记录 `observed_task_position=null` 与 `unknown`。这些是 protocol-level observed
evidence，不单凭它声称 memory 对后来通过具有因果作用。

### Typed timing、partial 与 scoring barrier

learning evidence 的 timing union 是：

- `MeasuredTiming`：同一 named monotonic clock domain 的 start/end/duration；
- `ReusedTiming`：指向 exact source evidence，不伪造执行时长；
- `NotRunTiming`：固定 reason code 且没有 numeric duration。

diagnostic no-progress clock 只接受 harness-owned、严格连续编号的
`model_response_completed`、`authoritative_tool_action_completed` 或 frozen-CLI structured
`agent_session_tool_completed`。candidate stdout、heartbeat、重复文本、session start/update activity
与 provider-private payload 都不能重置 clock。停止 evidence 区分 `absolute_timeout` 与
`no_progress_timeout`，并绑定最后一个 trusted progress event。candidate 被接受后，runner 用 supervisor-owned
clock domain、start/end 与 trusted-progress sequence 替换 adapter 提供的 diagnostic timing/progress；adapter
不能靠自报时钟延长 deadline。`CandidateCompleted` 与 public candidate evidence 共用同一 replay rule：
progress sequence 必须精确为 `1..N`，timestamps 不得回退或晚于 completion，每个 event 必须严格早于当时
absolute/inactivity deadline，completion 也必须严格早于两者；seal/status 递归 replay，不能信任已构造的
tuple。deadline stop 的 active-position evidence 不接受 late candidate，并保留完整
stop identity 与四步 lifecycle。blocked lifecycle 使用独立的 `DIAGNOSTIC_STOP_BLOCKED` reason，不能改写成
evaluation infrastructure failure。

正常 candidate 路径的 position close 除逐段 measured timing 外，还必须证明 Agent close completed、candidate
write grant revoked、process stopped、process reaped 与 streams drained；只有 aggregate timing 不构成关闭
证明。deadline 路径使用 exact lifecycle 的 `ReusedTiming` 并逐项复制这些 facts。
aggregate、各 close phase timing、credential destruction 与 isolation evidence identity 在 completed
positions 和 active partial close 间必须全局唯一；seal/status 重建 registry，禁止把一个 session 的 close
proof 拼接给另一个 session。artifact boundary 还必须在 allowlisted encoding/hash 前递归重验完整 typed
evidence graph：position、Attempt、candidate、evaluation/reuse、feedback、timing、capture、close 以及 partial
active evidence；不能让被篡改的 nested frozen value 借一个表面合法的 parent 进入 status。
`agent_phase_close_safe` 与 `remaining_close_safe` 分开记录，只有两者都成立才是 `continuation_safe`。
exact incomplete lifecycle、facts 一致且 remaining close safe 时保留 `DIAGNOSTIC_STOP_BLOCKED`；任一
downstream close unsafe 或 started work 无 close evidence 时使用 `POSITION_CLOSE_UNPROVEN`。

只有连续覆盖全部 declared positions、每题都封存 terminal MemoryState，且 Agent close、finalization、memory
cleanup、environment close、credential destruction 与 isolation 都为 continuation-safe 的
`LearningSequenceFinished` 才是 protocol-complete。
一个完整 sequence 可以包含 `Solved` 与 ordinary `Unsolved`，并可进入明确标注为 non-formal 的
method-performance report，分别报告 completed/solved/unsolved、capture attempts、observed memory
writes、`captured_signal_count`、N+1 recalled 和 N+1 applied counts。只有 observed durable-memory
writes 能成为 captured signals。当前 credential-free contract 即使完整也固定
`formal_score_allowed=false`；protocol completeness 不能替代 production admission 或 fresh authorization。
position-open/evaluator infrastructure、candidate lineage/reuse、capture 或 close evidence 任一失败均形成
`LearningSequencePartial(formal_score_allowed=false)`；partial progress/status 可以保留，不能生成完整
正式 score。experiment-level barrier 仍要求 exact manifest 的所有 BenchmarkRuns 都到达协议允许的终态，
且每一个都是 `LearningSequenceFinished`，之后才生成独立的 non-formal `LearningExperimentReport`；
NotStarted/partial 不能算 failure、从分母删除或进入 complete report。该 report 记录
`protocol_complete=true` 与 `formal_score_allowed=false`，不是 formal summary 或 score。当前
credential-free commit 不运行 MemoryAudit、formal summary 或 formal scoring；未来 formal path 除
all-runs-complete 外还必须通过本 commit 尚未实现的 admitted exact production manifest、fresh live
evidence 与 fresh exact authorization gate。

Two-lane dispatcher 的 global admission gate 与 emergency cancellation 必须分离。typed
`LearningSequencePartial` 一经确认，就必须在 cleanup 与 evidence publication 前立即关闭 admission，所有 lane
都不得再启动下一个 BenchmarkRun；若后续 continuation cleanup 仍获正向证明，已经 in-flight 的 peer run 可继续到
自己的正常 close/terminal seam。只有外部 stop 或 emergency cleanup、credential destruction、environment close、
isolation 任一无法证明时，才同时设置 shared emergency-cancel。
diagnostic/capture deadline 只设置 operation-local stop，不得借 admission gate 误杀 peer operation。

公开 `LearningExecutionStatus` wire 把该 barrier 变成可验证 contract。`LearningExecutionCompleted` 绑定
exact manifest bytes、manifest ordinal 顺序中的全部 runs，以及每个 run 从 position 1 开始的完整连续
evidence commitments，并固定 `protocol_complete=true`；当前的 `memory_audit_completed`、
`summary_generated`、`formal_score_allowed` 与 `formal_score_generated` 全为 false。独立
`LearningExperimentReport` 可以聚合完整 evidence，但不改变这些 formal-stage flags。decoder 必须按
manifest 中的 exact run ids、ordinals 与 position sets 重验，不能只比较一个 manifest hash。
status 生成 commitment 前还必须把 recursively validated evidence 与 manifest-owned execution policy
逐项 replay：diagnostic effort/absolute/no-progress、fresh evaluation duration、capture effort/absolute/duration、
diagnostic-stop timeouts，以及 normal/reused close aggregate 与各 phase deadline。runner-time check 不能代替
artifact replay。

`LearningExecutionPartial` 则绑定 completed runs、零或多个 current partial runs（各自的 active position、
已完成 position prefix 与 hash-only partial evidence seal）、这些 runs 的后续 positions 加所有未启动 runs
构成的 exact NotStarted partition，以及固定 `LearningPartialReason`。pre-run interruption 保留全体 runs 为
NotStarted。partial 的 `protocol_complete`、`memory_audit_completed`、`summary_generated`、
`formal_score_allowed` 与 `formal_score_generated` 全部固定 false；exact full manifest cover 使用
`LearningExecutionCompleted`，不另造 audit-incomplete partial reason。status 只允许 stable ids、ordinals、
positions、SHA-256 与 byte counts，不能携带 raw provider/evaluator message、credential、private evaluator
detail 或 candidate patch。provider lanes 并发时，较后 ordinal 的 peer 可以先完成，
所以 completed runs 不要求是一个 global prefix；decoder 通过 exact manifest partition 与 lane-local FIFO
重验把这种合法状态和跳过 run 区分开。

### Conservative time bound 与 production admission

只比较 protocol ceiling，历史 five-Attempt path 对一题最多允许 `5 × 7200 = 36000` 秒 Agent work；
learning failure path 最多是 `3 × 1200 + 90 = 3690` 秒 diagnostics + capture，相差 32310 秒。这个差值
不是 measured saving，也不含 evaluator/cleanup overhead。三次上限相对五次最多移除两次 diagnostic
Agent phases 与两次 fresh evaluations；all-unchanged 三轮又能 exact-reuse 两次 evaluation。600 秒
no-progress deadline 可能进一步提早停止，但没有 trusted evidence 时不承诺节省；capture 新增最多 90 秒，
因为 memory formation 正是新协议的被测行为。

`LearningProtocolManifest` 必须绑定 exact suite bytes/scoring protocol、CodingAgent ids、learning policy、
每个 ordered BenchmarkRun 的 id/ordinal/scenario hash/CodingAgent/Variant/MemoryMechanism/repetition、每个
position 的 CodingTask id 与 evaluator semantic commitment、provider-isolated lane identity、provider/
CodingAgent binding、lane-local FIFO、总/每 lane 并发上限与 strict serial-per-provider rule、capture prompt、
reuse/timing schema、`equal-four-step-bounded-v1` diagnostic-stop control policy，以及每个 CodingAgent 零或
一个 `LearningRuntimeBinding`；每份现存 binding 必须按
`diagnostic → capture` 精确包含两个 profiles。lanes 必须 exact partition 所有 declared runs。每个 phase
runtime profile 绑定
requested/resolved model ids、effort、deadlines、invocation profile SHA-256 和 fresh live-evidence SHA-256；
重复、乱序或 policy drift 全部 fail closed；只有所有 declared CodingAgents 都具备 exact binding 时
`phase_runtime_profiles_declared=true`。即使 profiles 齐全，当前 credential-free manifest 的
`production_execution_admitted` 仍固定为 false，`require_production_runtime()` 必须拒绝 dispatch。
因此 complete credential-free manifest cover 只能生成 non-formal method-performance report，不能设置
`formal_score_allowed=true`、发布正式 leaderboard score 或声称 provider-backed benchmark result。

当前 production runtime lock 只证明既有单一 profile：Codex 固定 `reasoning_effort=high`，不能满足
diagnostic=`medium` 与 capture=`low`；Claude 使用不同 provider parameters 表达运行强度，不能凭名称假定
与 Codex tier 等价。新的 Codex phase-specific declared-gateway profile 本身仍只是 credential-free contract
preimage，不是 live admission。production `LearningDiagnosticHandle`、evaluator、capture 与 whole-session
close adapters 现已统一接入 asynchronous cancellable supervisor，并绑定 `cancel → stop → reap → drain`
lifecycle；但 adapter contract 与 credential-free regression 不能替代 current provider readiness、fresh
phase evidence 或 exact production admission，因此当前仍不能宣称 provider-backed path 已具备已准入的
end-to-end live bounded execution。任何
provider-backed formal learning execution 前，Claude/Codex 都必须取得
phase-specific fresh runtime evidence，生成新的 production runtime/manifest exact bytes，并获得用户对该
exact execution 的新授权。所有当前与历史 manifest authorization 均已消耗；tests、plan、文档或旧授权
不能隐式授权 live work。

当前工作不运行 OAuth repair/enrollment、H2 或 provider-backed BenchmarkRun，不读取或持久化 raw
credentials、provider payload、private evaluator details 或 candidate patches，也不 rebuild、retag 或替换
frozen production image。完整 wire/evidence 说明见 [`learning-v1.md`](learning-v1.md)。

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
  加上一份 scoring 和 protocol manifest；schema-1 的 `core-v1`/`long-v1` 使用 ordered-progress
  AttemptPolicy，schema-2 的 `learning-v1` 使用 LearningEvaluationPolicy。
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
  suite-owned canonical ordered-progress AttemptPolicy 或 LearningEvaluationPolicy，以及共同的
  PhaseDeadlinePolicy，不能静默重写。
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

`BenchmarkSuite` 是 canonical policy 的唯一所有者。上面的 dataclass 是 schema-1 ordered-progress
suite 的形状；schema-2 learning suite 使用上文单独列出的 `LearningEvaluationPolicy`，不把
diagnostic/capture semantics 塞进 legacy AttemptPolicy。ExperimentPlan 默认只引用并 resolve suite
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
| Evaluator | PytestEvaluator（core-v1）/ SWEBenchEvaluator + exact EvaluatorCatalog（long-v1；不改变 core-v1/batch-1） |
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
│   │   └── evaluators/               # PytestEvaluator；SWEBenchEvaluator 用于 long-v1 catalog routes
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
│           ├── core-v1/              # 冻结的历史正式比较线
│           ├── long-v1/              # 45-task ordered-progress 历史比较线
│           └── learning-v1/          # 45-task failure→capture→N+1 use 协议
├── experiment_plans/                 # 要比较的 variants 与重复次数
├── tools/
│   ├── scenario_builders/             # 离线制作 RepositoryScenario
│   ├── long_v1_evaluator_images/      # evaluator image recipes、admission assets 与 exact build lock
│   └── feasibility_checks/            # OAuth、gateway、hook、session extraction 等验证
└── tests/                             # unit / interface contract / integration / smoke
```

## 目录逐项说明

### `src/agent_memory_lab/models/`

- **上游**：interfaces、experiment_orchestrator 和所有 implementations 都会引用。
- **负责**：保存不可变 typed data structures，例如 `ExperimentPlan`、`Variant`、
  `BenchmarkRunId`、`AttemptResult`、`TestObservation`、`EvaluationSnapshot`、
  `TestVisibility`、`LearningEvaluationPolicy`、structured learning feedback/reuse/timing evidence、
  events 和 typed errors。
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
→ resolve suite-owned canonical protocol policy/PhaseDeadlinePolicy；若存在显式 override，整份 plan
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

`learning_evaluation.py` 是 schema-2 suite 的独立 protocol seam：它位于 provider session 与 evaluator
interfaces 之上，拥有三轮 diagnostic、exact evaluation reuse、capture-only、ordinary `Unsolved`
continuation、fresh-session N+1 evidence 与 complete/partial scoring gate。它不修改 schema-1
Attempt/CodingTask outcome reducer。

`execute_run` 只在每个 CodingTask setup 阶段调用 `MemorySetupManager`。Attempt 期间可能触发
Claude/Codex 原生 hooks，但那是 CodingTask 开始前已经安装好的 runtime behavior，不是
orchestrator 再次调用 MemoryMechanism。

同一 CodingTask 的 Agent session history 是允许的短期状态；它必须在下一 CodingTask 前销毁，不能
成为未经声明的跨 CodingTask memory carrier。candidate code 是否跨 CodingTask 则完全由
RepositoryScenario policy 决定，并记录在 manifest。

一个 BenchmarkRun 只属于一个 RepositoryScenario；完成后销毁其 workspace、MemoryState
和 credentials。BenchmarkSuite 只展开 runs 与聚合分数，不允许成为跨 scenario 的隐式
memory carrier。运行 scenario subset 时，报告必须标记为 subset，不能冒充完整 suite score。

这里的“销毁 workspace”只销毁可变执行面，不销毁已经转移到 recorder-owned evidence surface 的
不可变证据。每个有效 Attempt 的 evaluator snapshot 在 cleanup 前必须先完成 candidate evidence
seal；seal 失败属于 infrastructure abort，不能先清理再假装证据完整。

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
- `evaluators/`：core-v1/batch-1 仍只注册 PytestEvaluator；long-v1 的 production composition
  通过 exact `(scenario_id, repository_revision)` catalog route 选择 SWEBenchEvaluator image 与
  resource profile。两条 suite 的 evaluator declaration 互不替换；任何缺失或重叠 route 都 fail closed。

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
  ordered-progress AttemptPolicy 或 schema-2 LearningEvaluationPolicy、PhaseDeadlinePolicy 和
  scoring/protocol metadata。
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

WorkspaceManager 只拥有可变 candidate 与只读 evaluator submission；它不长期保存 candidate
evidence。RunRecorder 在 evaluator submission 已冻结后、调用私有 evaluator 与 runtime cleanup 之前读取
完全相同的 product-source surface。证据明确排除 deterministic `.git` control data，但不能排除任何 evaluator
可见的 product-source path。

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

`learning-v1` 使用更窄的 `StructuredDiagnosticFeedbackProjector`：只发布 target/regression 两个
behavior partition 的 pass/fail 与固定 action hints。它在返回前经过专用 leak guard；任何 test-level
identifier、selector/path、raw output/trace、private evaluator field、provider/credential/candidate data
都会被拒绝，infrastructure failure 也不能通过该类型投影。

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
Claude/Codex 的宿主原始 credential 不做隐式导出或文件复制。只有独立、明确确认的一次性
project enrollment command 可以显示官方 OAuth UI；它在 disposable declared-gateway Agent 中取得
stable snapshot，销毁 credential container 并关闭 bootstrap 后，才把 reusable source 持久化为
project-owned macOS Keychain `READY`。后续 H2 与 formal benchmark execution 只能从该 `READY` source
materialize 每个 CodingTask 的 Linux tmpfs credential store，不得重新登录、显示 UI 或回退到宿主
credential。acquire 后必须立即把 generation 写回 `IN_USE`，每个 Agent phase 关闭时在停止 Agent
process 后、phase seal 前捕获 rotation；container destruction 得到证明后才可 release 为下一 generation
的 `READY`。`UNCERTAIN` 只能经调查和独立 exact repair acknowledgement 修复；`setup-token` 不能替代
forced-refresh 证据。

OAuth materialization 的可持久化证据只声明两件可验证的事：adapter 没有持久化 raw process
output，以及 adapter 自己持有的有界 mutable secret buffers 已清零；它不声称能够擦除 Python
immutable objects、provider process 或其他 runtime 可能产生的全部内存副本。Agent phase 关闭时若需捕获
OAuth rotation，必须先停止 Agent processes，再从当前 tmpfs credential store 重新扫描并注册
`OAUTH_ROTATION` generation，且该注册必须在 Agent phase seal 开始前完成。

Claude v5 是 current live retained schema；Claude v4 与 Codex v2 只保留历史语义，current Codex
schema 是 v3。Claude v5 保留 v4 修正后的 credential-confinement 事实：禁止用 bootstrap/完整 Attempts
前后的 `/home/agent`、`/workspace`、`/tmp` equality 判断 credential escape，因为 provider session、
cache 和 workspace 的正常活动本来就会修改这些声明的 writable tmpfs surfaces。它分别要求：
Attempt 1 已完成 close barrier 并进入 REVOKED、Attempt 2 尚未进入 ACTIVE 时，在同一 agent-uid
fixed action 内只围绕 force-expire mutation 取得 pre/post exact snapshots 并证明相等；runtime Docker
inspect 证明 Agent rootfs read-only、声明的 writable tmpfs topology 精确且没有 host mount；最后对
noncredential writable roots 做 bounded known-secret scan，证明 scan 完成且当时已注册的
bootstrap/access/refresh secret encodings 未被发现。该 scan 不覆盖瞬时、已删除或派生编码，不能被描述为
完整 noninterference proof。v5/v3 还必须绑定实际 acquire 的 project-source generation、完整
source-runtime profile、initial/Attempt rotation writebacks 与 destruction-proven `READY` release；
任何 Claude v3/v4 或 Codex v2 envelope 都不得进入 current runtime lock。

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
  每个有效 Attempt 的 task-entry source snapshot、attempt delta、task cumulative patch 与 evaluator
  product-source tree hash、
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

#### Candidate evidence seal 与 replay

每个已冻结 evaluator submission 的 Attempt 在私有 evaluator 调用和 runtime cleanup 前封存三份
recorder-owned artifact：

- `task-entry.snapshot.json.gz`：当前 CodingTask 进入 Agent phase 前的完整 product-source baseline；
- `attempt-delta.patch.json.gz`：前一个有效 Attempt snapshot（Attempt 1 使用 task-entry）到本次
  evaluator snapshot 的差异；
- `task-cumulative.patch.json.gz`：task-entry 到本次 evaluator snapshot 的完整累计差异。

artifact 使用确定性、版本化、gzip-compressed JSON 编码，支持 text/binary/add/modify/delete/mode 与
目录变化。每个 artifact 以 `O_NOFOLLOW | O_EXCL` 建立、fsync、mode `0o400`；目录由 recorder 拥有、
mode `0o700`，sealed Attempt 目录关闭为 `0o500`。它们位于
`records/private-candidate-evidence/position-N/attempt-M/`，该 root 与 `records.jsonl` 一样绝不挂载给
Agent。

capture 先稳定读取每个 candidate file（lstat/open/fstat inode 与时间/大小复核），拒绝 symlink 和
special file，并对路径和原始 bytes 运行已注册 exact-secret filter；任一命中或检查失败都在写 patch
前 fail closed。这个保证覆盖 runtime 已注册 secret 的原始精确 bytes；它不声称能识别 Agent 主动
变换、分片或加密后的派生编码。

为避免 long-v1 对大仓库在每个 Attempt 重复做全量 sliding scan，recorder 保留上一份已扫描的只读
tree：byte-identical file 复用先前 scan verdict 与同一 immutable bytes object，只对 added/modified
content 运行完整新 scan；每个 file verdict 同时绑定 append-only secret-registry generation，rotation
后未改文件只补扫新增 generation 的 keyed fingerprint batch。整个 artifact seal 持有 registry lease，
注册不能在 scan 与 artifact fsync 之间插入。首个 task-entry baseline 仍完整扫描。相邻 tree diff 与
artifact hash 仍覆盖全部 paths，缓存不能跳过任何发生字节变化的文件或新注册 secret。
每份 Attempt freeze + secret scan + artifact fsync 另受 120 秒 host wall-clock safety ceiling 约束；
超时是 infrastructure abort，不能跳过 evidence 后继续 evaluator。standalone record append 位于异步
signal ceiling 外，继续使用 RunRecorder 不可撕裂的原子 append/fsync boundary。这个 ceiling
不是 Agent budget，也不改变 canonical AttemptPolicy；planner 的 maximum-duration estimate 必须把它
计入每个允许的 Attempt，不能低报正式 manifest 的最坏持续时间。

独立的 append-only `AttemptCandidateEvidence` record 先保存 schema version、task/Attempt identity、repository source
revision、唯一排除项 `.git`、retention class，以及每个 artifact 的相对路径、SHA-256、byte count、
base/result tree SHA-256 和 sorted changed paths；完成 evaluation 后，`AttemptRecord` 或
`PartialAttemptRecord` 必须引用同一 evidence。这样 evaluator exception 也不会让 artifact 变成无记录的
孤儿。公开 summary/report 不投影这些路径或 private test
details，只继续输出聚合 counts/rates；完整 test observations 与 correctness verdict 留在 sealed
private records。

`memorylab replay-attempt` 必须先验证 run summary 对 exact `records.jsonl` bytes 的 source seal、末尾
summary commitment 与 semantic hash，再按记录中的 size/SHA-256 读取 task-entry、本次两个 patch 和
前一 Attempt cumulative patch。它从 task-entry 分别重建 cumulative chain 与相邻 Attempt chain，二者
都必须得到记录的 evaluator tree SHA-256，随后才写出只读 replay tree。当时的 private test
observations 与 correctness verdict（若 evaluation 已完成）由同一 records commitment 认证；v1 replay 默认不重新启动
evaluator，因此“已认证的当时 verdict”与“在新 runtime 重新执行 hidden tests”必须明确区分。

正式 BenchmarkRun 的 candidate evidence retention 是 `formal_indefinite`，无 expiry。普通 diagnostic
记录 `diagnostic_90_days` 与 exact UTC expiry，但 90 天只是最早可处理时间，不是自动删除时间；当前
没有 prune command，所以证据继续保留。未来若加入 pruning，必须先产生独立加密 archive 与可重放
receipt，验证后才允许移除在线 artifact；不能因 TTL 到期直接删除。历史 D79 等在此 contract 上线前
已经清理的 candidate snapshot 无法事后恢复代码级根因，replay 必须明确报告其 predates retained
candidate evidence，而不能猜测。

`records.jsonl` 必须以 `O_NOFOLLOW | O_APPEND` 打开并持有该 descriptor；初始化与每次 append
前后都复核它仍是同一个 regular inode，且 mode/owner 未变化；初始 mode 不得包含 `0o077`。
预存 symlink、非 regular file、
路径替换或 seal 漂移一律 fail closed，不能通过重新按 pathname 打开而把 evidence 写入外部目标。

每个 CodingTask 记录一个稳定 `agent_session_id`。disposable provider boundary 按 Attempt 解析并销毁
ephemeral raw provider stream，不把 payload 交给外部 harness 或 RunRecorder；records 只按 Attempt
切分 allowlisted normalized events、usage 和 feedback。这样既能证明后续 Attempt 继续了同一
session，又能分别计算每次 Attempt 的成本与结果。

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

schema-2 learning metrics 使用独立 reducer：complete sequence 分开统计 Solved/Unsolved、captured
signals、N+1 recall/application 与 observation opportunity；`LearningSequencePartial` 直接拒绝 formal
score。它不能复用 legacy `Exhausted`/FailedAt 分母，也不能把 `unknown` memory observation 算成 false。

### `src/agent_memory_lab/reports/`

- **上游**：metrics results。
- **负责**：生成 Markdown、JSON 或 HTML 报告。
- **下游**：output files。
- **为什么需要**：把“数字怎么算”和“数字怎么展示”分开。

### `src/agent_memory_lab/cli/`

- **上游**：用户执行 `memorylab plan/run/status/resume/validate-suite/validate-scenario/score/report`。
- **负责**：解析参数、加载 ExperimentPlan、选择具体 implementations。
- **下游**：experiment_orchestrator 和 implementations。
- **为什么需要**：它是唯一同时知道 interface 和具体 implementation 的组装位置。

`main.py` 只解析命令；`build_application.py` 创建 Claude/Codex、none/seeded/AIWiki/
SelfImprovementLoop 与 local/docker 对象并注入 execute_experiment/execute_run。core-v1 绑定单一
PytestEvaluator image；long-v1 绑定 SWEBenchEvaluator 与 12-route FormalEvaluatorCatalog，且该
catalog 的 45 个 revision identities 必须精确覆盖 planned suite。

`learning-v1` 当前只闭合 credential-free suite/protocol/manifest contracts；尚未进入 production
`memorylab run` composition。任何未来 CLI admission 必须先取得 phase-specific runtime evidence 并绑定
新的 exact production manifest，不能把本地 learning manifest 当作执行授权。

`memorylab plan` 是只读操作：解析并验证 ExperimentPlan，展示 policy source、resolved
AttemptPolicy/PhaseDeadlinePolicy、canonical/non-canonical verdict、完整 BenchmarkRun 数、平衡
schedule、formal provider lanes、lane-local FIFO 顺序、最大总/每-provider 并发、各 phase 最大时限与预计
总运行时间，但不启动 Agent。`memorylab run`
才执行 schedule。测试、实施步骤或自动化通过不等于获得正式运行授权；所有 harness/benchmark
tests 通过后必须停在 plan 输出，等待用户一次新的明确批准，才可以由 Agent 代为启动任何付费或
正式 BenchmarkRuns。用户亲自执行 `memorylab run` 本身视为明确执行动作。

formal benchmark execution 的 status 命令只读 canonical completed/paused artifact，必须明确区分
completed、neutral partial 与 NotStarted。resume 命令先验证 original manifest、paused status、records
commitments 和 remaining suffix，再消费 pause 阶段已经生成、由用户 fresh exact authorization 覆盖的
canonical resume request；`--authorize-exact-manifest-sha256` 不能替代
`--authorize-exact-resume-request-sha256`。没有 fresh exact resume authorization 时不得加载 runtime 或启动
provider-backed work；runtime preflight 失败不消费 request。preflight 成功并再次验证所有 control/records
commitments 后，接受的 request digest 必须在任何 dispatch 前以 exclusive-create consumption artifact
封存，不能再次使用。status/resume 都不能把
partial experiment 送入 `memorylab score/report`。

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

benchmarks/coding_agent_memory_continuity/suites/long-v1/
└── suite.yaml                       # historical ordered-progress protocol

benchmarks/coding_agent_memory_continuity/suites/learning-v1/
└── suite.yaml                       # schema-2 evaluation-driven learning protocol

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

若 pin 住的 provider hook payload 不提供可验证的 native event id，harness renderer 必须为每次
hook dispatch 生成唯一、不可复用的 `hook_dispatch_id`，并由 append-only dispatch ledger 在调用
handler 前持久化该 id、CodingTask/session/event identity 与顺序号。只有同一个
`hook_dispatch_id` 的 transport retry 可以幂等合并；不同 dispatch 不得仅因 payload hash 相同而
合并，也不得把这个 fallback 宣称为 provider-level exactly-once。当前只读、只注入提醒的 hooks
只有在 feasibility evidence 固化实际 cadence 与重复 dispatch effect 后才可 admission；未来任何
会修改 MemoryState 或 workspace 的 hook 若没有 provider native event id，必须 fail closed，直到
另有可执行证据证明跨 crash 的唯一 dispatch identity。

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

`ToolBundle` 不是 PATH 上“预期可用命令”的说明文字。formal admission 必须把它解析为由 harness
拥有的 authoritative argv-prefix descriptors；Agent 只能通过 harness mediator 发起精确匹配的
prefix，不能直接到达 image 内的原始 executable、改变 argv[0] 或绕过 mediator。descriptor、resolved
executable/content hash、允许的 subcommand prefix 与 denial policy 都写入
AppliedMemorySetupRecord/manifest。AI Wiki no-router profile 第一批只暴露
`aiwiki-toolkit record-reuse` 与 `aiwiki-toolkit record-reuse-check` 两个 prefix；`route`、`doctor`、
work suggestion 以及其他 subcommands 必须不可达。image 中 vendor 了完整 toolkit 不构成授权。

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

schema-1 ordered-progress runtime 的 `OpenAgentPhaseRequest` 携带 ExperimentPlan 已解析的 7200 秒
Agent-phase deadline 与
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

本节是 `core-v1` / `long-v1` schema-1 ordered-progress canonical state machine，保留其既有
AttemptPolicy、`Exhausted` 与 fail-fast semantics。`learning-v1` 不修改这个 reducer；它使用上文独立的
diagnostic→feedback→capture→ordinary-Unsolved continuation state machine。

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
  randomization seed、block id、planned/actual order、formal benchmark execution lane identities、lane-local
  FIFO order、provider identity、并发上限、Run timestamps 和日期。
- raw provider streams 只由 disposable provider boundary 内的绑定 parser 处理；外部 harness/operator
  不读取、复制或持久化。允许封存的 normalized records 记录 producer/parser version、
  `schema_version` 与 bounded typed observations。
- LocalExecutionEnvironment 结果标记为 non-isolated，不能与正式 Docker runs 混算。
- `ExperimentPaused` 与 `ResumeAuthorizationRequest` 分别绑定 exact manifest/status bytes、records
  commitments 和 remaining lane suffix；它们只保存 allowlisted typed metadata，不能保存 raw
  credentials、provider payload、private evaluator details 或 candidate patches。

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
| D35 | PositionReached(k) 在 PreSetupEvaluation 前原子打开 CodingTaskPositionJournal；NotReached 仅表示 marker 不存在；`PositionSealed` lifecycle seal 后的发现不再写 raw position event，而进入 incident + boundary raw outcome 或 post-run effective outcome | 2026-07-12 |
| D36 | ExperimentContaminated 使用 earliest affected block / last clean boundary / full-plan 保守 scope；replacement 必须整块、结构等同、确定性 seed、重新交错并受预批准额度约束 | 2026-07-12 |
| D37 | SetupRegression 是 task-local BehaviorRegression event，不打开 OpenRegressionEpisode；移除 setup surface 不是 recovery 或 episode closure | 2026-07-12 |
| D38 | core-v1/batch-1 只注册 PytestEvaluator；SWEBenchEvaluator deferred | 2026-07-12 |
| D39 | F0 必须验证 declared-gateways topology（model reverse proxy + OAuth HTTPS egress proxy）中的 OAuth refresh，并验证无 provider direct route、credential document 更新只发生在 tmpfs credential store、宿主源不变、records 无 secret；同时验证 AttemptGrant 对在途 stream 的 REVOKING/cancel/drain/usage attribution；Agent 工作与 close barrier 使用两只独立 typed deadline clocks；noncredential writable-root observation window 由 D49 澄清 | 2026-07-12 |
| D40 | seal 后、下一题 reach 前发现的 Scored protocol failure 使用 raw FailedBetweenPositions 引用 BenchmarkRunIncident；不重开旧 journal、不把下一题标 reached，effective reducer 映射到 incident 的 earliest affected position | 2026-07-12 |
| D41 | provider 无 native hook event id 时使用 harness `hook_dispatch_id` + append-only dispatch ledger；只允许同 dispatch transport retry 幂等，不按 payload hash 合并、不声称 provider-level exactly-once；只读 hooks 须有 cadence/effect evidence，未来 mutating hooks 无 native id 时 fail closed | 2026-07-16 |
| D42 | formal ToolBundle 解析为 harness mediator 强制的 authoritative argv prefixes，raw executable 对 Agent 不可达；raw-tool root 必须由 Agent 不可遍历的空 tmpfs 覆盖并取得实际 runtime owner/mode/拒绝访问证据，不能只信任 Docker create argv；AI Wiki no-router 第一批仅允许 `record-reuse` 与 `record-reuse-check` | 2026-07-16 |
| D43 | H2 live contract v4 将 synthetic block-once Stop probe 与三个正式 mechanism handlers 分开 pin；每条 strategy evidence 必须同时绑定 `probe_configuration_sha256` 与 `probe_handler_sha256`，provider cadence/effect digest 通过 canonical strategy hashes 传递绑定；probe 只写 sidecar-private tmpfs，不属于正式 mechanism 或 BenchmarkRun（历史记录；当前 contract 已由 D44 取代） | 2026-07-17 |
| D44 | H2 live contract v5 取代 D43 作为当前 contract：同一个 bounded strict-JSON executable 为 `SessionStart`、`UserPromptSubmit`、`PostToolUse(Bash)`、`Stop` 生成四条独立 context-effect evidence，并在 Claude 增加完全不读/不输出 nonce、也不触碰 Stop state 的 cadence-only `SessionEnd` 注册；Codex 0.144.1 只 pin 官方支持的四个注册，把 `SessionEnd` unavailable 作为 hash-bound capability finding，CLI process/session close 只算 lifecycle evidence，声明 native `SessionEnd` 依赖的机制在 Codex 上仍 fail closed。每条 strategy 在 sidecar nested tmpfs 以 root:root/0600、`O_EXCL|O_NOFOLLOW`、file+parent fsync 创建精确 nonce 文件，证明 Agent 与 parent socket volume 不可见，并逐 strategy reset/destroy Stop marker 与 nonce；同 dispatch retry 只由 append-only relay ledger replay，下一次 distinct Stop 才再次执行 handler；close barrier 必须 `REVOKING -> stop -> drain -> destroy private state -> seal -> REVOKED`，prefix 不完整绝不 seal。request-bound parser 用当次 nonce 校验四个 marker digest；installed parser 只校验固定 schema/pins/canonical record integrity，不虚构已销毁 nonce 的真实性。mutable owner buffer clear 只声明 bounded non-persistence，不声明 Python immutable copies 被擦除。当前 handler/Claude config/Codex config/live contract SHA-256 分别为 `b85f26c1c7cc443db0b3a37c90a4dc3e9c0c7e675d34bae3e658daf86f27c208`、`b9b29ea8f94abc9792ce2770ae435464aef6b3c56e945c07ba36f84bd13af956`、`2ec2b50b517136d7ab5d2b02fa36beb2ee54784e03c2dba3428c4c71eb8c832d`、`7eebca5c8eb7e3379949a36ed3e285130654d3c34ce93bcdd0e1acca69bc249d`；sanitized capture/live result/provider evidence schemas 为 v5/v5/v4（历史记录；当前 contract 已由 D45 取代） | 2026-07-17 |
| D45 | H2 live contract v10 取代 D44 作为当时的 current contract。canonical live contract SHA-256 为 `74259b7694ab1fe3ce36e33cfa1af1b544db8731c07c40616e8ea8039ec71dbf`，production gateway sidecar program SHA-256 为 `57853ede573465f3b56eb8f73bdbafa797181e2224ce766e9275851d1d60f28a`；sanitized capture、live result、provider evidence、gateway model runtime observation schemas 分别为 v7/v7/v6/v2。Claude 精确声明 requested model `claude-sonnet-4-5`、resolved model `claude-sonnet-4-5-20250929`、`max_tokens=32000`、`thinking.budget_tokens=31999`，且 `thinking` 只能有 `budget_tokens` 与 `type=enabled`；Codex 精确声明 requested/resolved model `gpt-5.6-sol`、provider `aml_local`、`parallel_tool_calls=false`、`reasoning.effort=high`、`text.verbosity=low`，closed vocabulary 中其余未声明参数必须缺失。gateway 在 provider write 前校验 bounded、strict、duplicate-key-free JSON，成功后只转发 `JSON.stringify(validated parsed envelope)` 的 normalized buffer，以该 buffer 的 byte length 重写 `Content-Length`，不转发原 raw bytes。Claude 每个 strategy 的真实非致命 `HEAD` 后接一个 inference `POST`，authoritative model gateway counts 固定为 received/provider/denied=`2/1/1`、denial=`route_not_declared:1`；Codex 对精确本地 catalog target `/backend-api/codex/models?client_version=0.144.1` 返回 404、绝不转发 provider，并把 catalog fallback 次序固定为 CLI resume 在两个 inference 前 `2,3`、long-lived app-server 在两个 inference 前 `2,1`，对应 counts 分别为 `7/2/5` 与 `5/2/3`、denial=`local_catalog_fallback:5/3`。每个 provider scenario 使用一只 300 秒 absolute provider deadline、最多 4 个 model turns；这不替代正式 Attempt 的 7200 秒 Agent clock 或独立 close clock（历史记录；current contract 已由 D50 取代） | 2026-07-17 |
| D46 | Codex 正式执行只能使用 `--ask-for-approval never --sandbox workspace-write`，禁止 `--dangerously-bypass-approvals-and-sandbox`、`danger-full-access`、hook-trust bypass 与 `seccomp=unconfined`。outer Docker boundary 使用 repo-owned `codex-workspace-write-minimal-seccomp-v1`，profile SHA-256 为 `fd92c7b02d40c3a0d813df4ec69e4142cd411692050377f052ce84192a830b50`；其基线 provenance 是未修改 Docker Engine 28.5.2 default seccomp bytes SHA-256 `01536f1d1df938ae611eba20d6349e0de7a99b6ecdee1549427a0b01b8301e28`，只追加 Codex inner workspace sandbox 所需的 masked `CLONE_NEWUSER` clone/unshare 与 mount/pivot_root/umount2 rules。source 读取必须通过 `lstat`、`O_NOFOLLOW`、opened inode/device、regular-file、size 与 content-hash 验证；Docker create 期间只传入同一已验证 bytes 的 private staged copy（directory 0700、file 0400），create 返回后才清理，以关闭 source path check/use replacement window。contract id/hash 已进入 production execution runtime-lock configuration hash；custom profile 只允许 Codex Agent create，Claude Agent、hook sidecar 与 source initializer 必须保留 Docker default seccomp。本轮真实 credential-free Docker probe 已证明 default seccomp 可被分类为阻止 inner sandbox、exact profile 允许 inner sandbox、outer command 仍可运行；H2 topology 的 provider-aware `docker inspect` 也已逐容器证明 Codex Agent 的 inline seccomp canonical JSON 与 pin 完全一致，而非 Codex containers 没有 custom seccomp。任一 pin、staging、inspect 或 provider-scope 不一致都 fail closed | 2026-07-17 |
| D47 | OAuth feasibility retained artifact 必须使用完整 canonical envelope：当时冻结为 Claude schema v3、Codex schema v2；commitment 同时覆盖 sanitized `evidence` 与 typed `runtime_binding`。`runtime_binding` 精确绑定 provider/coding-agent identity、provider-base image content id、harness source SHA-256、platform、CLI id/version/absolute executable path、gateway feasibility contract hash 与 credential materialization profile hash。production runtime lock v2 保留两份完整 canonical envelope preimage，而非只保留摘要；lock builder 必须把它们与同一 production image lock、Agent admission manifest 及正式 gateway/credential contracts 重新交叉验证，loader 必须重新解析、验证完整 preimage 与 byte pin。任一 legacy unbound artifact、provider swap 或任一 binding 漂移都 fail closed。Claude current schema 已由 D49 升为 v4；本条的 v3 只保留历史语义 | 2026-07-17 |
| D48 | 经授权的真实官方 Claude CLI materialization 已通过 sanitized presence evidence 证明 `subscriptionType` 可以缺席。Claude credential 的通过条件固定为 non-empty `accessToken`、non-empty `refreshToken`、positive numeric `expiresAt` 与 non-empty `scopes`；`subscriptionType`、`clientId` 只作为 retained observational metadata，允许存在或缺席，不得用其缺席判 materialization failure。force-expire/compare 除明确替换 access sentinel 与 expiry 外，必须原样保留完整 credential document、所有未知字段，以及每个可选字段原有的存在或缺席状态，不得通过重建 allowlisted subset 添加、删除或归一化字段；对外仍只返回 sanitized fixed-schema evidence。此修订不降低 credential store 的 owner/mode、symlink/regular-file/hard-link/stat identity、bounded shape、secret scanner、tmpfs confinement、host-source absence 或 network isolation 要求 | 2026-07-17 |
| D49 | Claude OAuth F0 的旧 v3 phase-wide noncredential writable-root equality 无效：bootstrap 与两个 Agent Attempts 会在 `/home/agent`、`/workspace`、`/tmp` 产生正常的 session/cache/workspace 写入，不能把这些变化误判为 credential escape。current v4 把 confinement evidence 分成三类：(1) Attempt 1 close barrier 完成并进入 REVOKED 后、Attempt 2 进入 ACTIVE 前，在同一个 agent-uid fixed action 中对 `/home/agent`、`/workspace`、`/tmp` 取得 force-expire mutation 前后 exact snapshot，并要求仅这个原子、quiescent mutation window 内相等；(2) 由 runtime Docker inspect 证明 Agent rootfs read-only、声明的 writable tmpfs topology 精确且无 host mount；(3) 对 noncredential writable roots 执行 bounded known-secret scan，并要求 scan 完成且没有发现当时已注册的 bootstrap/access/refresh secret encodings。该 scan 只证明扫描时已知编码未出现，不声称覆盖瞬时、已删除或派生编码。Claude current retained live envelope 升为 schema v4，legacy v3 明确不得进入 current runtime lock；Codex schema v2 不变。D48 的完整 credential transition、declared gateways/no-direct-route 与 cleanup evidence 仍共同构成 refresh confinement，不由任何单一布尔值替代 | 2026-07-18 |
| D50 | Claude/Codex subscription OAuth 改为 project-owned macOS Keychain 中的一次 enrollment、后续复用。只有独立的 explicit enrollment command 可以显示官方 OAuth UI；`READY` 直接返回 `ready_reused`，missing 才在 disposable declared-gateway Agent 中登录，必须先取得并注册 stable snapshot、销毁 credential container、关闭 bootstrap，最后才能持久化 `READY`。`UNCERTAIN` 永不静默替换，只能在调查后用第二个 exact repair acknowledgement 重新 enrollment；formal `memorylab run` 与 H2 live runner 禁止 implicit enrollment/UI，只能消费预先存在的 `READY`。Keychain helper 必须使用显式 absolute path、binary SHA-256 与 lock root，Security.framework authentication UI 固定 fail；current state/helper-source contracts 分别为 `70728501980daae1c02e91b06d9a933bf5760fcafd29ec0c30835ce2863e90b9` 与 `f0f8c73588efa89cf698f7e0ebbc18548cdd7d1a9a919539dc335472b1279db1`，Claude/Codex materialization profile SHA-256 分别为 `dc3ac95016c444df6862ed02f8ab67e69bf292af8ed6bfe463dbb344bf113154` 与 `8c53e2d6ffde5c0a45b3232635ab344cdfe7720d4ed3df13b5dea78d5a7a231f`。H2 current live contract 为 v12，SHA-256 `6b31dddc493cb531ec9ad898b772a7a959f551e8bf22b6bb02f34242eb695294`；sanitized capture/live result/provider evidence/project OAuth lifecycle/model observation schemas 为 v8/v9/v8/v1/v2。retained lifecycle 必须绑定 exact source-runtime profile、`h2-{provider}-hook-probe`、两个 exact strategy Attempt ids，并证明 `READY -> immediate IN_USE writeback -> CLI-resume writeback -> long-lived writeback -> destruction-proven READY release`；每次 Attempt writeback 必须在 Agent process stop 后、phase seal 前完成。其 canonical commitment 进入 provider cadence/effect digest，runtime-lock builder 再与 exact project-source runtime profile 交叉验证；raw/effective outcome、disposition、7200 秒 Agent deadline 与独立 close clock 的既有规则不变 | 2026-07-18 |
| D51 | D50 前的 Claude v4/Codex v2 retained OAuth artifacts 只保留历史语义，不得伪装成 current evidence。current Claude v5/Codex v3 live gates 只能从预先存在的 project Keychain `READY` 开始，禁止 login、OAuth UI 与 implicit enrollment；完整 runtime binding 必须绑定 exact production Agent image、CLI、gateway/materialization contracts 以及 project-source runtime configuration 的完整 canonical preimage。每个 provider 必须证明实际 acquire 的 `READY` 前代 generation、initial/Attempt rotation writeback、container destruction 后 `READY` release；早期 advisory preflight generation 不得覆盖 transaction 中实际取得的 generation。7200 秒 Agent clock、独立 close clock、raw/effective outcomes 与 disposition 规则不变 | 2026-07-18 |
| D52 | Docker 对 `tmpfs-mode=000` 的 numeric zero 使用空值省略，实测容器内会回退为 `0755`，因此该旧写法不得作为 raw-tool 隔离证据。formal、H2、Claude v5 与 Codex v3 统一使用 root:root `0700`、64 KiB 的空 tmpfs 覆盖 `/opt/agent-memory-lab/raw-tools`，并在 Agent 用户上下文证明 mount 存在、owner/mode 精确、目录不可列、raw artifact 不可读、只有 public mediator client 可执行且无已声明 mediator socket 时 fail closed。丢失的 provider-base `adf29…` OCI provenance index 不得通过重新运行非字节可复现的 npm build 伪造；原 pin 保留。D52 当时的 exact Agent `666cbb…` 通过提交的十层 provider rootfs diff-id prefix 与 image labels 交叉验证；它现在只作为 D54 current derivative 的 exact parent | 2026-07-18 |
| D53 | H2 enrollment 与 formal production Agent container 保持 `--cap-drop ALL`，只加入 `CHOWN`、`DAC_READ_SEARCH`、`KILL`、`SETGID`、`SETUID` 五项固定 credential-store root capability；不得加入 `FOWNER`、`DAC_OVERRIDE` 或其他能力。store preparation 必须在 owner-only mutation 全部完成后才 `chown`，即 `mkdir -> chmod -> chown -> verify`，避免通过扩大 capability 修复顺序错误。无凭证、`--network none` 的 current production image runtime proof 必须同时证明 Agent PID 1 与 provider-role uid 10001 的 `CapPrm/CapEff=0`，root exec 的 bounding/permitted/effective set 精确等于这五项并能执行同一 production prepare script，且 read-only rootfs、no-new-privileges、无 bind mount、非 privileged 与 identity-verified container removal 全部成立 | 2026-07-18 |
| D54 | production Agent 采用已批准的 derivative 方案 A：先验证 parent/current 完整 24-file harness closure、相同 canonical path set `7e41b6…` 与 full hashes `6c24a0…`/`33397d…`，再只允许 `agent_memory_lab/authentication/official_oauth.py` 从 `1d6f16…` 替换为 `58b30c…`，禁止增加、删除或第二处内容变化。exact parent `666cbb…` 由本地 daemon 按 immutable content ID 导出，经 bounded safe extraction、OCI index/manifest/config/blob、platform、labels 与完整 20-layer diff-id closure 校验后，通过 digest-selected `oci-layout://…@sha256:666cbb…` named context 供两个 `--network=none --pull=false --no-cache` BuildKit pass 使用；不得解析 registry 或创建 mutable parent tag。两次 build 均产生 current Agent `fc9e24…`、config `35a9bc…` 与唯一 derivative diff-id `9eeecd…`，随后才提升 production tag；temporary tag cleanup 只删除仍指向 expected ID 的 tag，任何有潜在 daemon side effect 的 client failure 都按 observed exact-current / previous-or-absent / unknown 三态对账，unknown identity 不得覆盖或删除。production image lock schema v2、runtime lock、check 与 admission 均 pin current `fc9e24…`，evaluator 保持 `9ad3bb…` | 2026-07-18 |
| D55 | D50 与 D54 的机制保持不变，但其中标记为 current 的派生 pins 由本条取代。declared-gateways topology 必须从固定 URL 解析并注册 Agent 可解析的 exact aliases `model` 与 `oauth`；动态 scope 只能用于资源名，不能替代协议主机名。Claude `claudeAiOauth` 的已知 observational metadata `clientId`、`rateLimitTier`、`subscriptionType` 允许 omitted、JSON null 或 bounded non-empty ASCII string；null 按 sanitized absent 处理，原 credential document 结构保持不变，且这些已知 metadata 不注册为 secret，access/refresh token 与 bounded unknown string leaves 仍按 secret 处理。enrollment 失败时只允许在 cleanup 已证明后输出固定、无敏感内容的 operator diagnostic，cleanup failure 优先并抑制其他诊断。current official Claude/Codex materialization profile SHA-256 为 `7bbd4976485485bc9f2b96f16d3ae9a7d1489d642cc5044beea9afc089a76f58`/`b37f914980952c1e4e82dd522d7ed8642d3f98251232d7891c58572a3bc7ac99`，project profiles 为 `f0003bc59c7e5c7d82d5d427765076dbea16e32d370b8e8e3623c885bb3f1d69`/`b9dd316d12742277f1d283011a856a5eea606becc629bcf03358fb434eee8d9b`，reusable document-pipe 为 `8ef0fd8b2a6e49daf015ea98284f25e396fc118a09c8e5c3c3fb416df87545c8`，H2 v12 current contract 为 `fb5d818a7d05f0976cb4d260420e01e24044262918e046b5c37193dfc9e58cf9`。production image 继续使用已批准的 derivative 方案 A，parent `666cbb…`、24-file path set `7e41b6…`、parent closure `6c24a0…` 与 evaluator `9ad3bb…` 不变；唯一 overlay 仍为 `agent_memory_lab/authentication/official_oauth.py`，current file/full closure 为 `90b895…`/`7c035a…`。两个标准 `--network=none --pull=false --no-cache` pass 均产生 OCI manifest/image ID `9e545f…`、config `b0581e…` 与唯一 derivative diff-id `fbff2e…`，production tag 经 old=`fc9e24…`/new=`9e545f…`/unknown 三态对账后提升并由默认 builder 幂等复现 | 2026-07-18 |

| D56 | D50–D55 的安全与运行机制保持不变，current 派生契约与 pins 由本条取代。Claude authorization request 仍必须精确使用冻结的 `CLAUDE_SUBSCRIPTION_SCOPES`；provider credential document 中实际返回的 `scopes` 是从同一 stable snapshot 提取的非敏感 granted metadata，不再要求与 requested scopes 完全相等。granted scopes 必须非空、唯一、排序，单项为最多 256 字符的 bounded ASCII provider scope name，总数最多 64、空格连接后最多 1024 bytes；enrollment 与 rotation 必须把 refresh token 和 granted scopes 在同一 Keychain replacement 中原子写入，READY lease 携带该 tuple，Claude materialization 以空格分隔传给 `CLAUDE_CODE_OAUTH_SCOPES`，Codex 对应 tuple 必须严格为空。current Keychain state/helper-source contracts 为 `885b07fc31cedb3c77979fec3ca301ee1da37308d1459c282a9eee8476660f66`/`894fdc106a4ea0bcf41dd29225fcf879fc18bf1a435b918467e6a77a35a6cdb8`，official Claude/Codex profiles 为 `8fe51dba4c9830d36708aca100e55e44ce4ddb5c3a084ea85ce1e9e10cbfaf38`/`b37f914980952c1e4e82dd522d7ed8642d3f98251232d7891c58572a3bc7ac99`，project profiles 为 `63d482aadeb7b41b7b7848a0f10b5fcb6998fc9eb9d636dc801d6d49d4a26738`/`3ff8678bb79aec3ba2dc195d5c638d8b6fc9268caa0e2d7288da9b72ea8f7957`，reusable document-pipe 为 `fd5ae68925100b32ea2eaf650e1b6d2f1f8b46fd092e61121eb8d918c05d5c93`，本机 exact helper binding 的 source-runtime profile 为 `d8c53634fc34d8cb35fa4515d07dddbbcc9dd5134127afc5ac3cb5989f14ec7f`，H2 v12 current contract 为 `e90755130df5a84542b7623f96ca7ae730313215b4b52d5e1016a30739fcd4b8`。production image 继续使用已批准的 derivative 方案 A；parent `666cbb…`、24-file path set `7e41b6…`、parent closure `6c24a0…` 与 evaluator `9ad3bb…` 不变，唯一 overlay `agent_memory_lab/authentication/official_oauth.py` 的 current file/full closure 为 `552526…`/`df8b5a…`。两个独立 `--network=none --pull=false --no-cache` calibration pass、migration build 与标准 builder 幂等复现均产生 OCI manifest/image ID `2eb503…`、config `d74776…` 与唯一 derivative diff-id `60c5a7…`；production tag 仅在 old=`9e545f…`/new=`2eb503…`/unknown 三态对账后提升，unknown identity 不得覆盖或删除。credential-free mediator、hook private ledger、双镜像 admission、五项 capability 与 private-state nested tmpfs 实机检查均必须绑定 new image 并通过 | 2026-07-18 |

| D57 | D50–D56 的 project-owned OAuth、READY reuse、image 与 H2 机制保持不变。本轮把 explicit Codex enrollment 的官方 app-server RPC 与 bounded provider stdout/stderr 全部移入 disposable Agent container：root supervisor 使用 production credential-store initializer 建立完整 store，以无 capability 的 uid/gid 10001 启动 provider，完成 exact protocol 后先 stop/drain，再用 current credential-derived bootstrap-output scanner 检查捕获内容，最后只向 host 返回 fixed prompt envelope 与 terminal verdict；prompt envelope 仅含 canonical verification URL、repr-hidden canonical `loginId` 与 `userCode`，后两者必须在 user-code 展示前一起注册，scanner 未完成必须 fail closed。非空 provider stderr 只有在 container-local scan 完成且 raw buffers 已在 container 内丢弃后才可接受；未采用该 relay 的 direct transport 仍要求 empty stderr。outer host relay 与 inner provider/close/drain/scan 使用同一 absolute work deadline 的递减预算，prompt callback 必须按当时剩余时间重算 UI budget；enrollment cleanup 的 container removal 与 bootstrap close 共享一只 absolute parent deadline，close 仍保留独立 policy ceiling 并取两者剩余值的较小者。cleanup 失败保留 credential-container absence 与 exact bootstrap close failed-operation 的固定诊断，优先抑制其他 operator diagnostic，且失败后不重复 close。该 relay source 是有 focused contract tests 的 feasibility plumbing，不新增独立 formal hash；current official Codex profile `b37f914…` 继续 hash-bind 两个 transient 与 registration timing，新的 READY reuse/H2 retained evidence 再绑定实际 live harness。production gateway sidecar 对 allowed CONNECT client reset 安装 socket error handler，对 denial write 的 client reset 安装固定 EPIPE handler，避免未捕获 `ECONNRESET`/`EPIPE` 在 close barrier 前杀死 sidecar；current sidecar program SHA-256 为 `d71494f275462fe3534fc728bc50c822fde1c5c3c6aa2f00702fb5992402f0f5`。这些 host-inline/support 变化不在 production image 的 24-file closure；full closure `df8b5a…`、overlay `552526…` 与 image `2eb503…` 保持不变 | 2026-07-19 |

| D58 | D50–D57 的 derivative 方案 A、安全构建与三态提升机制保持不变，current image pins 由本条取代。D57 后进入 24-file closure 的 `agent_memory_lab/execution/bounded_subprocess.py` deadline 修订必须进入 production image；即时 parent 固定为已批准的 `2eb50342e9ff8a6e8afd62abe476bfd7537aafc77cc64cb0567ea320d6bd9bcf`，其 label provenance parent 仍为 `666cbba8ce1cd1793fa31d0f46fdebc78d730db54076f69b930efa2ff611b4c3`，完整 parent rootfs 为原 20-layer closure 后追加 `60c5a7bc1570748a79db871afa1d06c22c9ec7654def40ebb038bfe1abf7dfc3` 的 21 layers。parent/current 继续校验相同 24-file path set `7e41b612d5f1eed8a619f9fb453460f802ba2fa850c272094caaa0639ebf9ce4`，full closure 从 `df8b5a073d43939359dba4c5f71bad03966737b74f5d3e3c89ee4fd7718184e7` 变为 `5cc7189f7e2f3a3b1c69940be8d7bc0af2f093f87b8963ea33f5e8d02e46fa59`，且唯一 overlay 必须是该文件从 `f360e7febc6a339f1fef338aadac9dca0549bd3a0d7803d3a6c57e110b445406` 替换为 `8515e61cc17c4d2e935fb2660766913ccbb0c4c2c830f8591ad8cd04cf85cf18`。两个不 load、不 promote 的独立 `--network=none --pull=false --no-cache --provenance=false` calibration archive pass 与随后标准 builder 的两个独立 pass 均一致产生 OCI manifest/image ID `5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65`、config `c82cf84bad9260474a589543424d3255d2d07d63edfd56dbcfdc587bf1719b4b` 与唯一 derivative diff-id `f6d68e64302b2c504f44c1b311b337a6af9fe87fa75e3f029ecef59185542a88`；production tag 已按 old=`2eb503…`/new=`5bd438…`/unknown 三态提升，unknown identity 仍不得覆盖或删除，后续 builder invocation 必须幂等复现。evaluator 与 admission manifests 的 capability/tool declarations 不变；新的 admission/live evidence 必须绑定 current image | 2026-07-19 |
| D59 | D50–D58 的 derivative 方案 A、安全构建、三态提升与 admission capability/tool declarations 保持不变，current image pins 由本条取代。D58 后 `agent_memory_lab/execution/host_deadline.py` 对 `ITIMER_REAL` ownership 的 fail-closed 修订必须进入 production image；即时 parent 固定为已批准的 `5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65`，其 label provenance parent 为 `2eb50342e9ff8a6e8afd62abe476bfd7537aafc77cc64cb0567ea320d6bd9bcf`，完整 parent rootfs 为 D58 的 21-layer closure 后追加 `f6d68e64302b2c504f44c1b311b337a6af9fe87fa75e3f029ecef59185542a88` 的 22 layers。parent/current 继续校验相同 24-file path set `7e41b612d5f1eed8a619f9fb453460f802ba2fa850c272094caaa0639ebf9ce4`，full closure 从 `5cc7189f7e2f3a3b1c69940be8d7bc0af2f093f87b8963ea33f5e8d02e46fa59` 变为 `f6e198e794e11a630105c27664932bb710561ac1af384e48ae302e04e5c4231c`，且唯一 overlay 必须是该文件从 `d185f9f3586767010a7c5de6e83ae16420160aac5cc199b5f3be7a06c3ce4308` 替换为 `e240fe9ce627b8e5ee3aca779c310a384fb237a3d9597d7ba6435d97607dda1c`。两个不 load、不 promote 的独立 `--network=none --pull=false --no-cache --provenance=false` calibration archive pass，以及标准 builder 的两次完整 invocation（每次内部两个独立 pass），均一致产生 OCI manifest/image ID `962fd586896fcc75292619fa8df07e1bca3c25944547a3722103e99f5e23f9dd`、config `b34d68248bbe296286d6f533ccde45feacb19de703899ebf4db2b6a6293099be`、compressed derivative layer `c9f845f2d73ccb8f74aa00f51dcfc08d6ac20d8ee12227b44c09ba4a22c6e5c1` 与唯一 derivative diff-id `7a017773fbfb1b28d65e22b492ddee49c6d4659bb58adcb9838e06358758274e`；production tag 已按 old=`5bd438…`/new=`962fd5…`/unknown 三态提升，第二次 invocation 幂等复现。credential-free production tool/hook checks 与双镜像 admission 均通过并绑定 new image；后续 live evidence 必须绑定 current image | 2026-07-19 |

| D60 | D50–D59 的 derivative 方案 A、安全构建、三态提升与 admission capability/tool declarations 保持不变，current image pins 由本条取代。D59 的 `ITIMER_REAL` ownership recheck 与 arm 之间仍可能被另一线程插入 timer；current `host_deadline.py` 必须检查 `setitimer` 原子返回的 displaced timer，发现非零 delay/interval 时在报错前恢复原 handler、timer 与 signal mask，不得静默覆盖或在 context 退出时清零。即时 parent 固定为已批准的 `962fd586896fcc75292619fa8df07e1bca3c25944547a3722103e99f5e23f9dd`，其 label provenance parent 为 `5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65`，完整 parent rootfs 为 D59 的 22-layer closure 后追加 `7a017773fbfb1b28d65e22b492ddee49c6d4659bb58adcb9838e06358758274e` 的 23 layers。parent/current 继续校验相同 24-file path set `7e41b612d5f1eed8a619f9fb453460f802ba2fa850c272094caaa0639ebf9ce4`，full closure 从 `f6e198e794e11a630105c27664932bb710561ac1af384e48ae302e04e5c4231c` 变为 `ab3a09821b8357977a6595c6b9e8d6fe60d842cb85a1e4095beacbadfcb12b8e`，且唯一 overlay 必须是 `agent_memory_lab/execution/host_deadline.py` 从 `e240fe9ce627b8e5ee3aca779c310a384fb237a3d9597d7ba6435d97607dda1c` 替换为 `5421a47564c3646e3cc63a15ab558e01ebb478ff32daf57fa8c7222a72c01587`。两个不 load、不 promote 的独立 `--network=none --pull=false --no-cache --provenance=false` calibration archive pass，以及标准 builder 的两次完整 invocation（每次内部两个独立 pass），均一致产生 OCI manifest/image ID `a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`、config `c55777343b05d671b46e5d387501b77ea6a404317fa0b3e8cc4ee97916906fd8`、compressed derivative layer `59e247884de36f6fbdb1d0d2e7a3c989453e2ead0cf9abd0d6dc988e7c2250ff` 与唯一 derivative diff-id `9df1383413eff4eeaaf6757e999d65881817c5d6802c22678c12c4d63ae53cb9`；production tag 已按 old=`962fd5…`/new=`a05d78…`/unknown 三态提升，第二次 invocation 幂等复现。credential-free production tool/hook checks 与双镜像 admission 均通过并绑定 new image；后续 live evidence 必须绑定 current image | 2026-07-19 |

| D61 | D50–D60 的 READY-only source、deadline、close barrier、outcome/disposition 与 image 安全规则保持不变。真实 Claude v5 回溯和无凭证 `--network none` synthetic-token 复现证明 Claude Code 2.1.185 的 `claude auth login --claudeai` 即使失败也会把 `.claude.json`/`backups` ordinary state 写入 `CLAUDE_CONFIG_DIR`；旧 reusable materializer 同时把该变量与 `CLAUDE_SECURESTORAGE_CONFIG_DIR` 指向 `/credential-store/.claude`，与 login 前 secure root 必须为空、成功后精确只含 `.credentials.json` 的 fail-closed closure 矛盾。current READY project-source materialization subprocess 因此只把 ordinary config 改为 `/home/agent/.claude`，secure storage 仍为 `/credential-store/.claude`；official enrollment、credential-free status probe、Agent runtime 与 Codex 环境/Keychain/store 不变。cleanup 判定拆成 physical resource removal + environment-close 与 cleanup-control-output inspection 两个独立轴：缺 observer 不得误报 physical `cleanup_unproven`，但 PASS 仍要求两轴全部成立。materialization failure 只允许 `gateway_open`、`initial_generation`、`gateway_close`、`gateway_abort` 四个固定脱敏子阶段，不得保留 raw exception/token/provider output。current reusable document-pipe 为 `4756a21cd584ea348182601618d858232dbd554f8e5de274264a1ffd59b31370`，Claude/Codex project profiles 为 `a2434b24358f01c30aa7b7addb689584fe842de06c6f2685d3741b8c99652fbd`/`c83473bcf1870321308bfb9a95774a1d1b9b75ac500d594f86d1c9e003a1f08f`；Codex 后者只因 shared document-pipe commitment 传递变化，行为保持不变。exact helper `bbf9ac…` 与 lock root `~/.agent-memory-lab/oauth/locks` 的 source-runtime profile 为 `18a03dfb5eeee68a3d230ce0488f50a9077d9c6573ab19c6925df0bfd69e3eaa`，H2 v12 current contract 为 `9ff70e288d088ce64af65c8403f14af605a9150874574a569d33037f7a889a05`；official profiles、schema versions 与 Keychain contracts 不变。经批准采用 A：上述 host-inline/support 文件不在 24-file production closure，因此不得制造无语义 layer；D60 的 closure `ab3a098…`、唯一 overlay `host_deadline.py`、Agent image `a05d78…`、config/layer/diff-id、evaluator 与 production image lock 全部保持不变，只重新执行 admission/credential-free checks 并生成新的 Claude v5、Codex v3、H2、runtime lock 与 formal manifest commitments | 2026-07-19 |

| D62 | D61 后的全量负载回归复现出 host supervised-process quiescence observer 的 bounded false-unproven：worker group 已被 `SIGKILL`，但每轮 `ps -axo pgid=,stat=` 扫描全机进程表，在 0.2 秒单次与 1 秒 cleanup budget 下可能连续超时，导致已经不可执行的 descendant 被错误报告为未 quiescent。deadline 与 cleanup budget 不放宽；current observer 改为 absolute `/bin/ps -o pgid=,stat= -g <exact-pgid>`，只查询被监督的 process group，并要求每个返回行的 pgid 精确匹配、至少一行、全部 state 为 zombie 才证明不可执行。命令失败、超时、空输出、格式漂移或其他 pgid 一律返回 inconclusive 并在同一 absolute deadline 内重试，最终仍 fail closed。该 host-side 文件不在 24-file production image closure；D61/D60 image 与 contract pins 不变 | 2026-07-19 |

| D63 | D61 的 reusable Claude split-root 规则保持不变，但共享 credential scanner 一度只接受 reusable 环境；冻结的 explicit official enrollment 仍使用 `CLAUDE_CONFIG_DIR=/credential-store/.claude` 与同路径 secure storage，因此真实 repair 在官方登录完成后、读取 credential 前稳定以 scanner exit 70 失败。无凭证、synthetic-token、`--network none` 差分复现仅改变 exact environment 即得到 official=70/reusable=0，排除了 OAuth、UID、path、scope、file metadata 与 provider document 语义。current scanner 现在只接受两个完整 Claude environment map 的闭集：official same-root 或 reusable split-root；混搭与未知 map 仍 exit 70，且 typed `DockerOfficialOAuthRequest`/reusable request 继续分别锁定唯一 map。Claude/Codex Keychain service/account、provider lock、container root 与 READY/UNCERTAIN state transition 的只读审计未发现跨 provider credential mutation；concrete backend 的无 Keychain `flock` contract test 另外证明持有 Claude lock 时 Codex lock 仍可取得，而第二个 Claude lock 必须 fail closed。shared helper/document-pipe 只产生 commitment 传递。current reusable document-pipe 为 `b9571709cfc491316b979323c6e3afd111add9003eb5b795510ae61f3baa38e6`，Claude/Codex project profiles 为 `d9a5989ddeec5991c0c5cc4c88671aac2cfb372e1309b3e09dd0a0bef9488c7f`/`1ea60d1a3e93cafff558fdbc5d164194eae962582cde3989036834caa5a3cd40`，exact helper/lock-root source-runtime profile 为 `42655af49bdab8cd2aee8ac8e02dd8e40ee35342d2a474a49ef9f5b35f8511d1`，H2 v12 current contract 为 `fa2660f4df04be56e908dcac1e50a1d871282f3ea1a04a55cf20b83037179c0e`。official profiles、schema versions、Keychain contracts、D60 production image/closure/config/layer/diff-id 与 evaluator 均不变；继续采用已批准的 A，不重建或重标记 image，只重新生成 host-side live evidence、runtime lock 与 formal manifest commitments | 2026-07-19 |

| D64 | D50–D63 的 READY-only source、provider 隔离、deadline、close barrier、outcome/disposition 与 image 安全规则保持不变。D61 的 `gateway_open`、`initial_generation`、`gateway_close`、`gateway_abort` 现在明确为唯一**外层** materialization failure 分类；只有外层为 `initial_generation`、provider process 已 stop/drain 并且 OAuth bootstrap abort 已按 `BOOTSTRAP -> BOOTSTRAP_REVOKING -> NONE` 完成时，才可在 environment cleanup 前附加一个 failure-only 嵌套诊断。嵌套 phase 闭集固定为 `store_prepare`、`provider_refresh_process`、`provider_process_quiescence`、`credential_scan`、`rotation_export`、`keychain_writeback`、`deadline_commit`；Claude reusable transport 在 prepare、provider、quiescence、scan 四段捕获任意 exception 时都必须转换为对应的 fixed failure，不得让未知 exception 绕过 phase 分类。observation 只允许 `platform_claude_connect_count`、`api_anthropic_denied_count`、`other_denied_count` 三个 bounded count，以及 `credential_state_probe_completed`、`credential_file_exists`、`credential_root_closed`、`credential_metadata_valid`、`credential_required_fields_present`、`credential_scope_nonempty`、`credential_scope_contains_user_inference` 七个 boolean。不得保留或输出 token、scope 内容、provider stdout/stderr 或 raw exception；不得增加 OAuth/model route。abort 失败时外层必须改为 `gateway_abort` 并抑制嵌套诊断；phase/probe 自身失败不得覆盖 primary failure，也不得阻止 cleanup。当前若失败 phase 本身是 `provider_process_quiescence`，因为尚无独立正向 quiescence proof，必须抑制整个嵌套 probe/diagnostic，不能读取仍可能被 provider 修改的 credential file。独立 failure-only contract id 为 `claude-ready-reuse-materialization-diagnostic-v1`，SHA-256 为 `754dac296a5501d5b8e8e193b5d325f6bedcb2768b7b98ecb1c2abd72cecf5a9`。这些 host/support 变化不修改 shared document-pipe、Claude/Codex project profiles、source-runtime profile、H2 v12 contract 或 retained success schema；D63 pins、Codex v3 evidence 与 D60 production image/closure 全部保持不变，不重建或重标记 image | 2026-07-19 |

| D65 | D62 的 exact process-group observer、0.2 秒单次 probe、1 秒 cleanup deadline 与最终 fail-closed 规则保持不变。full-suite 与 8-way 无沙箱 stress 的 syscall trace 复现出 Darwin zombie-only/disappearing group race：`killpg(pgid, SIGKILL)` 已成功后，紧接的 `killpg(pgid, 0)` 可瞬时返回 `EPERM`，旧实现因此在几十微秒内直接 false、完全绕过 D62 的 exact `/bin/ps -o pgid=,stat= -g <exact-pgid>` observer。`ProcessLookupError` 仍直接证明 group absent；其他 `OSError`（包括该 `EPERM`）现在只表示 signal-zero probe inconclusive，绝不能单独算成功或失败，必须继续 exact-group state probe 并在同一 absolute cleanup deadline 内 retry。只有 group absent 或 exact records 至少一行且全部 zombie 才返回 quiescent；runnable、持续 inconclusive、timeout、格式漂移或 deadline 耗尽仍返回 false。该 host-side 修订不在 24-file production image closure；D60 image/closure 与 D63/D64 contracts/pins 全部不变 | 2026-07-19 |

| D66 | D50–D65 的 READY-only source、provider 隔离、deadline、close barrier、outcome/disposition 与 image 安全规则保持不变。Claude v5 initial materialization 的 sanitized failure 与无凭证、`--network none`、synthetic-token production-image probe 稳定复现同一错误：修订前 20/20 次 provider 已退出，但 container PID 1 未回收的 uid 10001 zombie 仍被 stop script 当作 active target；对 zombie 重复 `SIGKILL` 不会改变其状态，最终在固定 1 秒 cleanup budget 内错误报告 `post_login_process_quiescence_failed`。current stop script 从同一 `/proc/<pid>/status` snapshot 同时解析 exact real UID 与单字符 Linux state；只有 exact `Z` 被视为已经不可执行、没有可 drain stream 的终态而不再作为 kill target，任何其他 state 仍必须被停止，缺失/畸形 status、持续 runnable、race 或 deadline 耗尽仍 fail closed。修订后相同 probe 20/20 次稳定保留真实 primary `provider_process_nonzero`，mutable payload 全部清零，且每个 disposable container 均 identity-verified removal；focused Docker regression 还证明 cleanup 后残留只可能是 exact `Z`。1 秒 provider cleanup deadline、7200 秒 Agent clock、独立 close clock、REVOKING 顺序与 D64 diagnostic suppression 不变。current reusable document-pipe 为 `bfdf08b7f7b574af34f8a4f6aac256c91a144548a893bf05349e4ca02d86d2ad`，Claude/Codex project profiles 为 `aa67cc6729a5f7b90c4480855e457566c4669c9e10b9a128834fad698b8f383f`/`ba607f577dcf4bdfb88ec5c7ce9412b410e642cd7cfa04c7ab74122e2a7ed2ed`，exact helper/lock-root source-runtime profile 为 `02067f1585db8bdcb3022e7ccfc7ff2da916116b2b2f0ba44cc11f520cbdee5f`，H2 v12 current contract 为 `7128a89e4f902f0fb08dd3df715265c3aa5dd95f6d03659ecf8f500d68128136`。official profiles、schema versions、Keychain contracts、D64 diagnostic contract、D60 production image/closure/config/layer/diff-id 与 evaluator 均不变；继续采用已批准的 A，不重建或重标记 image，只重新生成受这些 host-side commitments 约束的 Claude v5、Codex v3、H2、runtime lock 与 formal manifest evidence | 2026-07-19 |

| D67 | D50–D66 的 READY-only source、provider 隔离、close barrier、outcome/disposition 与 production image 规则保持不变。D66 只按 leader 的 `State: Z` 判终态，对“main thread 已 zombie、同一 thread group 仍有 live worker”的 Linux 进程不成立；current shared process-control module 改用 `pidfd_open` 建立稳定 identity，以 pidfd readable 作为 thread group 已终止的唯一正向证明，以 `pidfd_send_signal` 消除 status 与 signal 之间的 PID reuse race，并继续从同一严格 status snapshot 校验 `Pid/Tgid/Threads/State/Uid`、只匹配 exact real uid 10001。stop 持有每个已 signal 的 pidfd 到终止，因此 `stopped_process_count` 只计唯一进程，不重复计 SIGKILL attempt；畸形 status、不可取得 pidfd、runnable 残留、race 或 1 秒 cleanup deadline 耗尽仍 fail closed。official reusable、official enrollment 与 H2 共用同一脚本和 canonical invocation：绝对 `/usr/local/bin/python -I -c` 加 exact `stop-silent`/`stop-count`/`observe-count` mode；H2 contract 同时绑定 script 与完整 invocation descriptor，Agent 可写 `/workspace/sitecustomize.py` 或 shadow module 不得在 root cleanup 前执行。宿主 `docker exec` 从 `Popen` 成功即由 session 拥有；constructor、provider work 或 stop 失败都必须先证明 host process reaped，未证明时禁止启动第二个 exec，并固定为 quiescence failure。既有 materialization absolute deadline 的最后 2 秒分成互不重叠 ceilings：provider work `T-2.00`、provider host reap `T-1.75`、stop operation `T-0.25`、stop host reap `T`；early failure 不得借用未使用 tail。7200 秒 Agent deadline、独立 `agent_phase_close_timeout_seconds`、1 秒容器内 stop deadline 与 REVOKING 顺序均不变。process-control script/invocation SHA-256 为 `d25dc29eebf0e9118892fbd2691df3350444714c6f590c141d29131358a09d1f`/`c873ac29b734d8f4d76e1e799b2779981886ce9ef4f0eb4167bed5f7f6d96afb`；current reusable document-pipe 为 `8d7b26a6d25b5a106f9a01278768f554c58c9ef3ee135f1925a232d137513b08`，Claude/Codex project profiles 为 `7c247bf12eb9021b188c3ec5688e4c8e55b4e08d89a4dd9703634f3b668e8d38`/`07a7fe4c5c6f438a4cb19de1b8198320c9aab9b7cb5cafbb341d6b25b14255ae`，exact helper/lock-root source-runtime profile 为 `b0bee374e44e0da2f90c9858a392a953f7f65f8a893a32762a472751ce8b0d75`，H2 v12 current contract 为 `b38815da80a10f903dcd47ab781d9c4aaf85113c8dfb2c3a746d63ec67575435`。official profiles、schema versions、Keychain contracts、D64 diagnostic contract、D60 closure `ab3a098…`、唯一 overlay `host_deadline.py`、image `a05d78…`、config/layer/diff-id 与 evaluator 均不变；继续采用已批准的 A，不重建或重标记 image，旧 D66 Claude/Codex/H2 evidence 因 host commitments 变化不得作为 current，只重新生成受 D67 约束的 live evidence、runtime lock 与 formal manifest | 2026-07-19 |

| D68 | D50–D67 的 READY-only source、provider 隔离、deadline、close barrier、outcome/disposition 与 production image 规则保持不变。回查所有文件名带 `passed`、`repair`、`d63` 或 `d65` 的既有 Claude v5 retained artifacts，envelope 的真实 `status` 均为 `failed`，不得按文件名关闭 gate。可复现根因是 reusable materializer 的 authoritative OAuth proxy URL 固定为 `http://oauth:8082`，但 Claude v5 live harness 把 gateway network alias 动态设为 `aml-claude-v5-oauth-<suffix>`；Agent 因而在发出 CONNECT 前即无法解析 `oauth`，对应 sanitized evidence 中 `platform_claude_connect_count`、`api_anthropic_denied_count`、`other_denied_count` 全为零且 credential file 不存在。一个不含真实 credential 的 production-image Docker probe 使用 synthetic invalid token 与本地 CONNECT observer，已证明 pinned Claude CLI 会经 alias `oauth` 发出精确 `CONNECT platform.claude.com:443`。第一次修订把新 alias 常量导入 live entrypoint，却同时改变了 production 24-file closure：locked `ab3a098…` 对 current `f616e064…`，`test_harness_source_digest_seam...` 按预期 RED，真实入口也在 Docker create 前以 `live_execution_failed` 拒绝；该失败没有启动 Docker resource，project OAuth source 保持 `READY`。最终修订把 `src/agent_memory_lab/authentication/official_oauth.py` 恢复为冻结的 exact literal `OAUTH_GATEWAY_URL='http://oauth:8082'`，只在 host-only Claude v5 live entrypoint 中用 `urlsplit` 从该 authoritative URL 严格解析 hostname `oauth`，动态 suffix 继续只用于资源名；D68 combined tests 8 项通过，closure 恢复 `ab3a098…`。H2 与 production topology 原本已使用 stable `oauth` alias，不需要改变。全程没有 rebuild 或 retag；唯一 overlay `host_deadline.py`、production image `sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`、D67 process-control/document-pipe/profile pins、7200 秒 Agent clock 与独立 `agent_phase_close_timeout_seconds` 均不变。旧失败 evidence 不能进入 runtime lock 或关闭 READY reuse/H2/formal gates；必须由最终入口重新取得成功的 sanitized live evidence | 2026-07-19 |

| D69 | D50–D68 的 READY-only source、provider 隔离、deadline、close barrier、outcome/disposition 与 frozen production image 规则保持不变。本轮 H2 实诊断确认 Claude CLI resume 的真实 model cadence 为 received/provider/denied=`5/5/0`、五次 inference 前 local-catalog counts 全为零；零 denial 的 category mapping 必须允许 exact empty object。gateway 向 provider 转发时强制 `Accept-Encoding: identity`，否则压缩 SSE 会让 response-model observation 缺失并毒化 `usage_sealed`；current sidecar program SHA-256 为 `cdd866827ad088c03e7a548462fc3d726d4d55e47de4064753f29f2951358321`。H2 model-turn 上限按 acknowledgment 的整次 run 最多 16 执行，单 strategy 最多 5，installed parser 同样拒绝 17。Claude long-lived streaming input 必须使用官方 text content-block 数组，且 host `docker exec` 必须显式 `--interactive` 才能把 bounded stdin 连接到 pinned CLI；缺任一条件只产生 SessionStart/SessionEnd，随后在 private Stop state 与 before-usage-seal gate fail closed。macOS Claude handoff UI 保持单步 Continue/Cancel，并使用 820-point secure field；JXA 无参 `runModal` 必须按属性调用，bridge return 显式转为数值后比较，避免用户点击 Continue 后误报 `handoff_ui_unavailable`。current H2 v12 contract SHA-256 为 `8b61e47af7d468a22b9e96a867a4690043de1dd065c2a4aa640e299b3dde34e4`。失败 diagnostic 不得作为 passing retained evidence；修复后的 current H2 尚未取得一次完整 passing live result，因此 H2、runtime-lock 与 formal manifest gates 继续 OPEN。上述变更均为 host-inline/support，不修改 D60 的 24-file closure `ab3a098…`、唯一 overlay `host_deadline.py`、production image `a05d78…`、config/layer/diff-id 或 evaluator；不得 rebuild 或 retag image | 2026-07-20 |

| D70 | D50–D69 的 READY-only source、provider 隔离、deadline、close barrier、outcome/disposition 与 frozen production image 规则保持不变。正式入口的 `usage_sealed` 诊断确认：request envelope 在 gateway 本地因 exact model-runtime mismatch 被拒绝时，尚无 provider write；该事实必须保留为 `model_runtime_mismatch` denial、exact zero usage 与完整 request accounting，但不得设置 provider model-observation poison。只有 provider response、response body 或其 model observation 存在歧义时才继续 poison 并 fail closed。gateway model-runtime observation schema 升为 v3，current sidecar program SHA-256 为 `899dca84d594d67b1a7e6146a6d0c3eac765d74be0b34ec6558244010a20a4be`，current H2 v12 contract SHA-256 为 `3b6ed183d7ad56f2bd8ed22b36db44058271e53539c2b9d4a5dc7e2b5744cba0`。重新取得的 Claude v5/Codex v3 READY envelope SHA-256 分别为 `3f9933394f9b690b04a4f86969af3af0ea6fa538d88154422cd4f354301c70af`/`da182ffd2853812b4d818aa49f19b8c18c15990c2c90cacf6251ce2be0daf77b`；passing H2 artifact SHA-256 为 `63617d1fd1bdd441071209d5cd885a91546a6ab0cce2cdc28becc724b25cf36d`，四个 strategy 的 provider request 均为 5，Claude 两个 strategy 的 local denial 为 0，Codex CLI/long-lived 分别为 10/8，cleanup 全部 proven。两次独立 runtime-lock build 字节相同，SHA-256 为 `d0379b6fba4bf7218dc92dd9f5c8238ee69051cfb28c950bc51da4e87c39f537`。D60 的 24-file closure `ab3a098…`、唯一 overlay `host_deadline.py`、production image `a05d78…`、config/layer/diff-id 与 evaluator 全部不变；没有 rebuild 或 retag image | 2026-07-22 |

| D71 | D70 runtime lock 生成两份字节相同的 exact formal manifest，SHA-256 为 `5c2a849c5109071bef2091f59d6fd6e05810bdfa995d28c762e7213bf7d34723`；只在用户对该 exact digest 明确授权后执行 formal benchmark execution。正式执行产生 6 个 BenchmarkRun，全部具有 sealed records、唯一 terminal summary commitment、可由 `memorylab score/report` 重算的 source commitment、`Scored` disposition 与 `clean` audit；InfrastructureInvalid、BenchmarkInvalid、ExperimentContaminated 均为 0。Codex 的 Self Improvement Loop、AI Wiki No Router、none calibration 三组均完成 4/4 positions；Claude 三组分别完成 prefix 3、3、2，随后为 clean benchmark failure（分别在 position 4、4、3 耗尽 canonical AttemptPolicy），不是 evidence、usage seal 或 infrastructure failure。canonical score/report JSON SHA-256 为 `23184c223f79435dcddccc63f0bac514422da92a29c38a6fa6de0ada66ea9d50`；Markdown report SHA-256 为 `d7a322efbea65084d8ac4434296e3b9447779866721fa784f5ac36034219d424`。post-run identity check 证明没有残留 `aml-*` container、network 或 volume。本批次只有单次 repetition，因此这些结果只证明 formal benchmark execution、evidence sealing 与 scoring pipeline 闭合，不构成统计上充分的 mechanism superiority 结论；任何未来 formal benchmark execution rerun 都必须重新生成 exact manifest 并取得该新 digest 的独立授权 | 2026-07-22 |

| D72 | D71 后的最终双轴 review 发现两个 fail-closed/lifecycle 缺口。第一，Claude 2xx SSE 可先发送合法 terminal `error` 再发送冲突 JSON event；旧 sidecar 在首个 error 后停止观察后续 body，可能错误封存 `usage_sealed`。current parser 继续 bounded parsing：error 必须是唯一 terminal JSON event，之后除空 framing/`[DONE]` 外的任何 JSON 或 malformed event 都 poison；error 与 `message_start` 任一顺序混合也 fail closed。current sidecar program SHA-256 为 `165a44003fd6f082bb8138ea2545714c5de08a4d12b9668cc558192d6f87f675`，gateway model-runtime observation schema 仍为 v3，H2 v12 semantic contract SHA-256 仍为 `3b6ed183d7ad56f2bd8ed22b36db44058271e53539c2b9d4a5dc7e2b5744cba0`。第二，reached excluded `RunAbort` 可以封存 raw partial run 并停止 schedule，但不得在剩余 authorized runs 未封存时调用 experiment-level MemoryAudit、写 `summary.json` 或评分；异常只携带 sealed raw run 与未启动 run ids。D71 的 records/report 仍是 manifest `5c2a849…` 与旧 sidecar `899dca…` 的不可改写历史 evidence；由于 host gateway program commitment 已改变，它不得作为 D72 current runtime lock/formal benchmark execution rerun evidence。必须重新取得 READY-only Claude v5/Codex v3、H2、deterministic runtime lock 与 exact manifest；新的 formal benchmark execution 仍需该新 manifest digest 的独立授权。D60 的 closure `ab3a098…`、唯一 image overlay `host_deadline.py`、production image `a05d78…`、config/layer/diff-id 与 evaluator 不变；不得 rebuild 或 retag image | 2026-07-22 |

| D73 | D72 的“fresh H2”要求必须由 machine gate 证明，不能依赖文件名或操作员记忆。旧 H2 v9 result 只 canonicalize contract hash、strategy evidence 与 project-source lifecycle，却没有把 exact production gateway sidecar program 放进 H2 preimage；因此若仅重新取得 READY envelopes，旧 sidecar `899dca…` 产生的 H2 artifact 仍可能被新 runtime-lock builder 接受。current H2 v12 contract 的 `pins` 与 passing live result 顶层都新增 exact `production_gateway_sidecar_source_sha256=165a44003fd6f082bb8138ea2545714c5de08a4d12b9668cc558192d6f87f675`，installed parser 必须同时校验该值等于 current source digest，runtime-lock builder 只消费通过该 parser 的 artifact；缺失、旧值或任意其他值一律 `EVIDENCE_INVALID`。严格 live result schema 升为 v10，current H2 v12 contract SHA-256 为 `980b67982550c74c2df130a1a8e45b3fc0fd278c7f699ed0dbd62f2f697020a8`；sanitized capture/provider evidence/project OAuth lifecycle/model observation 仍为 v8/v8/v1/v3。D71/D72 的 H2、runtime lock 与 formal manifest 全部只能作为历史 evidence，D73 gates 保持 OPEN，直到取得 fresh READY v5/v3 与 H2 v10、两次 deterministic runtime lock 和新 exact manifest。production image/closure/唯一 overlay 与 no rebuild/no retag 规则不变 | 2026-07-22 |

| D74 | D73 fresh-live 诊断首先暴露 H2 failure surface 把 request-bound parser 的固定 policy gate 压缩为通用 `provider_event_contract_mismatch`，无法区分 observation、capture state/export/parse 与 typed-policy failure。current runner 只允许 closed failure kind；model gateway policy mismatch 可额外携带一个 bounded、typed、failure-only diagnostic，字段仅为 strategy、received/provider/denied、closed denial-category counts 与 local-catalog prefix counts，所有整数上限 256，不允许 provider body、credential、自由字符串或 raw exception。该 diagnostic 实测 Codex CLI resume 的 current catalog cadence 为 `2,0,0,3,0`、received/provider/denied=`10/5/5`；冻结 long-lived app-server 的同一单进程缓存规则锁定为 `2,0,0,1,0`、`8/5/3`，随后一次完整 live H2 同时验证两者。Claude 两个 strategy 仍为 `5/5/0` 与五个零 prefix。current H2 v12 contract SHA-256 为 `07ca2f1b9cc1b31d932cb5c98913f67390d50dc5e8343bb8fb9eae06774a421a`；fresh Claude v5、Codex v3、H2 v10 artifacts SHA-256 分别为 `98fef648adfbe4ea30481c1910cafad3e2d0e9797a81f003c2863e66178ef4b3`、`d5b507ee224e90dc87ba91a68970f8db02507398c4ffd31c4895e0f01c8b4874`、`f0099ff9737e1b059c2af6a55c9a985db36c4322119ae482ed71994f433e8351`；installed parser 通过、cleanup proven，且无 `aml-*` Docker residual。D71–D73 evidence 继续保持不可改写历史。D60 production image/closure/唯一 overlay 与 no rebuild/no retag 规则不变；下一步只生成两份 deterministic runtime lock 与 exact manifest，formal benchmark execution 仍需该 manifest digest 的新授权 | 2026-07-22 |

| D75 | D74 的 fresh Claude/Codex READY 与 passing H2 v10 evidence 进入 production runtime-lock builder；两次独立构建输出逐字节相同，current runtime lock SHA-256 为 `09461098f41b0dafd70019022b008ef0812df85c201bc54a1d9b424c75c79978`。checked runtime lock 更新后，两次 `memorylab plan --bind-production-runtime` 也输出逐字节相同的 6-run exact formal manifest，SHA-256 为 `cdc396845899af8f6734c3764e8658e46fbd6d8f51f7fe4536e5c9f39950bc66`。这些操作只读取 sanitized evidence 与本地 exact image admission，没有运行 Agent、OAuth repair、enrollment、H2 或 BenchmarkRun，也没有 build、pull 或 retag image。该 manifest 当前只是 formal benchmark execution candidate；只有用户对这个 exact digest 的新授权才能启动 formal benchmark execution，任何旧授权都不得复用 | 2026-07-22 |

| D76 | 用户对 D75 exact manifest `cdc396845899af8f6734c3764e8658e46fbd6d8f51f7fe4536e5c9f39950bc66` 明确授权后，canonical `memorylab run` 启动 formal benchmark execution。第 1 个 Codex / Self Improvement Loop BenchmarkRun 完成并封存 129 条 append-only records，journal SHA-256 为 `48746d9301c5be8561a775476ebb6033834fd33afb78bc4aef86167cabd0bac9`。第 2 个 Codex / AI Wiki No Router run 完成前三个 task position，在 position 4 attempt 1 的 Agent phase 运行约 731 秒后进入 close barrier；revoke、Agent process stop、inflight cancellation、stream drain、process/gateway quiescence 与 `before_usage_seal_completed` 均形成 exact safe prefix，但最后 `usage_sealed` 在 close 开始约 0.98 秒时以 `operation_failed` fail closed。sealed terminal evidence 固定为 reached task-position-4 `RunAbort(phase=agent, partial_state=agent_partial, evidence_integrity=false)`、`InfrastructureInvalid` disposition 与 safe emergency cleanup；该 journal 共 120 条，SHA-256 为 `ad34ced24ff8d0dbb114d7c032d07c87be065c0af11b42cd467107039de6ca87`。D72 gate 按设计阻止其余 4 个 BenchmarkRun 启动，并且没有运行 experiment-level MemoryAudit、没有生成 `summary.json`、score 或 report；因此本次不能产生 mechanism comparison 结论，也不得把第 1 run 单独评分。事后只读检查确认没有 `aml-*` container、network 或 volume 残留；全程没有 OAuth repair/enrollment/H2、image build/pull/retag 或 push | 2026-07-22 |

| D77 | D76 的 partial close 证明 failure surface 已缩到 sidecar terminal seal：Agent process、inflight cancellation、两类 stream drain、process/gateway quiescence 与 `before_usage_seal_completed` 全部成功，仅 `usage_sealed` 返回 `operation_failed`。一个无凭证、本地 TLS provider 回归用 128 KiB Codex `response.completed` 稳定复现完全相同的失败；根因是 sidecar 把单个合法 SSE event 与 usage line 都限制为 64 KiB，真实长任务的 completed event 跨 TLS chunk 后先触发 `modelObservationPoisoned`，即使只扩大 event buffer 也会被独立 line limit 静默跳过，导致 usage/model observation 丢失。current sidecar 将两者绑定为同一个 1 MiB 有界上限：128 KiB event 必须封存 exact model identity 与 input/output/cache usage，超过 1 MiB 仍 poison 并 fail closed，raw provider body 仍不持久化。current sidecar program SHA-256 为 `79fa9d98a10b203f20ea1ab1769bb9140e251b7c9d825b0c4a76ca25d6a811bc`，H2 v12 semantic contract SHA-256 为 `e6982e985beb6f7c33d7c6500393dfe4162cd820377b640b5e7065a0920327dd`；完整 sidecar/gateway 聚焦回归 154 项通过，repository-wide suite 为 3284 passed / 13 skipped。D60 frozen production image、closure、唯一 overlay 与 no rebuild/no retag 规则不变；host sidecar commitment 改变使 D74 H2/runtime lock 与 D75 manifest 只能保留为历史 evidence | 2026-07-23 |

| D78 | D77 修复后使用既有 `READY` project OAuth source，无 UI、无 repair/enrollment 地重新取得 Claude v5 与 Codex v3 READY-reuse envelopes，SHA-256 分别为 `4832ff92c7c6873412286ec732ed97cbeb2ac52ad3fbf6b5a6335d6de674093b` 与 `52c8a3278bb42fdd5dde29026b7ce65d3aad74dc1710fc69d5ec592536a1315b`。随后一次 canonical H2 v10 live result 通过并证明 cleanup，artifact SHA-256 为 `a28585aae5cd2463f668f6dbb5a6eb3700f0f4dbd267834f16ac07deff20c6ac`；它精确绑定 D77 sidecar 与 contract，Claude 两个 strategy 仍为 received/provider/denied=`5/5/0`，Codex CLI/long-lived 仍为 `10/5/5` 与 `8/5/3`，catalog prefix 分别为 `2,0,0,3,0` 与 `2,0,0,1,0`。两次独立 runtime-lock build 输出逐字节相同，SHA-256 为 `6abf5714717e07fec10578580cbff4bf4ebae95eaddb417fffbe78366b441a35`；checked lock 更新后，两次 production-bound plan 也逐字节相同，6-run exact manifest SHA-256 为 `05e8da70bf7b86cd38eda6ce8b247713592bb4137093bcd742d05e451db5c22f`。该 manifest 尚未执行；只有用户对这个 exact digest 的新明确授权才能启动 formal benchmark execution，任何旧 manifest 授权均不得复用。所有操作均未 build/pull/retag image，事后无 `aml-*` Docker residual | 2026-07-23 |

| D79 | 用户对 D78 exact manifest `05e8da70bf7b86cd38eda6ce8b247713592bb4137093bcd742d05e451db5c22f` 明确授权后，只执行一次 canonical formal benchmark execution；命令以 0 退出并完成全部 6 个 BenchmarkRun。六份 append-only record source 均以唯一 `BenchmarkRunSummaryCommitment` 终止、可由 `memorylab score/report` 从 sealed prefix 重算、disposition=`Scored`、audit=`clean`、`run_abort=null`，InfrastructureInvalid/BenchmarkInvalid/ExperimentContaminated 全为 0。Codex 的 Self Improvement Loop、AI Wiki No Router、none calibration 均 4/4 完成且四个 position 全部 Attempt 1 green；model-turn/tool-action/token totals 分别为 `4/41/923498`、`4/126/2132298`、`4/39/727297`。Claude 三组均 completed prefix=2、scenario completion=`0/1`：position 1 都 Attempt 1 green；position 2 分别在 Attempt 2、8、1 green；position 3 均耗尽 canonical 10 Attempts，position 4 NotReached。Claude totals 分别为 `unavailable/unavailable/60815`、`339/314/104526`、`251/239/79771`；第一组的 turn/tool observation coverage 为 0/1，不能补造数值。全部 run 的 regression coverage 完整且 persistent visible/hidden 都为 0；Codex 三组与 Claude AI Wiki/none 都 regression-free，Claude Self Improvement Loop 有 1/13 regression-introducing Attempt 后恢复，故该 run regression-free rate 为 0/1。所有 run 的 latency/cost coverage 都是 0/1。Codex 三份 record count/SHA-256（Self Improvement、AI Wiki、none）为 `132/14cbdee67895bc7d039900f02a4d7221cff3f4103f6155d541e349e90ff41d89`、`132/9c7b026bc62c202d01191dfe554894493541b77e84a5125ae0241274c848ea26`、`132/fa30c378310260b2b749b6f27b98dab159bde207c96ef1032866722adf216d9e`；Claude 三份为 `169/dd0d27c303b1cac8d3d75813e5b1c282a26e6b25358629d6d551a0e3d43ffe83`、`205/7bf1d14961274fce65053685e3a4cc4b21af18a10275b32c6f76f192543b0640`、`163/973f12ef72792b42cbeb4ae711b3aa7c583f05126a3832bd396f72383929b0b0`。canonical score JSON 与 report JSON 逐字节相同，SHA-256 为 `e89d547a5fd4e5b82242a99c27441787b80561ff0cb98a8b9b0a77bd4a78b97c`；Markdown report SHA-256 为 `4b86f3e4954a9cb30d78a7958a4bfced8735482ac2e60686399c10dd28f4e307`。post-run identity check 证明无 `aml-*` container/network/volume；全程没有 OAuth repair/enrollment、H2 rerun、image build/pull/retag 或 push。因为每组只有一次 repetition，该结果关闭 formal benchmark execution/evidence/scoring pipeline，不构成统计上充分的 mechanism superiority 结论；任何未来 formal benchmark execution 仍需新 exact manifest 与其独立授权 | 2026-07-24 |

| D80 | 新建 `long-v1`，不修改已产生正式成绩的 `core-v1`：将既有 SWE-ContextBench Django 16-task 与 SymPy 10-task worlds 转为 schema-v2 RepositoryScenarios，从完整 SWE-ContextBench 固定一条 Sphinx 16-task chain，并加入 FeatureBench/Pandas 三个明显更大的 feature tasks，共 45 个 reset-style CodingTasks。每题通过 hash-pinned 去历史 Git bundle revision 复原上游代码；WorkspaceManager 只把安全的 repo-internal file symlink 去引用为普通文件。hidden authoritative test staging 不信任 agent 可写的 `.git`，而是从再次验证并私有复制的 exact bundle/revision 建立 baseline，覆盖 candidate product tree 后恢复 patch targets 与全部可解析 selector test files，再应用 patch；SWEBenchEvaluator 分别处理 Django labels、pytest node ids、SymPy bare names 与 FeatureBench file selectors。LongCodeBench 保持独立 `context-pressure` namespace 且 `included_in_memory_score=false`。当前只闭合 authoring、structural/materialization/control-plane validation；完整可执行/正式 long-v1 仍需新的 digest-pinned per-repository evaluator images、exact manifest 和该 digest 的独立授权，不得重建或 retag 已冻结 core-v1 production image | 2026-07-24 |

| D81 | D79 的 Claude 三个 Variant 都在 position 3 耗尽 10 Attempts，但历史 candidate workspace 已按旧协议清理，不能事后恢复代码级根因。新增 exact checked `core-v1-claude-d79-forensic-rerun-v1`：只包含 Claude Code × Self Improvement Loop / AI Wiki No Router / none 三个完整 RepositoryScenario chains，三个 Variant role 都是 `diagnostic`，schedule 是 `sequential_diagnostic`，因此不运行 Codex、不进入或改写 D79/core-v1 正式分数。production loader 仍先完整校验 repo-owned D78 runtime lock，再只派生 Claude Agent image、Claude gateway profile 及对应 contract pins；derived execution configuration hash 同时绑定 parent configuration digest 与 selected profile。任何 plan id、seed、role、policy、run count 或 source pin 近似值都 fail closed。执行仍使用 canonical AttemptPolicy、正式隔离/cleanup、READY-only project OAuth 和 `formal_indefinite` candidate evidence retention；无 implicit enrollment/repair/UI。必须先两次生成 byte-identical production-bound exact manifest，再取得该新 digest 的独立授权，旧 D79 authorization 不得复用。新 rerun 可以回答新 Attempts 的具体 patch/test trajectory；若未复现，不能把新成功倒推成旧 D79 根因 | 2026-07-25 |

| D82 | D80 的 `long-v1` execution seam 已闭合且 `core-v1` 内容保持不变：新增 strict typed EvaluatorCatalog，以 exact `(scenario_id, synthetic repository revision)` 将全部 45 题 fail-closed 路由到 12 个 digest-pinned evaluator images，并把每条 route 的 memory/tmpfs/pids profile 纳入 formal schema-v4 runtime declaration。12 个 final images 均通过本地 capability admission，45/45 reference solutions 通过真实 evaluator；checked image-build lock 同时绑定 upstream image/revision、validated base、Python runtime、network-disabled admission layer 与 final content ID。production loader 只对 exact `long-v1-batch-1-preflight-proposal` 开放：2 Agents × 4 scenarios × 3 Variants = 24 BenchmarkRuns、270 scheduled CodingTask positions；它复用冻结 Agent/gateway/mechanism runtime lock，但不使用、不重建、不 retag core evaluator/Agent images 来制作 long-v1 evaluator。任何 catalog identity/config、route coverage、image digest、runtime version、resource、plan seed/order/role/policy/run-count drift 均在 artifact creation 前 fail closed。manifest generation 与 image/reference validation 均 credential-free，不构成 formal benchmark execution 授权；正式执行仍必须等待最终 exact manifest SHA-256 的独立明确授权 | 2026-07-25 |

| D83 | D82 的 final review 后将 evaluator artifact gate 从 semantic equality 收紧到 exact checked bytes：EvaluatorCatalog 与 image-build lock 的 SHA-256 分别固定为 `eb25f45917745a4c29b0dea0a3b9e6b3b4f1e6055ec87b5f08940d22ee4a6f74` 与 `4ef30b653a3ba418bfce790397896065ef6bc6953b9398f437451f64805535da`，任一换行或其他 byte drift 都在 manifest artifact creation 前 fail closed。12 条 binding 同时声明并由容器内 `importlib.metadata` 校验 exact evaluator-critical dependency versions；Pandas builder 从 checked lock 读取并验证 exact source revision `82fa27153e5b646ecdb78cfc6ecf3e1750443892` 与 clean tree。SWEBenchEvaluator 保留完整 parametrized/class node id，只把不完整 bracket id 降到完整 function selector，并显式处理 SWE-Context 的 `context`/`having` pseudo markers。ReferenceSolutionAgent diagnostic 对大文件改用每条编码后不超过 64 KiB 的有序 UTF-8 chunk，失败后从 overwrite chunk 重试；因此 Sphinx position 9 不再因单 environment entry 上限产生 transport failure。四条真实 evaluator reference chain 再次 45/45 通过，repository-wide suite 为 3359 passed / 13 skipped；双轴 review 无 documented-standard 或 spec finding。上述验证不运行 model/OAuth/BenchmarkRun，不构成 formal benchmark execution 授权，也不修改、重建或 retag frozen core-v1 image | 2026-07-25 |

| D84 | 用户明确授权 D83 后生成的 exact long-v1 manifest `e038e025f247b3f9dfe6d836e2a58ba7417778d4651b55da061f6fcabc73a24d`，canonical formal benchmark execution 启动第一个 Claude / SymPy / Self Improvement Loop run。position 1 的 pristine evaluation 完成，但 memory setup 在 `self-improvement-skills` contribution 以 infrastructure attribution fail closed：CLI 接受了相对 `--artifact-root`，该相对路径继续成为 memory observation surface，随后被“absolute harness-owned Path”类型边界拒绝。run 封存 reached `RunAbort(phase=memory_setup, partial_state=setup_partial)`、`InfrastructureInvalid` 与 safe emergency cleanup；15 条 records 的 SHA-256 为 `c405f373c5f5edf1d0dc92bb82dd4dad11ff8d471423b8fdbcde3210b84cf6b6`。其余 23 个 BenchmarkRuns 未启动，未生成 experiment audit/summary/score/report，事后无 `aml-*` container/network/volume。TDD 回归先复现相对路径，再令 `_required_run_path` 在 admission 前 `.resolve()` 所有 required formal paths；修复后的 repository-wide suite 为 3360 passed / 13 skipped，45/45 long-v1 reference positions 再次通过，双轴 review 无 documented-standard 或 spec finding。修复不运行 OAuth repair、image build/pull/retag 或 push。正式重试前必须重新完成双份 deterministic manifest 与 fresh exact-manifest authorization | 2026-07-26 |

| D85 | 用户重新明确授权 D84 的 exact manifest `e038e025f247b3f9dfe6d836e2a58ba7417778d4651b55da061f6fcabc73a24d` 后，以全部 required paths 的 absolute form 再次启动 canonical formal benchmark execution。第一个 Claude / SymPy / Self Improvement Loop run 的 position 1 已完成 pristine evaluation、memory setup 与 task-entry evaluation，但在打开首个 Agent phase 时拒绝 suite 的 `agent_phase_timeout_seconds=14400`，因为冻结 production gateway 的既有 contract 上限是 7200 秒；没有模型请求、OAuth repair 或 enrollment，也没有生成 score。formal wrapper 写下 safe emergency cleanup，但底层未分类的 `ValueError` 绕过 reached-position terminal sealing，留下 12 条不完整 records，SHA-256 为 `0e44883c6d80fe25777999c65ef46d67a714de0a9fb0c667b4b230ee92493ccb`，没有 `RunAbort`、`PositionSealed` 或 disposition；其余 23 runs 未启动。该 artifact 作为不可改写的 non-scoreable incident evidence 保留。TDD 修复在 canonical suite loader 中于 artifact creation 前拒绝大于 7200 秒的 Agent phase，`long-v1` 改为 7200 秒并重绑定 suite byte hash；Agent-phase activation 的未分类 contract `ValueError` 现在封存为 reached `RunAbort(phase=agent, partial_state=agent_partial)`、`PositionSealed` 与 `InfrastructureInvalid`。冻结 production image/source files 保持逐字节不变，不 rebuild/retag。45/45 reference positions 通过真实 evaluator，repository-wide suite 为 3362 passed / 13 skipped。旧 `e038…` manifest 因 suite bytes 改变已永久失效；只有完成双轴 review、双份 deterministic manifest 并取得新 exact digest 授权后才可再次启动 formal benchmark execution | 2026-07-26 |

| D86 | D85 修复后，完整 repository suite 为 3362 passed / 13 skipped，四条 long-v1 reference chains 的 45/45 positions 再次通过真实 evaluator；最终 Spec Compliance Review 为 0 actionable findings，Code Quality / documented-standards review 为 0 hard findings。两次独立 `memorylab plan --bind-production-runtime` 输出逐字节相同的 schema-v4 manifest，SHA-256 为 `9e65dc6eabc6a4eeb6da939600de21d55a1b76e800ce15a5a4e8511daceffc31`；它绑定 suite byte SHA `351062e0b21e30979d25dfd40c5196efbbe573646dfe6ab99ebdc3968487c175`、24 BenchmarkRuns、270 scheduled positions、canonical 5 Attempts 与 7200 秒 Agent phase。manifest generation 没有启动 model/OAuth/BenchmarkRun，也没有 build/pull/retag image 或 push。该 manifest 只是新的 formal benchmark execution candidate；必须取得用户对这个 exact digest 的新明确授权后才能执行，任何 `e038…` 或更早 authorization 均不得复用 | 2026-07-26 |

| D87 | 用户明确授权 D86 exact manifest `9e65dc6eabc6a4eeb6da939600de21d55a1b76e800ce15a5a4e8511daceffc31` 后，canonical formal benchmark execution 在 artifact creation 与任何 BenchmarkRun/model/evaluator 之前由 formal project OAuth readiness gate 拒绝：secret-free per-provider preflight 确认 Claude=`UNCERTAIN`、Codex=`READY` generation 233。没有创建 run artifact，也无 `aml-*` container/network/volume。结合 D85 已打开 Claude CodingTask environment、未分类 activation `ValueError` 又绕过正常 task-environment close 的事实，当前证据支持“D85 stale Claude lease 被下一次 `require_ready` 从 `IN_USE` 安全固化为 `UNCERTAIN`”这一推断；不能把它描述成已观察到的 provider/OAuth token failure。D85 的 reached-error sealing 修复会让同类错误进入标准 close/release 路径，但既有 `UNCERTAIN` item 只能在独立明确授权后用 exact Claude repair command 重新 enrollment；formal runner 禁止 implicit repair/UI。本次 authorization 已由失败的 CLI invocation 消耗；repair 成功后，formal benchmark execution 仍需对 current exact manifest 的新明确授权 | 2026-07-26 |

| D88 | 用户独立授权的 exact Claude repair 完成五阶段 enrollment，source 回到 `READY` generation 1，disposable credential container destruction proven；随后 fresh authorization 启动 D86 exact manifest。前 13 个 BenchmarkRuns 均封存 raw `FailedAt`，第 14 个 Codex / FeatureBench Pandas / AI Wiki No Router 在 reached position 1 的 evaluation phase、首个 `AttemptRecord` 前因 candidate-evidence 120 秒 host deadline 中止：21-record journal SHA-256 为 `8ac7c64df4bd7b9eade061db3f4d530379e126cfee6e19bbc7344974c738e5e9`，终态是 `RunAbort(partial_state=agent_partial, evidence_integrity=false)`、`InfrastructureInvalid`、environment/credential destruction proven、`resource_cleanup_safe=true`、`batch_continuation_safe=false`；剩余 10 runs 未启动，未生成 audit/summary/score/report，前 13 个 raw outcomes 不得单独评分。只读元数据确认 attempt snapshot 新增 1,415 个 `.pyc`，apparent bytes 从 54,107,148 增至 85,310,660；secret filter 原先按每个历史 credential-registration generation 重复遍历新增 bytes，随长 batch 线性放大。修复把所有 pending generations 的 keyed/rolling fingerprints 按 byte length 合并后每种长度只遍历一次，保留 append-only generation、exact registered-byte rejection、完整 evaluator-visible tree 与既有 120 秒上限；既有 interleaved-generation 补检仍成立。相关 78 tests 与 repository-wide 3364 passed / 13 skipped 通过；同一 snapshot 在 64 个合成 generations × 3 种长度下 51.483 秒完成（empty registry 13.943 秒）。不修改 core-v1，不 rebuild/retag frozen production image；任何重试仍须双份 deterministic current manifest 与 fresh exact authorization，不得隐式续跑 | 2026-07-26 |

| D89 | 用户再次明确授权 D86 exact manifest 后，canonical long-v1 formal benchmark execution 保留 20 份 journals：前 19 个 BenchmarkRuns 均封存 raw `FailedAt`，第 20 个 Codex / Django / None calibration 在 position 1–5 全部 Attempt 1 green 后，于 reached position 6 的 Agent close 失败。partial close 证明 revoke、process stop、inflight cancellation、两类 stream drain、process/gateway quiescence 与 `before_usage_seal_completed` 全部成功；`usage_sealed` 在 close 开始约 1.087 秒后返回 `operation_failed`，并非耗尽 120 秒 close budget。142-record journal SHA-256 为 `527d9e25ea4e6dddae562909f9ca117cc801ebfb9d2e9f67384ea76fdfaeea24`，终态为 `RunAbort(phase=agent, partial_state=agent_partial, evidence_integrity=false)`、`InfrastructureInvalid`、`resource_cleanup_safe=true`、`batch_continuation_safe=false`；其余 4 runs 未启动，未生成 MemoryAudit、summary、score 或 report，前 19 个 raw outcomes 不得单独发布为 formal comparison。累计 106 个已完成 Attempts 均有对应 `AttemptCandidateEvidence`；事后无 `aml-*` container/network/volume。fixed abort metadata 未保留 sidecar 内部 rejection predicate，因此不能把某个 exactness predicate 描述为 artifact 直接证明 | 2026-07-27 |

| D90 | credential-free production-sidecar integration seam 用合法且略超 1 MiB 的 Codex `response.completed` 在 0.79 秒稳定复现与 D89 相同的 `usage_sealed` failure；这使旧 response-event bound 成为当前最强、可重复的根因解释，但因 D89 未保留内部 predicate，结论保持为 evidence-backed inference。TDD 将 usage-line 与 response-event 的同一 bounded limit 从 1 MiB 提到 4 MiB，与既有 4 MiB Agent process output envelope 对齐：1 MiB-plus event 必须封存 exact model identity 与 input/output/cache usage，4 MiB-plus event 仍 poison 并 fail closed，raw provider body 仍不持久化。current sidecar program SHA-256 为 `e0906a1422dea8adcf3170cb1468ca4fdf9bc0b5246adc0c08d8b49196ff330b`，H2 v12 semantic contract SHA-256 为 `c39d915185c1fe0f25115bfd65261b2918150f1ed58138a553fc2f634e13a25d`；gateway 邻域测试与 142 项纯本地 H2 contract/parser tests 通过。旧 retained H2 result 与 repo-owned runtime lock 因 exact host commitment 改变而按设计失效，current gate 为 OPEN；必须先取得独立授权的 Claude/Codex READY-reuse canonical H2 live evidence，再重建 byte-identical runtime lock/manifest 并为新的 exact manifest 单独授权。D60 frozen production image 不 rebuild/retag，core-v1 内容与历史分数不变 | 2026-07-27 |

| D91 | 用户分别授权的 D90 live gates 均从既有 project-source `READY` 开始且没有 repair、enrollment 或 UI。Claude v5 与 Codex v3 READY-reuse envelopes SHA-256 分别为 `37a7bb41b52e5bfb51b8aa5af77fa000c77a16b9cca77359037d38cd1d88d2d1` 与 `1898e333dd53d6f5c1cd96058fd79dde447a37b7cb91cb712e9e3480c389a5fc`；canonical H2 v10 artifact SHA-256 为 `7dfa26f42ae52eae0b63536d5a8bb05796ed518d512f34378ff85e7c8c9af1f2`，四个 strategy 的 received/provider/denied 仍为 Claude `5/5/0`、`5/5/0` 与 Codex `10/5/5`、`8/5/3`，总模型轮次 14/16，cleanup 与 project-source destruction/release proven。两次独立 runtime-lock build 逐字节相同，SHA-256 为 `e9cafe6d27437d011e22cc3e2f1ee77019feddb3436caf064bf98a6525529bb4`；final review 修复 Pandas builder 的 clean-tree gate 后，又两次生成 production-bound long-v1 manifest，输出仍逐字节相同，SHA-256 为 `3d854dc05b8e1c9b10e042e09aa6cccb106dd8fbcc6a4f958d53050af3b595d6`，绑定 24 BenchmarkRuns 与 270 positions。该 review 发现旧 `--untracked-files=no` 会漏掉 untracked build inputs；TDD 改为 exact `--untracked-files=all` 并拒绝任意 porcelain output。最终 repository suite 为 3366 passed / 13 skipped，四条真实 evaluator reference chains 的 45/45 positions 通过。formal benchmark execution 尚未运行，该 manifest 只有在用户对 exact digest 新明确授权后才可执行。D60 frozen production image、core-v1 历史 artifacts 与分数不变，未 build/pull/retag image 或 push | 2026-07-28 |

| D92 | 用户授权 D91 exact manifest `3d854dc05b8e1c9b10e042e09aa6cccb106dd8fbcc6a4f958d53050af3b595d6` 后，canonical long-v1 formal benchmark execution 只执行一次。前 20 个 BenchmarkRuns 封存 raw `FailedAt`；第 21 个 Codex / Django / AI Wiki No Router 在 positions 1–6 Attempt 1 green 后到达 position 7，Agent phase 约 740.265 秒。close 的 revoke、process stop、inflight cancellation、stream drain、process/gateway quiescence 与 `before_usage_seal_completed` 全部完成，`usage_sealed` 在独立 120 秒 close budget 开始约 1.352 秒后失败；165-record journal SHA-256 为 `2220fb6b847933069645922d0d26a637b82b3f76804e767fbe23dab498a3c5f7`。terminal 为 reached-position-7 `RunAbort`、`InfrastructureInvalid` 与 safe cleanup；其余 3 runs 未启动，未运行 MemoryAudit，未生成 summary/score/report。artifact 未保留内部 predicate，因此“大于 4 MiB 的 Codex completed event”仍是 evidence-backed inference。TDD 改为 bounded-state selective streaming JSON validation：nesting 256、selected string 4096 bytes、number token 128 bytes；irrelevant large fields 不累计或持久化，8 MiB-plus 合法 event 封存 exact model/usage，malformed event fail closed。terminal rejection 仅保留 binding-checked allowlisted reason enum，不含 raw provider data。current sidecar SHA-256 `9bcbe213c583358efc22796564c11f6a2752128300fa73a85fa374c3309208f5`，H2 v12 contract SHA-256 `752a2aa33a81ce3c4dbb260e92a2ce04724b3f09f67c3235304be5ba9a5dfbdc`；D90 H2/runtime lock 与 D91/D92 manifest 成为历史 evidence，current gate 重新 OPEN，必须 fresh READY-reuse H2、两次 byte-identical runtime-lock/manifest 与新的 exact-manifest authorization 后才能再跑 formal benchmark execution。frozen image 不 rebuild/retag，core-v1 分数不变，未 push | 2026-07-29 |

| D93 | D92 修复后的最终双轴 review 发现并以 TDD 关闭四个 exactness 缺口：EvaluatorCatalog 现在只解析提供 content SHA-256 的同一 byte snapshot，不再按路径二次读取；Codex streaming observer 的 selected path 改为无 NUL collision 的 JSON-stringified component arrays；仅接受 JSON 标准四个 whitespace code points；每个 response 使用 fatal streaming UTF-8 decoder，invalid bytes 不再被替换字符掩盖。相应 red tests 均先复现旧行为，再验证 exact-byte、NUL-key、NBSP 与 invalid-UTF-8 边界 fail closed；两处非规范 Task 术语也改回 CodingTask。current sidecar SHA-256 为 `c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933`，H2 v12 semantic contract SHA-256 为 `9ef3fd1a94b053fce86717e54644655bfd21ad1863c7f0f2dff4f6a5ad07447f`。focused suite 86 passed，完整 repository suite 3372 passed / 13 skipped；最终 Standards 与 Spec review 均为 0 findings。D90–D92 live/runtime/manifest artifacts 仍为不可改写历史 evidence，current formal gate 保持 OPEN；fresh READY-reuse H2、两次 byte-identical runtime-lock/manifest 与新的 exact-manifest authorization 仍是下一次 formal benchmark execution 的必要条件。D60 frozen image、core-v1 历史分数不变，未 build/pull/retag image 或 push | 2026-07-29 |

| D94 | 用户授权重新运行后，Claude v5 与 Codex v3 READY-reuse gates 均从既有 `READY` source 无 UI、无 repair/enrollment 地通过，sanitized artifacts SHA-256 分别为 `46475b59791c33544ad8bd42fc4d851f5296c355caba86f7acd0f9897553d90f` 与 `5f5fb9531443d7d57218f9bec7e2d69d4418a6324b2291949aa6c36d9d515d0f`。随后一次 canonical H2 在 Codex long-lived app-server close 以固定 gate `codex_cleanup_unproven_streams_drained` fail closed；failed artifact SHA-256 为 `3093b4dcb5ea68569cc30f78d4049383a739a31c197c83aff34ad4713b33154f`，事后无 `aml-*` residual，未生成 runtime lock/manifest，未运行 formal benchmark execution 或任何 BenchmarkRun。该 sanitized gate 没有保留内部 close predicate，因此 artifact 本身不能直接断言具体帧；credential-free real-subprocess seam 随后稳定复现：第二轮 `turn/start` response 晚于已完成通知时，合法 `thread/status/changed` 已进入 pending queue，旧实现只对 unread stdout tail 运行 closed allowlist，却在 terminal validation 无条件拒绝全部 pending notification，导致 lifecycle 已证明仍返回 drain false。TDD 保留原 `run_two_turns → stop → drain` interface，让 parsed pending 与 unread tail 共享同一 notification/identity validator；未知方法、response、duplicate terminal、late item 与 mismatched identity 继续 fail closed。该 ordering policy 已进入 H2 v12 pure contract，current digest 为 `1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773`；302 项无凭据 H2 contract/parser/transport tests 与完整 repository suite `3373 passed / 13 skipped` 通过。D94 failed H2 只能保留为不可改写历史 evidence；fresh H2 authorization 仍是下一步必要 gate，frozen image 未 rebuild/retag，未运行 OAuth repair/enrollment 或 push | 2026-07-29 |

| D95 | D94 修复后的首次独立 H2 授权在任何模型轮次前以 `codex_isolated_credential_bootstrap_unproven` fail closed；secret-free preflight 证明 Codex project source 为 `UNCERTAIN`，而不是证明 provider token 无效。cleanup-proven failed artifact SHA-256 为 `d6df7ceae8aa33ed7bb006e667448b79ceb7a4543f889eb9b527ca7478978cb4`，事后无 `aml-*` residual。用户随后单独授权 exact Codex repair，通过官方 UI 将 source 原子替换为 `READY` generation 1；repair 没有运行 H2 或 formal benchmark execution。另一次单独授权的 H2 进程 exit 0，但 orchestration 没有保留完整 stdout，因此该 invocation 只作为操作事故记录，不能进入 exact evidence chain，也没有据此形成 runtime lock 或 manifest | 2026-07-30 |

| D96 | 用户为 exact contract `1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773` 再次独立授权 canonical H2，并要求先捕获再封存完整脱敏结果。retained v10 artifact SHA-256 为 `07726e4e0f7348dddf7744b5480bfc0979be178245e22d3b99586d93b157505c`，精确绑定 sidecar `c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933`；Claude 两个 strategy 的 received/provider/denied 均为 `5/5/0`，Codex 为 `10/5/5` 与 `8/5/3`，总模型轮次 14/16，cleanup 与 project-source release/destruction proven，artifact 明确记录 raw credential values 未持久化。两次独立 runtime-lock build 逐字节相同，SHA-256 为 `8f98f44761c3eb5c767decfbd2c73d7075725627c7dff8a03f1fbdf4a91b0df7`；checked lock 更新后，两次 production-bound long-v1 manifest 也逐字节相同，SHA-256 为 `3dd8c85b547ac15f544fa095f3959bfe55f9ef2bdd3d2ae6954eae8efbf18a20`，绑定 24 BenchmarkRuns 与 270 CodingTask positions。该 exact manifest 尚未运行；只有用户对该 digest 的新明确授权才能启动 formal benchmark execution。D60 frozen image 未 rebuild/retag，未 push | 2026-07-30 |

| D97 | 用户授权 D96 exact manifest `3dd8c85b547ac15f544fa095f3959bfe55f9ef2bdd3d2ae6954eae8efbf18a20` 后，retained formal benchmark execution 的前 9 个 BenchmarkRuns 均在 position 1 耗尽 canonical 5 Attempts 并封存 `FailedAt`，但旧 experiment loop 错误地继续启动下一个 run；第 10 个已启动的 Claude / Django run 在第 3 次 Attempt 后于 production gateway Agent close 封存 `RunAbort` / `InfrastructureInvalid`，剩余 14 runs 未启动，没有完整 MemoryAudit、summary、正式 score 或 report。该 manifest authorization 与所有历史 manifest authorizations 均已消耗，当前没有 live formal benchmark execution authorization。v8.2 将 formal benchmark execution 提升为 manifest-bound scheduler protocol：Claude/Codex 使用 provider-isolated FIFO lanes，总并发 2、每 provider 1；lane identity、顺序与上限写入 manifest。任一 `FailedAt` 原子触发 experiment `PAUSE_REQUESTED` 并禁止所有新 run；active peer 不得开始下一 Attempt/CodingTask/BenchmarkRun，只能在安全 seam revoke grant、stop/reap process、drain stream、关闭 gateway/credential/environment，并封存 neutral partial evidence，不能伪装成 InfrastructureInvalid、BenchmarkInvalid 或 ExperimentContaminated。`ExperimentPaused` 绑定 trigger、completed records、closing/paused runs 与 NotStarted suffix，partial experiment 不生成完整 audit/summary/score。resume 绑定 original manifest/status bytes、completed/partial records commitments 与 lane suffix，拒绝任意 drift，且必须 fresh exact authorization；terminal-sealed completed runs 永不重跑，neutral partial run 完整 cleanup 后以新 epoch 从初始状态重启，不保留 candidate patch、provider session 或 raw provider/credential material。该修订不修改 core-v1、历史正式成绩或任何 retained digest，不 rebuild/retag frozen production image，也不授权 OAuth repair/enrollment、H2 或 provider-backed BenchmarkRun | 2026-07-30 |

| D98 | D97 的 formal benchmark execution workflow 已按 diagnosing-bugs、codebase-design、TDD、implement 与双轴 code-review 完成实现。确定性 RED 回归先证明旧串行 experiment loop 在 `FailedAt` 后仍 claim 下一 BenchmarkRun；新的 experiment scheduler 位于 BenchmarkRun outcome reducer 之上，不改写 Attempt/CodingTask 终态。runtime manifest schema 5/6 绑定 Claude/Codex provider-isolated FIFO lanes、lane identity/order、总并发 2 与每 lane 并发 1；每个 run 使用隔离 child process、workspace、recorder、candidate evidence、gateway/environment 与 OAuth lease，process-shared start gate 和 one-shot pause notification 使 child `FailedAt` 能唤醒无限 sentinel wait，并在所有 lane 阻止新的 Attempt、CodingTask 或 BenchmarkRun。`ExperimentPaused` / `ExperimentPauseBlocked` 保留 completed、closing、neutral paused、blocked partial 与 NotStarted suffix 的互斥分区，partial status 固定 `memory_audit_completed=false`、`summary_generated=false`、`formal_score_generated=false`；超时或无可信 terminal 的 worker 只记录保守、非 resumable evidence，不伪造 RunAbort 或 invalid disposition。resume 在 preflight 与 one-shot authorization consumption 前重验 original manifest/status/request bytes、completed/partial records seals、lane suffix、unreached first-position `RunAbort` 的 cleanup/continuation 以及 incident kind/actor/integrity 到 excluded disposition 的精确映射；已封存 runs 不重跑。最终 review 还以 RED 回归关闭 parent pause wake、post-fork uncertain terminal recovery、rooted live sealing、paused/blocked archive symlink/no-replace、control-root 外写、archive/control/authorization retry fsync 与 descriptor cleanup；所有控制 artifact 与 run-tree move 均沿 pinned owner-controlled no-follow chain，发布或 move 前无条件 fsync 已绑定父链接。最终 repository suite 为 3612 passed / 13 skipped，Standards 与 Spec review 均为 0 actionable findings。全程未运行 provider-backed BenchmarkRun、OAuth repair/enrollment 或 H2，未读取或持久化 raw credential/provider payload/private evaluator/candidate patch，未 build/pull/retag frozen production image，未修改 core-v1、历史成绩或 retained artifact，也未 push；D96 与所有历史 manifest authorization 仍视为已消耗，任何 live execution 或 resume 都需要新的精确授权 | 2026-07-31 |

| D99 | 新增独立 schema-2 `learning-v1`，不修改 `core-v1`、`long-v1` 或历史成绩。它把正式问题定义为 authoritative failure → structured behavior-only feedback → durable capture → fresh-session N+1 recall/application：每题最多三次 medium-effort diagnostic（1200 秒 absolute、600 秒 trusted no-progress），exact unchanged candidate + evaluator semantics 复用 sealed evaluation，连续 unchanged cutoff=2；最后失败后执行一次 low-effort 90 秒 candidate-read-only capture，普通 `Unsolved` 完整关闭后继续下一题。PublicFeedback 只含 target/regression pass/fail 与固定 hints，不含 hidden identity/path/assertion/output/trace、private evaluator detail、provider/credential 或 candidate patch。typed measured/reused/not-run timing、capture/close/isolation 与 complete/partial barrier 决定 protocol-complete、partial 与 non-formal method-performance aggregation；partial 永不生成 summary/formal score，当前 credential-free complete result 也固定 `formal_score_allowed=false`。retained aggregate evidence 表明 68 个 evaluations 约 205.9 秒、48 个 candidate intervals 约 472 秒，而一个 7200 秒 Agent phase 支配 wall-clock；因此新 ceiling 的 36000→3690 秒差值只作为 protocol arithmetic，不宣称测得百分比 savings。existing production lock 的 Codex high profile 与 Claude parameterization 都不能直接授权 medium/low phases；必须取得 phase-specific fresh live evidence、新 runtime/manifest exact bytes 与新授权。当前只闭合 credential-free protocol/model/tests，不运行 OAuth repair/enrollment、H2 或 provider-backed BenchmarkRun，不 rebuild/retag frozen image | 2026-08-01 |

| D100 | `learning-v1` diagnostic liveness 改为真实 asynchronous supervised handle，不再在 candidate 已返回后检查 elapsed time。handle 仅能在 evaluator snapshot frozen 且 invocation candidate-write grant revoked 后发布 completion；supervisor 独占 monotonic timing/trusted progress，执行 600 秒 no-progress 与 1200 秒 absolute deadline，并拒绝 deadline 时/后的 late candidate。deadline 后 exactly-once 执行 `revoke → stop → reap → drain`；manifest-bound `equal-four-step-bounded-v1` 将 Agent-phase-close 总预算固定均分，完整 lifecycle 形成 scoreless `DIAGNOSTIC_LIVENESS_STOPPED`，任一步 unproven 形成 scoreless `DIAGNOSTIC_STOP_BLOCKED`，两者 evidence 都绑定 Attempt/session/provider generation/session-start memory state。当前没有 production handle adapter 或 live admission，evaluator、capture、whole-session close 仍为同步 seams，不能宣称 end-to-end live bounded；`long-v1` 与全部历史结果保持不变 | 2026-08-01 |

| D101 | 用户授权 exact learning-v1 production manifest `55d37aa5e0e4c6307dd630773c394403c6b043abc896c961f405ff7b0400fc01` 后只 dispatch 一次。24 runs / 270 positions 中两条 provider lanes 各启动首个 run，但没有 position 完成：Codex 在首个 production `CodingTaskEnvironment` open 返回 scoreless partial；全局 pause 时 Claude 已分配 position、尚无 Agent-phase evidence，旧 close 在 downstream cleanup 前退出；其后 readonly candidate snapshot 使普通 `shutil.rmtree` 失败并形成 typed `transient_cleanup`。其余 22 runs 未启动，没有 non-formal report 或 formal score，`formal_score_allowed=false`；事后无 `aml-*` container/volume，旧授权已消耗。credential-free TDD 证明 exact SymPy/AI Wiki setup、tool binding、task-entry snapshot 以及 frozen tool/hook admission 均通过，剩余 open 风险位于真实 gateway/Agent environment/credential-materialization 大类，既有安全 artifact 不支持进一步断言。修复把 production environment-open 投影为固定、无 payload 的 `POSITION_ENVIRONMENT_OPEN_FAILED`；已分配但 Agent phase 未启动的 close 使用 `NotRunTiming(infrastructure_failure)`、五项 Agent facts=false，同时继续证明 finalization、memory cleanup、environment/credential destruction 与 isolation；transient cleanup adapter v2 只在 exact run-owned tree 内恢复 owner 权限后删除冻结 snapshot。position-source adapter 升为 v2。production diagnostic、evaluator、capture 与 session-close adapters 已统一接入 cancellable supervision，相关 adapter/supervisor/source regressions 16/16 通过；这只证明 credential-free contract，不构成 live admission。修复后的 exact credential-free frozen-reference 验证覆盖 45/45 positions：Django 16/16（1018.36 秒）、SymPy 10/10（247.85 秒）、Sphinx 16/16（508.05 秒）、FeatureBench/Pandas 3/3（125.27 秒），各 repo 结束后 `aml-*` container/volume 均为零；Sphinx 的主要瓶颈是 exact transient tree cleanup。secret-free readiness 显示 Codex READY generation 34、Claude NOT READY；因此没有生成新 production manifest。修复不修改 frozen production image、core-v1/long-v1 历史 outcome/score 或 retained artifact，也未运行 OAuth repair/enrollment、H2、provider-backed BenchmarkRun 或 push；任何新 production dispatch 仍须修复后的 fresh phase evidence、新 exact manifest bytes/hash 与一次新的精确授权 | 2026-08-03 |

| D102 | 用户对 exact learning-v1 production manifest `8fc525f1f76bf8dc3da9f993138ea1b9e7a2658615fa5ef76a49993707cfaffe` 明确授权后只 dispatch 一次。两条 provider lanes 各自启动首个 run，均在 position 1、Attempt 0 封存 scoreless partial：Claude / FeatureBench-Pandas / none 为 `position_close_unproven`，Codex / SymPy / AI Wiki 为 `position_open_failed`；diagnostic Attempt、fresh/reused evaluation、capture、memory write 与 N+1 opportunity 全为 0，其余 268 positions 为 NotStarted。两份公开 partial seal 分别为 `0277a0736eac189f375942364b163477f6b692ef886786b276e5d60bfc37d7d9` 与 `0589f8f4643aadc0ad34f3b2d7cd39f1b45ad061609cc455877d710f4ee45b02`；dispatch failure list 为空，但 lane protocol 按 partial fail closed，没有生成 non-formal report 或任何 score，`formal_score_allowed=false`。run-owned transient tree 已移除；逐-position close/credential/isolation evidence 因 partial 本身缺失而不能补造。该 exact manifest authorization 已消耗，不能重用 | 2026-08-03 |

| D103 | D102 后的确定性 diagnosis 证明两条 partial 都发生在 Attempt 1 evidence 前；candidate/benchmark、evaluator、capture 与 diagnostic liveness 尚未开始。修复将 production open 拆成固定、无 payload 的 workspace-materialization、memory-setup、environment-open、Agent-session-start、task-entry 与 adapter-handoff reasons；任一 setup/environment cleanup、credential destruction 或 isolation 不能形成正向证明时统一覆盖为 `POSITION_OPEN_CLEANUP_UNPROVEN`。`ProductionLearningPositionSessionFactory` 在 adapter validation 失败时不再丢失已返回 source 的 ownership，而是通过同一 cancellable supervisor 执行 pre-Agent close；安全 close 才允许 `POSITION_ADAPTER_HANDOFF_FAILED`，否则 fail closed。position-source adapter 升为 v3，id/hash 为 `learning-production-position-source-v3` / `945ef91d86b6804fbf7b395e8442e309e7b22ff9d50d7a181017e18a44588c0b`；session-close adapter 升为 v2，id/hash 为 `learning-session-close-adapter-v2` / `f7073da90e873fdf4de67e94d33c75ad54e648e16e6753ff4132eb17e1e212e6`。完整 learning supervisor/wire/suite/capture/admission/planner/dispatcher/source 聚焦回归 165/165 通过；冻结 ReferenceSolutionAgent 与 12 个 evaluator images 的 repo-by-repo credential-free validation 为 Django 16/16（565 秒）、SymPy 10/10（198 秒）、Sphinx 16/16（211 秒）、FeatureBench/Pandas 3/3（118 秒），合计 45/45、1092 秒，每个 repo 的 container/volume 净变化均为 0。旧 `8fc525…` manifest 与 current execution binding 不再相等；现有未过期的四份 fresh phase evidence 生成两份内存 byte-identical 的新 admitted、scoreless manifest，写出 bytes/hash 为 `238923` / `12099245a54cf08629fcccc634ac4bb1ba2dbab1f30709cf7089ae66999008d8`，绑定 24 runs / 270 positions，但没有 dispatch。没有运行 H2、OAuth repair/enrollment、provider-backed BenchmarkRun、image build/retag 或 push，也没有修改 core-v1/long-v1 历史 outcome/score/retained artifacts；新 manifest 只能在用户对该 exact digest 新明确授权后执行 | 2026-08-03 |

| D104 | 用户授权 exact manifest `12099245a54cf08629fcccc634ac4bb1ba2dbab1f30709cf7089ae66999008d8` 后，第一次调用因 `now_utc` 带微秒而在 dispatch 前被 whole-second admission 拒绝，未创建 artifact、未启动 provider；同一授权调用修正为整秒后通过 exact-byte preflight 并 dispatch。两条 lane 各启动首 run，均在 position 1、Attempt 0 形成 scoreless partial：Claude / FeatureBench-Pandas / none 为 `position_environment_open_failed`，Codex / SymPy / AI Wiki 为 `position_memory_setup_failed`；其余 22 runs / 268 positions 为 NotStarted，没有 evaluator、capture、diagnostic liveness、memory write、N+1 opportunity、report 或 score，`formal_score_allowed=false`。公开 result seals 为 `71f80bcf86121be769edba3f6460c069f36fd8fcf02e362f72671a70755bae35` 与 `ed0301a1f5e02b866f1e530dcbbf5bc72c6ebe54d7f293cbab77dcacdc6820ac`；dispatch failure list 为空且 run-owned transients 已移除。credential-free 逐阶段复现定位共同根因为调用方把 artifact/transient roots 作为相对路径传入：none 在 Docker environment bind 边界失败，AI Wiki 在 agent-home harness surface 的 absolute-path invariant 更早失败；改用绝对临时 root 后 AI Wiki memory setup 通过并到达受控 environment 边界。该结果排除 candidate/benchmark difficulty、evaluator infrastructure、capture evidence、diagnostic liveness 与 credential auth；memory rollback 为正向证明，事后 `aml-*` container/volume/network 均为 0，但两份 partial 的 position close 与 cleanup typed timing 均为空，不能补造。dispatcher 升为 `learning-production-two-lane-dispatcher-v2`，将 `new-absolute-paths-only` 纳入 binding，并在创建任何 root 或启动 lane 前拒绝相对路径；相关 admission/dispatcher/source/adapter 回归 27/27 通过。该 manifest authorization 已消耗，不能重用。现有四份 fresh phase evidence 随后生成两份内存 byte-identical、未 dispatch 的新 manifest：`238923` bytes，SHA-256 `ae345a22a6c75f2865303a431ecb76cf127de819b32382a336a6aad0f35f0e16`，绑定 dispatcher v2、24 runs / 270 positions、`formal_score_allowed=false`；只能在新的精确授权后 dispatch | 2026-08-03 |

| D105 | 用户授权 `238923` bytes、SHA-256 `ae2c468f2dcdf509fc7dbe8872377d03feca9ecaaf774a2542e05c3ae06f5e3e` 的 exact learning-v1 production manifest 后只 dispatch 一次。manifest 绑定 24 runs / 270 positions、两条 provider FIFO lanes、每 lane 并发 1 / 总并发 2 与 `formal_score_allowed=false`；preflight 的 exact rebuild byte-identical 且 admission 通过。Claude / FeatureBench-Pandas / none 的首个 diagnostic 在 600.000 秒 trusted no-progress deadline 停止，`revoke → stop → reap → drain` 四步均完成；Codex / SymPy / AI Wiki 完成 2 个 diagnostic Attempts，Agent measured timing 分别约 156.775 / 222.053 秒，两次 fresh evaluation 约 6.347 / 6.618 秒，公开 behavior verdict 都是 target fail、regression pass、evaluator infrastructure false。两条 run 最终均因缺少 position close evidence 封存 `position_close_unproven`，其余 22 runs / 268 positions 为 NotStarted；没有 capture、observed memory write、N+1 opportunity、non-formal report 或 score。公开 seals 为 `5dd7ae5863ca52bfefc8f4bdc58fbdb99d5971606d0be72edbaf11158e1b904e` 与 `1f238b6aeb1dd14dea1f671544d68f81b561f6ab8a9f85fcdf65ddb67c206653`，dispatch failure list 为空，事后 `aml-*` container/volume/network 均为 0；secret-free readiness 显示 Claude/Codex source 均为 `UNCERTAIN`，该 manifest authorization 已消耗。artifact 不能确定 close 内最早失败的具体 stage，但确定性 RED 证明 current `_close_position` 在 finalization 抛错时会在 memory/environment/credential close 前退出，dispatcher 的 Docker-only emergency cleanup 因而不能释放进程内 OAuth lease；相同缺口也存在于 close cancellation。修复后 finalization failure 或 cancellation 只把该 stage 标成 incomplete，仍继续 memory reconciliation、credential-aware environment close 与 isolation proof，返回 truthful scoreless partial。position-source adapter 升为 `learning-production-position-source-v4` / `dd420680d0f9356d275fa03bac248aeaa5b81a9667224bf02c4a22786e5bb5a2`，session-close adapter 升为 `learning-session-close-adapter-v3` / `375949542139405170b4e4847c028af89e1853a16e9ebb840ee71a68d9969bfd`；新增 RED→GREEN 与全部 learning/production-Docker/project-OAuth focused suite 329/329 通过。旧 phase evidence 与 manifest 不再绑定 current adapters；未运行 H2、OAuth repair/enrollment、新 provider probe 或第二次 BenchmarkRun dispatch，未 rebuild/retag frozen image、未修改 core-v1/long-v1 历史 outcome/score/retained artifacts，也未 push | 2026-08-04 |

| D106 | D105 的旧 600 秒 interval 没有持久化 event stream，因此不能事后补造具体 session 进展；只可证明 no trusted progress 被 supervisor 接受及随后四步 stop 完成。为下一次运行加入三层 payload-free observability：`diagnostic-activity.jsonl` 实时 fsync Agent process、current sidecar gateway 与 Claude/Codex JSONL session-envelope 的粗粒度事件，并每 60 秒写入一个只证明 supervisor/writer 活性的 untrusted checkpoint；`diagnostic-control.jsonl` 实时 fsync revoke/stop/reap/drain；`position-lifecycle.jsonl` 实时 fsync position close、Agent close、finalization、memory cleanup、environment/credential close 与 isolation。session projector 流式解析后立即丢弃正文，只保留 init/turn/message/reasoning/tool lifecycle/result 等 enum、单调时间与序号，不保留 session/item/tool identity、命令、路径、参数、文本、usage、provider payload 或 candidate patch；全部 session/output/streaming/checkpoint 事件只解释 activity，绝不重置 600 秒，trusted progress 仍仅来自 gateway-confirmed model response completion 或 harness-authoritative tool completion。operation-local stop 与 dispatcher 全局 pause 已分离，后台 finalization 不再依赖主线程 SIGALRM；Agent-close validation 与 environment-close result recovery 失败也不能截断后续 finalization/memory/credential/isolation trace。current sidecar SHA-256 为 `221cda0a8e3b61100c7943865354120c4ebce054f7d8e0a41f927901fb74b54a`；diagnostic/environment/writer adapters 分别为 `learning-diagnostic-handle-adapter-v6` / `357ec61e4ec9717a91adc940341db5b144552f5e5bafe6b6d48d9f06ea693d9f`、`learning-production-docker-environment-factory-v4` / `a6764f1ee6c2061bf8e4278ce1d080ed93d680c4b9caec9bb6023bd8f9855213`、`learning-production-safe-artifact-writer-v5` / `95204a36ccdc2e9d1db7175f13dbd6d035eb4ebf23f4660dea7a0c1bca9e2204`；position/session-close adapters 为 `learning-production-position-source-v6` / `2bb597364d558624c1c753d4166586640460cfef1669354332819102db947d19` 与 v4。learning-only runtime loader 可按历史 sidecar `c9eb2ab…e933` 验证 frozen static image/contract base，再为 current sidecar 派生新的 gateway profile/environment seals，但明确不转移历史 H2/formal admission；ordinary formal loader 仍拒绝该历史 lock。相关 session/supervisor/production-Docker/source RED→GREEN 与 source suite 8/8 通过；没有运行 provider probe、OAuth repair/enrollment、H2 或 BenchmarkRun，没有 rebuild/retag frozen image、修改历史 outcome/score/artifact 或 push。下一步仍必须取得 current adapters/sidecar 的 Claude/Codex phase-specific fresh runtime evidence，生成但不 dispatch 新 exact manifest，再等待该 exact digest 的新授权 | 2026-08-06 |

| D107 | 为区分“supervisor/writer 活着但 Agent 子进程已退出”与“Agent 子进程仍活着但没有输出”，bounded subprocess selector 使用独立 60 秒 cadence 检查 exact child process 的 `poll()` 状态；只有尚未退出时才发布 payload-free `agent_process_running_observed`。该事件与 supervisor checkpoint 是两个独立 source，均不携带 PID、命令、路径、stdout/stderr 或 provider payload，也均不能进入 trusted-progress chain 或重置 600 秒。environment adapter 升为 `learning-production-docker-environment-factory-v5` / `58e6406ffac4eec4882d07ffe7fa2a5cda1e3fcb8f2c7385a81249d2d0791822`；silent-child、session/supervisor/production mapping focused tests 72/72 通过。未运行 provider、credential recovery、H2 或 BenchmarkRun | 2026-08-06 |

| D108 | Agent process terminal trace 不再把 timeout/exception 统一伪装成 completed：transport 正常返回写 `agent_process_completed`，process execution、session projector 或 gateway progress observer 任一失败写 payload-free `agent_process_failed`；两者都只描述 terminal activity，不进入 trusted-progress chain。environment adapter 升为 `learning-production-docker-environment-factory-v6` / `a7203d85ac5c9787fd76a22d8ce83b878bd77f9f27bd5e5cb1a43c27bbc1133b`。未运行 provider、credential recovery、H2 或 BenchmarkRun | 2026-08-06 |

| D109 | 用户授权 exact learning-v1 production manifest `b862ec8071ed95ef0796fa3514e77461800c7e16661ad64395ccbd7ea653a9fb` 后只 dispatch 一次。两条 lane 各启动一个 run；Codex 在三次普通未解决 diagnostic 后进入 capture，旧 contract 在 90 秒 absolute deadline 后把 stop 统一投影为 `capture_evidence_invalid`；该 scoreless Partial 设置 shared dispatcher pause，又取消了仍在运行的 Claude peer Attempt，令其形成次生 `position_close_unproven`。其余 22 runs 未启动，无 report/score，`formal_score_allowed=false`，cleanup/credential/isolation public facts 与事后 `aml-*` residual 检查安全。确定性 RED 首先证明“安全 Partial 会把 peer pause signal 置位”以及“明确 supervised capture deadline-stop 被折叠为 invalid evidence”。修复将 shared admission-closed、shared emergency-cancel 与 operation-local stop 分开：安全 Partial 只阻止后续 run start，外部 stop 或不安全 cleanup 才取消 in-flight peer。capture 新增 payload-free `capture-activity.jsonl`、30 秒 untrusted checkpoint、仅 model/tool completion 的 observational trusted-progress link，并将 `CAPTURE_DEADLINE_STOPPED`、`CAPTURE_STOP_BLOCKED`、`CAPTURE_OPERATION_FAILED`、`CAPTURE_EVIDENCE_INVALID` 分开封存；activity 不延长 90 秒。capture/dispatcher/writer/source/environment adapters 分别升为 `learning-capture-operation-adapter-v3` / `e6986517e159baf66e18064660ecf4dc7fd01053f460fb20500f79c737017ba0`、`learning-production-two-lane-dispatcher-v3` / `16b15c497c2c54ecd76f090759b70acdfb600628d28f4ceb174f3633e92bad2b`、`learning-production-safe-artifact-writer-v6` / `750f3eae6dcb2b5007c3eda094e1de5d950160f35f759d7c95784b013738ea90`、`learning-production-position-source-v8` / `3eb9358a1e3b1ce16b2703e375c4add0f80eb723097a87ac3ed9a7734b67c124`、`learning-production-docker-environment-factory-v7` / `370efb11ff2e28eefeb54f8f9b92be447b9ca55d31c650c7a33f64a42c6b68cb`。修复后未运行 provider probe、credential recovery、H2 或 BenchmarkRun，也未生成新 manifest；旧 authorization 已消耗且旧 fresh evidence 不绑定 current adapters | 2026-08-07 |

| D110 | 用户授权 `238923` bytes、SHA-256 `3d59aa54ff3a5351a64a21ed62374b5b360e83301f9258af70786af0a4ee29c7` 的 exact learning-v1 production manifest 后只 dispatch 一次。两条 lane 各启动首 run：Claude / FeatureBench-Pandas / none 在 diagnostic 内形成 250 条 payload-free activity、23 次 gateway-confirmed model completion；Codex / SymPy / AI Wiki 的前两个 diagnostic 分别形成 146 / 89 条 activity、各 3 次 trusted model completion，Attempt 1 fresh evaluation 约 6.769 秒，公开 behavior verdict 为 target fail、regression pass、evaluator infrastructure false。两者都没有触发 600 秒 no-progress stop，证明 current trusted model-completion wiring 已实际续期 inactivity deadline；约 150 秒处的 generic `agent_process_failed` 因旧 trace 分类无法区分 process runner 与 progress observer。两条 run 都安全封存 scoreless Partial，result seals 为 `45f6d64a02f88df5fd4f524d350a3a50a326ffb3522e127d994b44276af65e09` 与 `e85f9afc7c5d76bdb3484ba7b384e446aa8294d70468589ccba9cb6f82988c38`，其余 22 runs 为 NotStarted，无 capture、memory write、N+1 opportunity、report 或 score，`formal_score_allowed=false`。Claude close 的 `finalization_completed=false` 只保留旧 aggregate `environment_phase_failed`；Codex close 全部安全。确定性 diagnosis 排除 600 秒 liveness 与 evaluator 为本次 terminal 根因，并确认 ordinary operation exception 会丢掉 Docker context 已封存的 Agent-phase evidence；旧 4 MiB Agent-process output envelope 是两次 generic terminal 的 strongest evidence-backed inference，但旧 artifact 不足以把它提升为已证明事实。修复保留异常路径的 sealed diagnostic/capture evidence，将新 terminal 分为 execution、output-limit、deadline、observer 与 combined execution/observer 五类，并把 learning Agent-process envelope 提到 64 MiB；finalization 另分 environment-phase enter/exit，历史 aggregate enum 保留解码兼容。diagnostic/capture/source/environment adapters 更新为 `learning-diagnostic-handle-adapter-v8` / `42ccc59809302481083b434e92af6e7b3b0afd21c86722f99d368fb5e5649708`、`learning-capture-operation-adapter-v4` / `6c82397f6a5dd0ee76099cf3a6f42c4e3fa1bd350dfe6c6e86d0291f34436b65`、`learning-production-position-source-v9` / `242e85015ed4ab235e472f58de1d676e380acb831d6530b6d17942ee7cfd1b55`、`learning-production-docker-environment-factory-v8` / `cab0174a43026cb0daa12f411134f86002b2d80172ea8734f41972db7ac934f6`。两组不接触 provider 的 focused suites 合计 482 passed / 3 frozen-image opt-in skipped，compile 通过；frozen Agent image 与 12 个 evaluator images 本机均存在，`aml-*` residual 为 0。修复后未运行 credential recovery、fresh provider probe、H2 或第二次 BenchmarkRun，也未生成新 manifest；本次 authorization 已消耗，current adapters 必须取得 fresh Claude/Codex diagnostic/capture evidence 后才能生成新的 no-dispatch exact manifest | 2026-08-07 |

| D111 | 用户授权仅在必要时执行 Claude/Codex credential recovery，随后连续运行两者 diagnostic/capture phase-specific fresh runtime evidence probes，并生成但不 dispatch 新 exact learning-v1 manifest。两者现有 project source 都可直接取得 READY lease，因此 recovery 未执行。Claude diagnostic/capture measured durations 为约 4.147 / 5.703 秒，Codex 为约 3.571 / 2.245 秒；四份 canonical evidence 的 byte-count/SHA-256 分别为 Claude diagnostic `1129` / `27867ab71e93a8ae2454e49e2b07345c07cf556a70c01db7ad77eb62e40e4c71`、Claude capture `1119` / `ebcc0867abab2a97d3d24bd9f8fdb51607f6c39ae273d510c65f0ac2e508bb76`、Codex diagnostic `1157` / `20827a1dac1844a74433b1749b5cdc928c1a649eb7d4f19cc6e335f382a65b16`、Codex capture `1144` / `0f266306a90b0a2b4704813b5454e91b7df2a9fc7e634dd9f68663ab271d8dde`，统一到期时间为 `2026-08-08T07:53:35Z`。current adapters/frozen Agent image/12 evaluator images 与 exact full suite 生成两份内存 byte-identical manifest；写出 bytes/hash 为 `238923` / `97ec841302093c182799da5a2c21980feed95fbabcd6ca1fcd02a9e4cd3b7217`，绑定 24 runs / 270 positions、Claude/Codex provider FIFO lanes、每 lane 并发 1 / 总并发 2、`production_execution_admitted=true` 与 `formal_score_allowed=false`。artifact 位于 `artifacts/learning-v1/fresh-probes-20260808T015335Z-current-adapters-no-dispatch/`；run-owned transient 已删除，事后 `aml-*` container/volume/network 为 0。没有运行 H2、BenchmarkRun、image build/retag、push，也没有读取或持久化 raw credential/provider/evaluator/candidate payload；该 exact manifest 只有在用户对其 SHA-256 新明确授权后才可 dispatch | 2026-08-08 |

| D112 | 用户授权 `238923` bytes、SHA-256 `97ec841302093c182799da5a2c21980feed95fbabcd6ca1fcd02a9e4cd3b7217` 的 exact learning-v1 production manifest 后只 dispatch 一次。两条 lane 各启动首 run，最终 0 Finished / 2 Partial / 22 NotStarted、5 个 completed positions（2 Solved / 3 ordinary Unsolved）、0 dispatcher failure、无 report/score 且 `formal_score_allowed=false`。Claude / FeatureBench-Pandas / none 完成前两个 Unsolved positions；第 3 个 position 的 diagnostic process 正常完成并形成 911 条 payload-free activity / 100 次 trusted completion，但 normal Agent-close evidence 未通过，封存 `position_close_unproven`；finalization、memory cleanup、environment close、credential destruction与 isolation 全部安全，result seal 为 `c6d0926803ee1e57078b6614da992b11009e32ec510c06cc853a7f57bdf65476`。Codex / SymPy / AI Wiki 完成 3 个 positions（2 Solved / 1 Unsolved），第 4 个 position 的第 3 次 diagnostic 在 immutable 1200 秒 absolute deadline 安全停止；最后 trusted completion 距 stop 约 70.6 秒、距 inactivity deadline 仍约 529.3 秒，因此不是 600 秒 no-progress 或 observer failure，result seal 为 `b96b088a0ede56c0a4008f56a2e2e4c537229058d38ef5da06a5767f600b9b83`。两者所有下游 credential/isolation cleanup 均安全，事后 public transient root 已删除且 `aml-*` container/volume/network 为 0；本次 authorization 已消耗。修复将 current public Partial 分成 `diagnostic_absolute_timeout_stopped` 与 `diagnostic_no_progress_stopped`，保留历史 aggregate 解码；canonical absolute ceiling 从 1200 调整为 1800 秒而 trusted no-progress 保持 600 秒。normal close 现在从 production gateway 保留的 safe-prefix record 投影 typed category、allowlisted failed operation 与可选 safe reason，并保留逐项已证明的 grant/process/stream facts，不保留 exception/provider payload。learning run evidence 升为 v4；diagnostic/source/writer adapters 分别升为 `learning-diagnostic-handle-adapter-v9` / `161d7aafe472879957f2f33e45e1fe6064de2649bc0eb7dc1b34cf4090d2d2b8`、`learning-production-position-source-v10` / `842bcf5d71fc647be197922edf5fbb22a3cbfd4f13060e2adc613b29aefbdc7b`、`learning-production-safe-artifact-writer-v7` / `7cc1f6f2d31ce1b490f5a045c3735fda736299a5ba02c0a897a778136834c6de`。修复后 learning tests 311/311、邻接 Docker/gateway/OAuth tests 304 passed / 1 opt-in skipped、非冻结候选集合 327/327、四个独立 credential-free reference smoke 均通过：Pandas 1/1（119.66 秒）、Django 1/1（557.03 秒）、SymPy 1/1（204.19 秒）、Sphinx 1/1（206.13 秒）；测试产生的 8 个 managed 临时容器已精确清理，最终 container/volume/network 均为 0，冻结 images 未修改。compile 与 Black 通过；全 repository run 为 3846 passed / 13 skipped / 134 failed，其中主要失败来自 current source closure 与冻结 production lock/image 不再相等以及 feasibility subprocess 环境，按约束没有 rebuild/retag/替换冻结 image 或修改历史 lock。没有运行 provider probe、credential recovery、H2 或第二次 BenchmarkRun，也未生成新 manifest；current timeout/adapters 需要新的 phase-specific fresh evidence 与 exact authorization | 2026-08-08 |

| D113 | 用户授权仅在必要时执行 Claude/Codex credential recovery，随后连续运行两者 diagnostic/capture phase-specific fresh runtime evidence probes，并生成但不 dispatch 新 exact learning-v1 manifest。Claude/Codex project source 分别直接返回 `READY` generation 46 / 61，均为 `ready_reused`，因此没有 repair、enrollment 或 UI。Claude diagnostic/capture measured durations 为 4.239420 / 4.153799 秒，Codex 为 3.759509 / 2.702931 秒；四份 canonical safe evidence 的 byte-count/SHA-256 分别为 Claude diagnostic `1129` / `ad32de3bfe8c0f407e32623251639c121703790a5c5130ddc2f0b5506eb169c2`、Claude capture `1119` / `98dbc3ccca606765f0ce5c7c162b881d4ef6489af196f1a7acdbb361a4087679`、Codex diagnostic `1157` / `e8f0d322c78a64ab96fd345bb345d992d24d2b80d20faf3f1eb274aba688486e`、Codex capture `1144` / `28b95f6ce566f5325bd0a9a35ba12c88b21d66a9070e796b5dce473bb218e148`；Claude evidence 到期于 `2026-08-08T10:58:41Z`，Codex 到期于 `2026-08-08T10:59:28Z`，四项均证明 passed、cancellable、provider/credential payload 未持久化。current 1800/600 diagnostic policy、90 秒 capture、diagnostic/source/writer adapters v9/v10/v7、冻结 Agent image 与 12 evaluator image commitments 生成两份内存 byte-identical manifest；写出 bytes/hash 为 `238924` / `bfe974d9658b25f72160dbc1b832b228b585f6cfd34534da68fc46e985de9405`，canonical decode/re-encode 与 current-admission 均通过，绑定 24 runs / 270 positions、Claude/Codex provider FIFO lanes、每 lane 并发 1 / 总并发 2、`production_execution_admitted=true` 与 `formal_score_allowed=false`。artifact 位于 `artifacts/learning-v1/fresh-probes-20260808T045807Z-current-v9-no-dispatch/`；两个 probe transient 均删除，事后 managed container/volume/network 为 0。没有运行 H2、BenchmarkRun、image build/retag 或 push，也没有读取或持久化 raw credential/provider/evaluator/candidate payload；该 exact manifest 只有在用户对其 SHA-256 新明确授权后才可 dispatch | 2026-08-08 |

| D114 | 用户授权 `238924` bytes、SHA-256 `bfe974d9658b25f72160dbc1b832b228b585f6cfd34534da68fc46e985de9405` 的 exact learning-v1 production manifest 后只 dispatch 一次，authorization 随即消耗。结果为 24 planned / 2 started / 0 Finished / 2 Partial / 22 NotStarted、4 个 completed positions（2 Solved / 2 ordinary Unsolved）、0 dispatcher failure，无 LearningExperimentReport、protocol/memory audit/summary 或 score，`formal_score_allowed=false`。Claude / FeatureBench-Pandas / none 在首 position 完成 3 次 diagnostic 后进入 capture；capture 的 90 秒内形成 36 条 payload-free activity 与 2 次 gateway-confirmed model completion，故不是 capture liveness failure，但 deadline stop 后 Agent-phase terminal seal 未形成，四个 control 都为 `completion_unproven`，最终封存 `position_close_unproven`，result seal 为 `c13c9587824597d5738df65b111face98eb6d7acefa8a36c72e267c446b840f0`。Codex / SymPy / AI Wiki 完成前 4 positions（2 Solved / 2 ordinary Unsolved），证明 ordinary Unsolved 与先前 1200 秒 diagnostic absolute-stop 问题均未阻断后续 position；第 5 position capture 在 90 秒 deadline 后完成 cancel/stop/reap/drain 四步并封存 `capture_deadline_stopped`，position close、finalization、memory cleanup、environment close、credential destruction 与 isolation 均安全，result seal 为 `296471cb2da97e4c33ad1b8490fc6242c627e64d169307a04004550f2cd184e0`。事后 managed container/volume/network 为 0，run transient 已删除。确定性 RED 证明 Claude 路径的 capture adapter 丢弃了 `AgentPhasePauseRequested.close_error` 内嵌的 typed partial-close record，而 position close 又回退复用上一 diagnostic phase 的陈旧 seal，造成 Agent close 完成与 environment 已被强制销毁/finalization enter 失败的矛盾公开事实；旧 artifact 因未持久化该 record，不能事后补造最早 failed operation。修复后 capture/diagnostic adapter 只保留 typed safe-prefix record，不保留 private exception/provider payload；position close 精确选择当前 capture operation，禁止 stale seal fallback，并把 partial-close category、allowlisted operation、safe reason 与 measured timing 公开为失败证据，不把 partial seal 冒充成功。capture/source adapters 升为 `learning-capture-operation-adapter-v5` / `9c244cb8becfe99bc625df0d0c9371b9fd8be02c562744f19c2ff2d7df5c834c` 与 `learning-production-position-source-v11` / `49f0bd544d3fc85f5876a26f1114c12d6b7c275d058b4dc5e1cd056c94987473`；相关 RED→GREEN 与 supervisor/source 相邻 suites 通过。修复后未运行 credential recovery、fresh provider probe、H2 或第二次 BenchmarkRun，也未生成新 manifest；D113 evidence 与已消耗的 manifest 均不再绑定 current adapters，下一步必须先获得新的 deadline-cancellation-aware Claude/Codex capture probe 授权 | 2026-08-08 |

| D115 | 用户授权仅在必要时执行 Claude/Codex credential recovery，连续运行两者 diagnostic、capture completion 与 capture deadline-cancellation phase-specific fresh runtime evidence probes，并生成但不 dispatch 新 exact learning-v1 manifest；明确禁止 H2 与 BenchmarkRun。两项 project source 起始均为 `READY`，因此没有 recovery、repair、enrollment 或 UI。deadline-cancellation harness 的确定性收敛过程分别证明：同一 task 不允许第二次 capture、让 provider 自行 sleep 不能保证 operation 持续到 deadline、production lease 不允许额外任意 process；最终使用独立 fresh task/session，先完成真实 diagnostic 与 capture provider turn，再由 payload-free operation-local stop bit 维持 capture operation 到 20 秒 deadline，由 supervisor 触发正式 cancel/stop/reap/drain。该 stop bit 不暴露 provider/candidate payload，也不把单 operation stop 升格为 dispatcher 全局 pause。capture adapter 升为 `learning-capture-operation-adapter-v6` / `9172f7615230487f172371b739faed04707b04222b926cb2e3b0f4ca37f93e66`；fresh capture admission 改为绑定该 operation hash，workspace isolation 仍由独立 `learning-capture-shared-tmpfs-readonly-container-v1` / `c0f448a52d98ff453ca4c7da07e8d4833b64878dc2e0cdfda59e4f75091b8f1c` commitment 覆盖。最终 Claude diagnostic/capture completion measured durations 为 3.429764 / 3.745479 秒，safe evidence byte-count/SHA-256 为 `1129` / `2328fbc2598353100f6aa2a4d9e4e3f8911433e0fb16ccbdfc29202f15b25111` 与 `1119` / `338d7fd0afeb62db1a2a1cc68506ae951366e81656918497e25a79a25e86f7f1`；其 cancellation evidence 为 `1355` bytes / `a98ec8eb51413ecda5888d5518703234778dd23d9c080742f5edc4b5c098bc67`，20 秒 deadline、20 条 activity、1 条 trusted progress，四步均 completed，cancel/stop/reap/drain measured 为 1.162771 / 0.000104 / 0.000065 / 0.000052 秒。Codex diagnostic/capture completion 为 2.555455 / 2.009921 秒，safe evidence 为 `1157` / `e4d5047f7c7c7b0a09f8493b271c14ced8a6b9e0549f2bba1619364a6034d1dd` 与 `1144` / `c00250e435778a09b84358415f579a9d552b2b59277e5efe8c321b02811ba713`；cancellation evidence 为 `1338` bytes / `472d5ca0353b0aaa5d67c1d48dd81f43bbc50a9e7122e29c7c3663f53aac025c`，20 秒 deadline、11 条 activity、0 条 trusted progress，四步均 completed，timings 为 1.148864 / 0.000121 / 0.000075 / 0.000060 秒。两者都证明 write grant revoked、process quiescent、streams drained、credential/provider payload 未持久化；fresh phase evidence 分别到期于 `2026-08-08T13:50:15Z` / `2026-08-08T13:51:22Z`。两次内存 canonical build 字节相同，decode/re-encode 与 current admission 均通过；新 manifest 为 `238924` bytes、SHA-256 `6ab2ed7d77bb796d0d126dbb74b43d9b5fd09529aac10490a408a53d483ec6ef`，绑定 24 runs / 270 positions、Claude/Codex 各 12-run FIFO lane、per-lane 并发 1 / global 2、冻结 Agent image `a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`、12 evaluator images、diagnostic v9、capture v6、session-close v4、position-source v11 与 safe-writer v7；`production_execution_admitted=true` 仅表示该 exact manifest 当前通过 production admission，`formal_score_allowed=false`。artifact 位于 `artifacts/learning-v1/fresh-probes-20260808T-current-v11-v6-op-bound-no-dispatch/`，没有 dispatch。审查另补上 cancellation writer 的完整 dataclass-level fail-closed validation，防止 canonical 但 unsafe 的伪造 public evidence；该变化不改变既有合法 evidence bytes 或 manifest hash。learning suites 322/322、相关 admission/probe/adapter/dispatcher 40/40、writer RED→GREEN 3/3、compile 与 Black 通过；Ruff 未安装。一个额外 frozen runtime composition check 仍因 current provider-hook sidecar 与历史 runtime lock 不匹配而 fail closed，按约束未改写历史 lock。事后 Claude/Codex 为 `READY` generation 75 / 108，probe transients 已删除，managed container/volume/network 为 0。全程没有 H2、BenchmarkRun、image rebuild/retag、push、raw credential/provider/private evaluator/candidate payload 读取或持久化；该 manifest 必须等待用户对 exact SHA-256 的新明确授权才可 dispatch | 2026-08-08 |

| D116 | 用户授权 `238926` bytes、SHA-256 `fb8a666fe1441c81592698f78ef0d1a7c9645154bab8922ae881e5a2c0ff50c7` 的 exact learning-v1 production manifest 后只 dispatch 一次。preflight 证明 rebuild byte-identical、current admission、Claude/Codex source READY、24 runs / 270 positions 与 `formal_score_allowed=false`；两条首 run 并发启动，最终 0 Finished / 2 Partial / 22 NotStarted、4 completed positions（2 Solved / 2 ordinary Unsolved）、0 dispatcher failure，无 report/score。Claude / FeatureBench-Pandas / none 的 position 1 ordinary Unsolved 后继续 position 2；该 diagnostic 形成 100 次 gateway-confirmed trusted completion 与 `agent_session_result_success_observed`，随后 wrapper process 非零，旧 adapter 以 `agent_adapter_transport_failed` 覆盖 canonical session success 并封存 `diagnostic_agent_execution_failed`，公开 result seal 为 `68907e0289d2d9b664871724c027fc68cc5c94499a84dcdc3f051954c34ca9da`。Codex / SymPy / AI Wiki 完成前三个 positions（2 Solved / 1 Unsolved），position 4 的 capture 在固定 90 秒内持续形成 payload-free activity 并完成一次 tool item，但未形成 Agent completion；精确 cancel/stop/reap/drain 后封存 `capture_deadline_stopped`，公开 result seal 为 `b79c0f5eb0beaea8103fbb5caf0e8e70b656d05ef710ee38d4b80e008522ec12`。两条 close/finalization、memory cleanup、environment close、credential destruction、isolation、process reap 与 stream drain 全部安全；事后 transient 已删除且 managed container/volume/network 为 0。确定性 RED→GREEN 将 Claude terminal precedence 改为：只有 stdout canonical result-success、provider session identity 一致时，该 session success 才优先于后来 wrapper 非零；非零且缺少完整 success 仍 fail closed 为 `AgentTransportError`。capture 保持 90 秒 immutable deadline 且 activity 不续期；固定 prompt 改为最多一次 durable-memory update、write return 后立即退出、无 writable surface 时立即无写退出，避免已完成 memory operation 后继续长推理。diagnostic/capture adapters 升为 `learning-diagnostic-handle-adapter-v11` / `cda51fd88551b9e93ea77df34919a31e1f8a87eff188ba1da2907c2ea4af2e6c` 与 `learning-capture-operation-adapter-v7` / `873b2e86c6177b2acaa73495f81c6161857c59d9f7b85e02d30151949ea974cc`；capture prompt SHA-256 为 `bfa9ead4138e6c598c633e6fe1a3708142c494d42792247ce388770afc3b4cb7`。RED 2/2 后 interface/prompt 15/15、learning/production focused 272/272、compile 与 diff check 通过。Claude/Codex source 均直接 READY，未执行 recovery；fresh diagnostic/capture completion measured durations分别为 Claude `5.129271 / 5.480914` 秒、Codex `3.609697 / 2.879726` 秒，四份 canonical evidence SHA-256 分别为 `bb718f0e0b8539131cc627bf5a43015c631802e4887c3bab05d1855db1a3e050`、`726b8e29a1c31a19ae1a44a5b27f0b3d3051be9bd4f328c16d9885324c87b4e8`、`4345bf6f7cfd4724dd9794be4d4ffbf6159e3439aa23cb36c64bc01da0731d8e`、`e38e4687569ef8f5f757283bcb2b59c9c2334123373f689898cb9ee5606c9c39`；两份 capture deadline-cancellation evidence SHA-256 为 Claude `6d0f573f1f7b2f5387f07f7fbb3544e791fa6dbc1e2f41eac4ba61084096594f`、Codex `941a5b8852e3251d31ddcc11c840989dbe0020302592620039a0237aa2f76319`。两次内存 build byte-identical、canonical decode/re-encode 与 current admission 通过；新 no-dispatch manifest 为 `238926` bytes、SHA-256 `ee016825769dd545ee1d13e72e6c2be2e1efc4bf97825afa0fd18b194860e6a3`，仍绑定 exact 24 runs / 270 positions、Claude/Codex 各 12-run FIFO lane、per-lane 1 / global 2、冻结 Agent image与 12 evaluator images、`formal_score_allowed=false`。artifact 位于 `artifacts/learning-v1/fresh-probes-20260808T141701Z-v11-v7-no-dispatch/`，未 dispatch；全程没有 H2、image rebuild/retag、push、raw credential/provider/private evaluator/candidate payload 读取或持久化，旧 authorization 已消耗，新 manifest 必须等待 exact digest 的新明确授权 | 2026-08-08 |

| D117 | 用户授权 `238926` bytes、SHA-256 `ee016825769dd545ee1d13e72e6c2be2e1efc4bf97825afa0fd18b194860e6a3` 的 exact learning-v1 production manifest 后只 dispatch 一次，authorization 随即消耗。结果为 24 planned / 2 started / 0 Finished / 2 Partial / 22 NotStarted、7 个 completed positions（2 Solved / 5 ordinary Unsolved），没有 report 或 score，`formal_score_allowed=false`。Claude / FeatureBench-Pandas / none 的 position 1 ordinary Unsolved 后继续 position 2；该 diagnostic 形成 100 次 trusted completion 与 session-result-success activity，wrapper 随后非零并封存 `diagnostic_agent_execution_failed`，公开 result seal 为 `403c4a7c162f150b90b8e66e0e90e188c28c731e036dcbc5956dd4223d32e7e4`。Codex / SymPy / AI Wiki 连续完成 6 个 positions（2 Solved / 4 ordinary Unsolved），position 7 已观察 `turn_completed` 与进程 exit-zero，却因旧固定 `observer.join(timeout=2.0)` 时一个仍在边界内的 control read 被误分类为 `agent_process_observation_failed`，公开 result seal 为 `f942e252c9dc8f1752bc36a6d2b4b926794e0bd044a9cac729ac344932205d2a`。两条 run 的 finalization、credential destruction、isolation、reap、drain、environment close 与 memory cleanup 全部安全，peer lane 未被全局 emergency pause。确定性 RED→GREEN 将 gateway observer shutdown 改为使用 Agent phase 剩余 absolute deadline；environment factory 升为 `learning-production-docker-environment-factory-v10` / `41e57441241673f764439e5d9161c007df7e293aeb025f47ac5e967aad1b736e`，不改变 1800/600/90 协议。Claude 的 safe parser observability 将 rejection 固定为 event schema、session identity、tool action schema、result cardinality/status 与 model-turn count；真实冻结-image debug probe 以 authoritative request cap=2 重现 exactly 2 admitted / 2 trusted / success subtype / error flag / nonzero 的边界，先封存 `result_status_invalid`，随后 RED→GREEN 证明只有 transport-owning exact request-cap exhaustion 才接受该 bounded completion；无 cap proof 的同形 envelope 仍 fail closed。diagnostic adapter 升为 `learning-diagnostic-handle-adapter-v12` / `55e947eb32b7f11330db1e260d5c8eb3cf28c774b5f66ba04cbd2662f9abe8e0`。相邻 production/learning suite 为 160 passed。Claude/Codex source 均直接 READY，未执行 recovery；fresh diagnostic/capture completion measured durations分别为 Claude `3.247602 / 3.904498` 秒、Codex `5.481517 / 2.486343` 秒，四份 canonical evidence SHA-256 分别为 `593ab516e3ab08fd6da9c25061e2ffb0089c8c196a8dea805a0b5057c8643923`、`ec621c4ad572f2cdf36191880446f8f6f5b6fdf46e67745930f8c2bd173c69a6`、`7709efc08dfd3dba55afaf5ab963d53957ae9f2457a52823f5b839ff976e5a34`、`d8831f40d7439d5f812b6e4aeab76f83cbc7266d45c67744f747af8f7c3f811a`；两份 deadline-cancellation evidence SHA-256 为 Claude `ab61cba5048b4c5338db7a176b4ccbbb392c50d929c1a1fc1fbaf15614d3e82b`、Codex `f30bc93de1d52b4d7096bfa5656a342ec27bbe275f15f61b8c49397bdb58debc`。两次 canonical build byte-identical、decode/re-encode 与 current admission 通过；新 no-dispatch manifest 位于 `artifacts/learning-v1/fresh-probes-20260808T162003Z-v12-v10-no-dispatch/current-manifest-v12-v10/`，为 `238927` bytes、SHA-256 `24a7124bb338ebf6fcbebf2f12aab89abc8a671279486e4978d908b1534a6211`，仍绑定 exact 24 runs / 270 positions、Claude/Codex 各 12-run FIFO lane、per-lane 1 / global 2、冻结 Agent image 与 12 evaluator images、`formal_score_allowed=false`，未 dispatch。全程没有 H2、image rebuild/retag、push 或 raw credential/provider/private evaluator/candidate payload 持久化；旧 authorization 已消耗，新 exact bytes 需要新的明确授权 | 2026-08-08 |

| D118 | 用户授权 `239468` bytes、SHA-256 `5bb389bb580c59aa054b0b4266b4bd4613887645d2ae6e6cdf605aaabcaff0e1` 的 exact learning-v1 production manifest 后只 dispatch 一次，authorization 随即消耗。结果为 24 planned / 2 started / 1 LearningSequenceFinished / 1 Partial / 22 NotStarted、6 个 completed positions（2 Solved / 4 ordinary Unsolved）、0 dispatcher failure；Claude / FeatureBench-Pandas / none 完成全部 3 positions，Codex / SymPy / AI Wiki 在完成前三个 positions（2 Solved / 1 ordinary Unsolved）后于 position 4 封存 `position_close_unproven`。没有生成 LearningExperimentReport 或 score，`formal_score_allowed=false`。公开 close 证据为 `usage_sealed` / `response_stream_incomplete`，Agent close `0.848091` 秒、finalization `1.862348` 秒、memory cleanup `0.018670` 秒、environment close `0.001846` 秒、总 close `2.730955` 秒；credential destruction 与 isolation 已证明。payload-free journal 显示 Attempt 2 已形成 exact `model_response_completed`、`agent_session_turn_completed` 与 process exit-zero，但同一 provider transport 的 HTTP chunk stream 随后不完整，旧 sidecar 因而拒绝 usage seal；safe Partial 关闭后续 admission，并允许正在运行的 peer Claude run 完成。确定性 RED→GREEN 使用 synthetic TLS provider 重现“完整 Codex `response.completed` SSE 后缺 HTTP chunk terminator”，修复仅在未被 earlier parser failure 污染、expected model 精确匹配、terminal status 为 completed 且 usage 含合法非负 input/output token 时接受该 terminal proof；`response.in_progress`、缺 usage、model drift 或 earlier poison 仍 fail closed 为 `response_stream_incomplete`。sidecar SHA-256 为 `39fb86ada43a085e2a294b430ff7aeaed9d95b761f65a47f70f9c1818826af8e`，environment factory 升为 `learning-production-docker-environment-factory-v11` / `bbd236f81df6b10f26dc8b45cfa0f29c5e2c343bc79faff33f9012560580b438`；fresh runtime evidence schema 升为 v2，并在 evidence、runtime binding、manifest 与 admission 全链路绑定 exact sidecar source SHA。本轮完整 sidecar contract 69/69、current admission/probe/adapter/planner/dispatcher 47/47 通过；另有 42 个历史 frozen production source-closure mismatch 按约束保持 fail closed，未修改历史 lock 或 image。Claude/Codex source 均直接 READY generation 161 / 248，未执行 recovery；fresh diagnostic/capture completion measured durations分别为 Claude `3.373823 / 4.363813` 秒、Codex `3.125049 / 2.472505` 秒，四份 canonical evidence SHA-256 分别为 `83a20304eb1374330d904f080eb1191c89724c932b0dc0f5f4afc6b686da732f`、`df8207ee1899d3033148b4e3b4f112cfd8753bbc0c85ad3fbf0c4c4de8f9a990`、`f040bdf046127611b4446475070eca6e34d485332909fedbaba848ab6ab02a1b`、`893b0dcba4208eb7627bbaad9f2b9b72fe31a41bca6d7c641c681dd7b90ca1d0`；两份 deadline-cancellation evidence SHA-256 为 Claude `c588cc8488b7a249105b841e322b6a0efc9fb81a5931e12c03364f6c09efad1e`、Codex `c67207eb75edd0b7c2ae84002581fff623cf5dda0fa2430d000dd68dd3cd9b9e`。两次 canonical build byte-identical、decode/re-encode 与 current admission 通过；新 no-dispatch manifest 位于 `artifacts/learning-v1/fresh-probes-20260809T105935Z-v12-v11-sidecar-v2-no-dispatch/current-manifest-v12-v11-sidecar-v2/`，为 `239468` bytes、SHA-256 `162b2b62668b3192a729f4a8a965349a6c70d69949ed66d2b9f6af58637b526e`，继续绑定 exact 24 runs / 270 positions、Claude/Codex 各 12-run FIFO lane、per-lane 1 / global 2、冻结 Agent image 与 12 evaluator images、`formal_score_allowed=false`，未 dispatch。全程没有 H2、image rebuild/retag、push、raw credential/provider/private evaluator/candidate payload 读取或持久化；旧 authorization 已消耗，新 exact bytes 需要新的明确授权 | 2026-08-09 |

| D119 | 用户授权 `239468` bytes、SHA-256 `162b2b62668b3192a729f4a8a965349a6c70d69949ed66d2b9f6af58637b526e` 的 exact learning-v1 production manifest 后，preflight 重建 byte-identical、current admission 通过、artifact/transient roots 均为新路径，Claude/Codex project source 直接 READY generation 167 / 254，随后只 dispatch 一次且 authorization 消耗。结果为 24 planned / 2 started / 1 LearningSequenceFinished / 1 Partial / 22 NotStarted、6 个 completed positions（2 Solved / 4 ordinary Unsolved）、0 dispatcher failure；Claude / FeatureBench-Pandas / none 完成 3/3（0 Solved / 3 ordinary Unsolved），result seal `82bf7788c0ddd58df8bb912884df4b746debf59c130aa246b8f513fdf5fb49c1`；Codex / SymPy / AI Wiki 完成前三个 positions（2 Solved / 1 ordinary Unsolved），position 4 Attempt 3 在 exit-zero、exact thread/turn completion 后封存 `diagnostic_agent_execution_failed`，result seal `3c81a48111c4142ffba808f240b9b11997eab13a4dd6a3d2c19ae86040eede26`。safe Partial 只关闭新 admission，Claude peer 继续完成；没有 report 或 score，`formal_score_allowed=false`。Codex close 全部安全：Agent close `0.000007` 秒、finalization `1.051222` 秒、memory cleanup `0.734260` 秒、environment close `1.093697` 秒、总 close `2.879186` 秒，credential destruction、isolation、reap 与 drain 均证明；transient root 删除，managed container/volume/network 均为 0。payload-free trace 对比证明 position 4 Attempts 1/2 各有 exact session/turn completion、0 unknown event 且 parser 成功；Attempt 3 有 6 个 `agent_session_unrecognized_event_observed`、无 malformed event、exact session/turn completion 与 process exit-zero，随后唯一 terminal rejection 为 `agent_adapter_output_parse_failed`。冻结 image 与 host 均为 Codex CLI `0.144.1`；OpenAI 官方 exact tag `rust-v0.144.1`（commit `44918ea10c0f99151c6710411b4322c2f5c96bea`）的 `exec_events.rs` 证明 wire schema 包含工具 `collab_tool_call` 与非工具 `error`，而本地 allowlist 恰好遗漏二者。两个确定性 RED 分别重现 collab item 导致 parser rejection 与 payload-free projector 把其错误归为 unknown；修复后 collab started/updated/completed 以 item id 去重计为一个 tool action，`error` 不计 tool action，其他未知 item 继续 fail closed，并以 `tool_action_schema_invalid` 公开分类。diagnostic adapter 升为 `learning-diagnostic-handle-adapter-v13` / `a2ba49312d2f1cc68fd1c8ed0b03fba04ec896493d3a7820b45daa8783873b5f`，environment factory 升为 `learning-production-docker-environment-factory-v12` / `deda42955c6ab630d7128c214b6316626f8e2bdb07b7473c3931bd7a70558dff`；focused RED→GREEN 50/50、扩大 learning/production regression 190/190 通过。旧 v12 fresh evidence 按预期以 `fresh runtime evidence adapter profile drifted` 拒绝；尚未获得并运行新 v13 provider probe，也未生成或 dispatch 新 manifest。全程没有 H2、image rebuild/retag、push、raw credential/provider/private evaluator/candidate payload 读取或持久化 | 2026-08-09 |

| D120 | 用户授权仅在必要时执行 Claude/Codex credential recovery，连续运行 diagnostic、capture completion 与 capture deadline-cancellation phase-specific fresh runtime evidence probes，绑定 diagnostic adapter v13 与 environment factory v12，并生成但不 dispatch 新 exact learning-v1 manifest；明确禁止 H2 与 BenchmarkRun。两项 project source 起始均直接 READY generation 182 / 268，因此没有 recovery、repair、enrollment 或 UI。Claude diagnostic/capture completion measured durations 为 `4.895901` / `4.474836` 秒，canonical safe evidence 为 `1232` bytes / `223da2f834207ce4fb0ddbb640b2e78269f4e70bafc5d9f55e42f8bd2c20f0c7` 与 `1222` bytes / `a4e9b4269142e5ad5d1a776704ca7114828da14d4b53b997887825bf10adf67b`；20 秒 cancellation evidence 为 `1354` bytes / `77bac08cfe2eb032e809457ff632544c7a4abcb23d481fd5e26103d549c220da`，21 条 activity、1 条 trusted progress，cancel/stop/reap/drain 全部 completed。Codex diagnostic/capture completion 为 `2.749838` / `2.006464` 秒，safe evidence 为 `1260` bytes / `a95030668aa6a6c4d970665d1b2d1617f980b349dd70f6d10f8343d6aec1cc45` 与 `1247` bytes / `6285b1511013718943a70f5d7e56a8107555112abe107e137c686765fdc621f3`；20 秒 cancellation evidence 为 `1337` bytes / `9d3e8e04532c9e4fd649533a7c276f94cfb70d75526b04c5e96a5516cf8b82ab`，12 条 activity、0 条 trusted progress，四步同样 completed。两者均证明 write grant revoked、process quiescent、streams drained，且 credential/provider payload 未持久化；四份 phase evidence 到期于 `2026-08-10T22:46:03Z`。两次 canonical build byte-identical，decode/re-encode、written-file seal 与 current admission 均通过；新 no-dispatch manifest 位于 `artifacts/learning-v1/fresh-probes-20260809T224603Z-v13-v12-no-dispatch/current-manifest-v13-v12/production-manifest.json`，为 `239468` bytes、SHA-256 `cae80fa975524fa1eaa0fbd89edf762f6b78b0d7243d6e98bcdee30676b4b43e`，绑定 24 runs / 270 positions、Claude/Codex 各 12-run FIFO lane、per-lane 1 / global 2、冻结 Agent image `a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`、12 evaluator images、diagnostic v13、capture v7、session-close v4、position-source v11、environment factory v12 与 safe-writer v7；`production_execution_admitted=true`，`formal_score_allowed=false`。probe 后 source 为 READY generation 188 / 274，transients 已删除，managed container/volume/network 为 0；artifact tree 没有 dispatch/status/run 产物，确认未 dispatch。全程没有 H2、BenchmarkRun、image rebuild/retag、push、raw credential/provider/private evaluator/candidate payload 读取或持久化；该 exact manifest 必须等待用户对其 SHA-256 的新明确授权才可 dispatch | 2026-08-10 |

| D121 | 用户授权 `239468` bytes、SHA-256 `cae80fa975524fa1eaa0fbd89edf762f6b78b0d7243d6e98bcdee30676b4b43e` 的 exact learning-v1 production manifest 后只 dispatch 一次，authorization 随即消耗。最终为 24 planned / 5 started / 3 LearningSequenceFinished / 2 Partial / 19 NotStarted、25 completed positions（5 Solved / 20 ordinary Unsolved）、0 dispatcher failure；没有 LearningExperimentReport 或 score，`formal_score_allowed=false`。Claude / FeatureBench-Pandas 的 none 与 AI Wiki 各完成 3/3，均 0 Solved / 3 Unsolved，public seals 为 `6751a1b077f020e82bde185bc67530996c7b4da60f033a19fb0170c4910d0225` 与 `6e3ca40f3d2d17e0d65bb463fdc14a75b5fc70220da17d00615f67209c3c7dbd`；self-improvement 在首 position 封存 `position_close_unproven`，finalization、environment close 与 credential destruction均完成，但旧 v7 writer 只证明 memory cleanup / isolation=false，未保留 cleanup subreason，public seal 为 `7492e46df5264b9e184cc01b1689479bd7da02ebadb3b653fba0ecb71272fd3c`。Codex / SymPy / AI Wiki 完成 10/10（3 Solved / 7 Unsolved），seal `06d99a20f6e6c46908c5126447d950b9030f35720aba4a7f3b1ed2d7151dffb4`；self-improvement 完成前 9 positions（2 Solved / 7 Unsolved），第 10 position Attempt 1 在 7 次 trusted completion、exact session turn completion 与 process exit-zero 后出现 `agent_process_observation_failed` 并封存 `diagnostic_agent_execution_failed`，close/finalization/memory/environment/credential/isolation 全部安全，seal `9746fd6ce4848497e9f9da344f914275059bb0c28facd9d0b4e3b8f02362a15f`。现有 v12 journal 只保留 aggregate observer failure，无法事后确定 loop、stop/join、final drain 或 session-projector finish 子阶段；transient 已删除，managed container/volume/network 为 0。cleanup diagnosis 以确定性 RED 证明旧 evidence schema 丢失 subreason，并排除 managed self-improvement surface 的普通 direct-write drift；真实冻结 ReferenceSolutionAgent/Pandas self-improvement 3/3 close diagnostic 通过。修复为 failed cleanup 增加 canonical payload-free typed subreasons，mount detach 仅在原 cleanup deadline 内最多重试一次，reconcile 不重试；position source / safe writer 升为 `learning-production-position-source-v12` / `47a04161a43c109fc9d0de1f609a462e0780758f93c4c8c1b47ed82bfaf11ca9` 与 `learning-production-safe-artifact-writer-v8` / `df92c4989ec07fcd9fc384a03d97d780fecf9c11a15bc0ef09e7cc7f3b5c9626`。observer diagnosis 的 RED→GREEN 增加四个 payload-free first-failure stage，并把 read-only cursor-bound control transport/command failure 改为原 Agent deadline 内最多 3 次 idempotent read；JSON/schema/binding/history/evidence failure 仍首次 fail closed。environment factory 升为 `learning-production-docker-environment-factory-v13` / `ad39dc06bbeb85484690797d71f4f56093ef5843c61695d674ede7d78de5cf22`。close source suite 为 95 passed / 1 opt-in skipped，扩大 learning/production suite 235 passed / 1 opt-in skipped，observer/gateway/sidecar 相邻 suite 239 passed，compile 与 diff check 通过。一个中间 no-dispatch manifest `32a3d430…ce3f7` 因随后 environment v13 改动失效，未 dispatch；D120 phase evidence 仍通过 current admission，新两次内存 build byte-identical、canonical round-trip 与 written seal 通过，current no-dispatch manifest 位于 `artifacts/learning-v1/post-observer-fix-20260810T064833Z-diag-v13-env-v13-source-v12-writer-v8-no-dispatch/current-manifest/production-manifest.json`，为 `239468` bytes、SHA-256 `2f487bc80009419fd217b932b2d324d30699c421c7ef862f0bc6b24e342faa74`，绑定 24 runs / 270 positions、每 lane 并发 1 / global 2 且 `formal_score_allowed=false`；未 dispatch。全程没有 H2、额外 provider probe、credential recovery、image rebuild/retag、push、raw credential/provider/private evaluator/candidate payload 读取或持久化；继续 execution 需要用户对该新 exact digest 的明确授权 | 2026-08-10 |

| D122 | 用户授权 `239468` bytes、SHA-256 `2f487bc80009419fd217b932b2d324d30699c421c7ef862f0bc6b24e342faa74` 的 exact learning-v1 production manifest 后只 dispatch 一次，authorization 随即消耗。结果为 24 planned / 3 started / 2 LearningSequenceFinished / 1 Partial / 21 NotStarted、13 completed positions（2 Solved / 11 ordinary Unsolved）、0 dispatcher failure；未形成 exact cover，因此没有 LearningExperimentReport 或 score，`formal_score_allowed=false`。Claude / FeatureBench-Pandas / none 完成 3/3（0 Solved / 3 Unsolved），public seal `0a2ba73b864b1be2ad056e8c7a383ec21577497c0841785bdee68850efe20741`；AI Wiki 在首 position 封存 `diagnostic_agent_execution_failed`，payload-free journal 的 terminal kind 为 `agent_adapter_result_cardinality_invalid`，并在同一 position/Attempt 观察到两次成功 result 投影，public seal `c9a3dd98cf11d8ce6298da57060c2489b68f62ff825ec3524d897f9d64930279`。该 Partial 的 Agent close、finalization、memory cleanup、environment close、credential destruction、isolation、reap 与 drain 全部安全，总 close `2.855983` 秒。Codex / SymPy / AI Wiki 完成 10/10（2 Solved / 8 Unsolved），public seal `72095dbf26f50af51086b88bb5322b092be9a505b43e3ea0b60dc3a8abcefd15`。transient root 已删除，managed container/volume/network 为 0，冻结 Agent image 与 evaluator images 未修改。retained production journal 只能证明同一 Attempt 有两次成功 result 投影后触发 cardinality rejection；因 raw provider result 按协议不保留，不能事后证明两个对象逐字段相同。确定性 RED→GREEN 证明的是安全 parser 边界：构造出的字段完全相同 replay 可折叠，任何 divergent second result 仍以 `result_cardinality_invalid` fail closed。因 parser 同时服务 diagnostic 与 capture，bindings 升为 `learning-diagnostic-handle-adapter-v14` / `e446cdcd77b2c593c0052016182b9d7670774c4667d4b26c277ef54415469786` 与 `learning-capture-operation-adapter-v8` / `e74d4b7e6516425ab29699ca44cf7c28923ded6fe0175ac1f2fa9848f7d4ba8b`；environment factory 保持 v13。Claude adapter 18/18，扩展 production/learning suite 164 passed / 1 opt-in skipped，相邻 suite 63/63，compile 与 diff check 通过。旧 phase evidence 按 adapter profile drift 失效；没有执行新 provider probe、credential recovery、H2、第二次 dispatch 或 image rebuild/retag，也没有生成新 manifest。下一步必须先取得绑定 diagnostic v14 / capture v8 / environment v13 的 Claude/Codex diagnostic、capture completion 与 capture deadline-cancellation fresh evidence，才能生成但不 dispatch 新 exact manifest | 2026-08-10 |

| D123 | 用户要求直接开始 D122 的下一步，因此执行 Claude/Codex readiness、diagnostic、capture completion 与 capture deadline-cancellation fresh probes，并生成但不 dispatch 新 exact manifest；不运行 H2。两项 source 起始均直接 READY generation 239 / 406，因此没有 credential recovery、repair、enrollment 或 UI。Claude diagnostic/capture completion measured durations 为 `6.211965` / `5.221582` 秒，canonical safe evidence 为 `1232` bytes / `e6804ad350ff5c69e076d9011e0e6b9663dcc82ae956648da0c09ddce4b7a35c` 与 `1222` bytes / `519f9e3049e38c1e87dd9c9877b8f810164ebb1397512043f11c79aca45d390a`；20 秒 cancellation evidence 为 `1355` bytes / `669e9135578b252ebacce654131c9c2df9a610b86a8414784c9f370191941c1f`，21 条 activity、1 条 trusted progress，cancel/stop/reap/drain 全部 completed。Codex diagnostic/capture completion 为 `4.332051` / `2.152249` 秒，safe evidence 为 `1260` bytes / `b1f70500e7bc2996a5ab602d7713c59396268182c5cd440998075ffa36d94293` 与 `1247` bytes / `81dc4371769c8f54928e7352e397c8c4aa042b1fd8000eb5fcf5ce4a806c6dbb`；20 秒 cancellation evidence 为 `1336` bytes / `9e2d230d7ac71d1633f85cf1ee85654c1855898cbf4db0b321a230ee0b469f16`，12 条 activity、1 条 trusted progress，四步同样 completed。两者均绑定 diagnostic v14 / capture v8 / environment v13，证明 write grant revoked、process quiescent、streams drained，且 credential/provider payload 未持久化；Claude evidence 到期于 `2026-08-11T12:21:06Z`，Codex 到期于 `2026-08-11T12:22:16Z`。两次内存 build byte-identical，decode/re-encode、written-file seal 与 current admission 均通过；new no-dispatch manifest 位于 `artifacts/learning-v1/fresh-probes-20260810T122034Z-v14-v8-v13-no-dispatch/current-manifest/production-manifest.json`，为 `239468` bytes、SHA-256 `1d1231f259eedc111ed489c4b906fb6b6a227b4e0f5f4a00f27a6959ea5c1339`，绑定 24 runs / 270 positions、Claude/Codex 各 12-run FIFO lane、per-lane 1 / global 2、冻结 Agent image与 12 evaluator images、`production_execution_admitted=true`、`formal_score_allowed=false`；未 dispatch。probe 后 source 仍为 READY generation 245 / 412，transient root 已删除，managed container/volume/network 为 0。全程没有 H2、BenchmarkRun、image rebuild/retag、push、raw credential/provider/private evaluator/candidate payload 读取或持久化；该 exact manifest 必须等待用户对其 SHA-256 的新明确授权才可 dispatch | 2026-08-10 |

| D124 | 用户授权 exact learning-v1 production manifest `1d1231f259eedc111ed489c4b906fb6b6a227b4e0f5f4a00f27a6959ea5c1339` 后只 dispatch 一次，authorization 随即消耗。最终为 24 planned / 3 started / 2 LearningSequenceFinished / 1 Partial / 21 NotStarted、12 completed positions（2 Solved / 10 ordinary Unsolved）、0 dispatcher failure；没有 complete cover、LearningExperimentReport 或 score，`formal_score_allowed=false`。Claude / FeatureBench-Pandas 的 none 与 AI Wiki 各完成 3/3，均 0 Solved / 3 Unsolved，public seals 为 `38fff9e62d340a56eae38b54c8c763c43944b3ca026943b55339a4518a243089` 与 `aa684cc01a825ae312f38c2517e5dda09cab080c981499ff302d1d86bf724452`。Codex / SymPy / AI Wiki 完成前 6 positions（2 Solved / 4 Unsolved），position 7 Attempt 3 在 600.005 秒封存 `diagnostic_no_progress_stopped`，public seal `334a75cbdcec9b937ec60ac36b598c66aca62aa74c8b569b927a50be7d0af70f`。payload-free 对比证明 Attempts 1/2 约 248.557 / 259.141 秒内各有 29 / 23 个固定 Codex JSONL completion 并 exit-zero；Attempt 3 约 7 秒观察到一次 model-response failure，之后只有每分钟 process-running 与约每 180 秒 coarse output heartbeat，直至 600 秒都没有新的 model、tool 或 turn completion。故 600 秒 semantic no-progress stop 正确，普通 output/running 继续保持 untrusted；把它们加入 trusted 会掩盖真实停滞。四步 revoke/stop/reap/drain 全部完成，finalization `1.068512` 秒、memory cleanup `0.715473` 秒、environment close `1.179188` 秒、总 position close `2.963173` 秒，credential destruction 与 isolation 均证明，transient 删除且 managed container/volume 为 0。整张 matrix 中断的直接原因是旧 dispatcher 对任意 Partial 永久关闭全局 admission，即使 close 已 continuation-safe。确定性 RED→GREEN 将 dispatcher 升为 `learning-production-two-lane-dispatcher-v4` / `17bfc7f253701d75fd6787a8d4ffbf2965cb84295c309dc8251e0d28bd69cec4`：continuation-safe Partial 先阻止新 run start，只有 emergency cleanup、result/status publication 与 transient removal 全部成功后才重开 gate 并继续两条 FIFO lane；unsafe Partial 仍永久关闭 admission，任何 cleanup/publication/isolation failure 仍 emergency-cancel in-flight work。status lane validator 相应允许 sealed Partial 后继续 completed/partial，仍要求剩余 run 是严格 NotStarted suffix；存在任意 Partial 时 report 条件不变，绝不生成 report/score。核心 tests 3/3、dispatcher/status 39/39、扩大 learning regression 284 passed / 1 opt-in skipped、邻接 unit 65/65、sidecar integration 69 passed / 2 Docker-environment skips，compile/diff checks 待最终 manifest 生成前执行。未运行 H2、credential recovery、新 provider probe、image rebuild/retag 或 push，也未读取/持久化 raw credential/provider/private evaluator/candidate payload；旧 manifest 不得复用，下一次 dispatch 必须绑定 dispatcher v4 的新 exact bytes 并取得新的精确授权 | 2026-08-11 |

| D125 | D124 只改变 host dispatcher/status partition，不改变 diagnostic v14、capture v8、environment v13、冻结 Agent/evaluator images 或 provider phase contract，因此没有额外运行 credential recovery 或 provider probe；D123 的四份 phase evidence 在实际 build 时仍 current。固定 `2026-08-10T23:36:00Z` created-at 后两次内存 build 字节相同，decode/re-encode、written-file byte-count/SHA-256 与实际当前时间 admission 均通过；new no-dispatch manifest 位于 `artifacts/learning-v1/post-safe-partial-dispatch-v4-20260810T233600Z-no-dispatch/current-manifest/production-manifest.json`，为 `239468` bytes、SHA-256 `342c3dd39ae6bcbe0f767006201a3cb94c63e89eb85d42155a17f38471887795`，绑定 dispatcher v4、exact 24 runs / 270 positions、Claude/Codex 各 12-run FIFO lane、per-lane concurrency 1 / global 2、冻结 image 集合、`production_execution_admitted=true` 与 `formal_score_allowed=false`。Claude evidence 到期 `2026-08-11T12:21:06Z`，Codex 到期 `2026-08-11T12:22:16Z`；artifact tree 只有该 manifest，没有 dispatch/status/run 文件。compile 与 diff check 通过，Black/Ruff 未安装；本轮未运行 H2、BenchmarkRun、OAuth、image rebuild/retag 或 push。该 exact manifest 未 dispatch，必须取得对该新 SHA-256 的精确授权后才能执行 | 2026-08-11 |

| D126 | 用户授权 `239468` bytes、SHA-256 `64906b6721ffe1f241212022e6ca2990c96be6558dd67ee6b07f85c343b83182` 的 exact learning-v1 production manifest 后只 dispatch 一次，authorization 随即消耗；public root 为 `artifacts/learning-v1/production-64906b6721ffe1f2-dispatch-1`。终态为 24 planned / 8 started / 4 `LearningSequenceFinished` / 4 `Partial` / 16 `NotStarted`、35 completed positions（12 Solved / 23 ordinary Unsolved）、0 dispatcher failure；无 exact cover、report 或 score，`formal_score_allowed=false`。Claude FeatureBench-Pandas none / AI Wiki / self-improvement 均完成 3/3 且 0/3 solved，seals 分别为 `2fbf89dc1673df54681cb4a3f3e0cdaf879fbd6bfa6edafd297dd4a1fbe12170`、`fdcbdf107f36320c2d071fa59cbd82e6ad8a1376b0aef19d6c3557db194ccf44`、`d7a9b9daa9e4aaeb44250a42978128221241d0e5df4125db487bc02a7a96dc59`；Claude Django self-improvement 完成前 5 个且 5/5 solved，position 6 因 `position_close_unproven` Partial，seal `29988cdd397291b4c7e879c7098ba76db33f658fd9a2f23bc5817e28b25acf57`。Codex SymPy AI Wiki 与 none 均完成前 5 个（2/5 solved），position 6 各以 `diagnostic_no_progress_stopped` 安全 Partial，seals 为 `397de02fa67f37273fec6101bdbaffbeb4ae4347d78858137890ebc724e6590c` / `0372a80beeffad8a70225de3f57d105af4267719d680ad67d7ef019f3ffe7ca4`；SymPy self-improvement 完成 10/10（3/10 solved），seal `fbc0c1a985159331fdee101f0fbd2653bba27108371c4105157230b3e59ce6c7`；Codex FeatureBench-Pandas self-improvement 完成 1 个 ordinary Unsolved 后 position 2 `position_close_unproven`，seal `cef0dc6127ff41ce61c2de30f93c61bb4abc4ea3c67ae7ccf9eb5f795ff93440`。payload-free retained evidence 确定了两个根因：一是 worker 已结束并留有合法 `AgentPhaseClosePartialRecord` safe prefix，但 control adapter 只读取 full phase seal，错误地把 stop/reap/drain 投影为 unproven；二是 `usage_sealed` 的 model-observation 拒绝触发 force-close 后，finalization 与 mount detach 仍要求 QUIESCENT，形成 `environment_phase_enter_failed` / `mount_detach_failed` 次生级联。RED→GREEN 修复只按 partial operations 投影 process stop、zero-count quiescence 与 all-stream drain，保持 REVOKING grant 的 revoked=false；已证明 environment destruction/integrity 后 mount detach 作为幂等确认；dispatcher 仅在 process stop/reap/drain、memory cleanup、environment/credential destruction 与 isolation 全部为真时允许 scoreless Partial 后续 run，绝不把 terminal grant/finalization/protocol close 改为 true。sidecar 把 aggregate model-observation rejection 分解为 allowlisted payload-free subreason。current bindings 为 diagnostic v16 / `2b3a863fa9ecee6bc597b27ff907cf636ee60e648105539cf4fb1cc60ffb73b3`、capture v9 / `1b3f50313092432ee846ac80efb61c41423f3204f4e6d436bc6d72c74abdcabb`、position source v14 / `b044a1070c0d21b28ef24029df6851fc51911fe2a066a2a301ec84db935845a9`、environment factory v15 / `d5a600f466653e3a4a6be6b49a41ac07b5d537741a8a694671d3dd66ca1512e7`、dispatcher v5 / `f08563f3084b9213d04d001169a08b310150c63c314288328a8287ef7acf7549`、sidecar `a341654a76b96af1dd87c20175924ad7b2988183533e6c54ee1fbe97eace7e7a`；evaluator v2 不变。focused adapter/Docker/source/dispatcher/sidecar/learning-core/runtime/admission suites 分别为 25/25、80/80、98 passed / 5 opt-in skipped、14/14、70/70、107/107、94/94、13/13。首轮 combined unit/integration 为 2681 passed / 8 skipped / 73 failed：1 个 source-closure 漏列 `agent_session_trace.py` 的真实 failure 修复后通过；4 个 real-Docker failure 确定为测试专用 1/2 秒 control budget 与 daemon create/start 延迟耦合，保持真实 Docker 集成并把 30 秒 hang fixtures 改为 10 秒 invocation / 25 秒 phase、mount test 改为 10 秒 environment test budget 后，完整 Docker integration file 15/15；剩余 68 个是当前 host source/evidence 与冻结 image/历史 runtime lock 的预期 fail-closed drift，未更新 lock。未运行新 provider probe、credential recovery、H2、第二次 BenchmarkRun dispatch、image rebuild/retag 或 push；未读取或持久化 raw credential/provider/private evaluator/candidate payload。旧 fresh evidence 与 manifest authorization 均失效/消耗，下一步需先取得绑定 current contracts 的 Claude/Codex diagnostic、capture completion 与 capture deadline-cancellation fresh evidence，再生成但不 dispatch 新 exact manifest | 2026-08-15 |

| D127 | 用户授权 `239468` bytes、SHA-256 `5123b67fcd69914643755d0a643d324b67119dd3ccdda7b6b6d6abadb169c91f` 的 exact learning-v1 production manifest 后只 dispatch 一次，authorization 随即消耗；public root 为 `artifacts/learning-v1/production-5123b67fcd699146-dispatch-1`。终态为 24 planned / 17 started / 5 `LearningSequenceFinished` / 12 `Partial` / 7 `NotStarted`、91 completed positions（42 Solved / 49 ordinary Unsolved）、0 dispatcher failure；无 exact cover、report 或 score，`formal_score_allowed=false`。完成的是 Claude FeatureBench-Pandas 三种 method（均 3/3、0 solved）、Claude Django self-improvement（16/16、9 solved）和 Codex SymPy none（10/10、3 solved）。十二个 Partial 的 typed reasons 为 2 个 `candidate_snapshot_failed`、2 个 `position_close_unproven`、6 个 `diagnostic_no_progress_stopped`、1 个 `diagnostic_absolute_timeout_stopped` 与 1 个 `position_task_entry_failed`；unsafe task-entry boundary 关闭全局 admission 后留下 7 个 NotStarted，Partial/NotStarted 均未计分。payload-free deterministic reproductions 分别确认并修复四个根因：新 workspace 的 Git background maintenance 与 snapshot/cleanup 竞争；Claude 已开始的 provider response 被 cancellation 覆写为 synthetic status；冻结 CLI 已完成 tool result/item 未进入 trusted semantic progress；Django full-suite 可以不发现 CLI-addressable target。对应修复为 workspace local disable automatic maintenance；response status 与 cancellation 独立记账；仅把 harness-owned completed tool events 加入 600 秒 inactivity progress、继续拒绝 stream/output/running heartbeat且保留 1,800 秒 absolute ceiling；evaluator v3 对每个 addressable label 使用隔离 ordinal segment，要求 zero exit 和至少一个 parsed named result，不可投影 selector 仍用 full-run exact result key，missing/duplicate/zero-test 均 fail closed。真实冻结 ReferenceSolutionAgent 的 Django 16/16 完整验证 `8669.02s` 通过；production-learning 两-position prefix `735.69s`、fully-real legacy 两-position prefix `2082.37s`、single-real-evaluation diagnostic `401.09s` 也分别通过。high-risk regressions 333 passed / 5 expected opt-in skipped，post-v3 production gate 206 passed / 5 expected opt-in skipped，evaluator-v3 focused gate 61/61，compile/diff checks 通过，Ruff/Black/isort 本机未安装。current bindings 为 diagnostic v17、capture v9、evaluator operation v3 / `fe95fe0e09a25faf5b6ee49cd9decf5543680c437db3f2c613b3857dc6c5510c`、position source v14、environment factory v16、dispatcher v5 与 sidecar `569931fee81bf20103cd1e14d62700c6b32671d6e977cb9be2000526b27c33f2`；冻结 Agent/12 evaluator images 未 rebuild/retag/replace。旧 phase evidence 与所有已 dispatch manifest authorization 均 stale/consumed；未运行 H2 或额外 provider dispatch。下一次 production execution 必须先获得 current-binding Claude/Codex phase-specific fresh evidence，生成但不 dispatch 新 exact manifest，再对该唯一 digest 获取新的明确授权 | 2026-08-17 |

| D128 | 用户授权必要时 Claude/Codex credential recovery，随后连续执行 diagnostic、capture completion 与 capture deadline-cancellation fresh probes，绑定 diagnostic v17、capture v9、evaluator v3、position source v14、environment factory v16、dispatcher v5 与 sidecar `569931fee81bf20103cd1e14d62700c6b32671d6e977cb9be2000526b27c33f2`，只生成不 dispatch exact full manifest，禁止 H2。两项 source 预检已为 READY generation 889/964，因此没有 recovery、repair、enrollment 或 UI。Claude diagnostic/capture completion 为 `4.095890s` / `4.317508s`，safe evidence `1232` bytes / `e4ca32b60f3620b331f1e77bcab48c3bc3e813b19192ae43c8482c2310c0a574` 与 `1222` bytes / `5cd6a4d772e47f20132fd6807edbcd9ae4986927eaba68da7c011426f80ec721`；20 秒 cancellation evidence 为 `1355` bytes / `22037700b48c49bbd4bff7d5c43ee16802a519956b0799a3fa9859277f6d7200`，38 activity / 2 trusted progress，cancel/stop/reap/drain 全 completed。Codex diagnostic/capture 为 `2.653228s` / `2.002779s`，safe evidence `1260` bytes / `7f820373b6a1907e6ddaa9679f35d77a279203b3b84c943c55248a45b8c61552` 与 `1247` bytes / `ce2ef5b96b3c358bd11d3d336104f540d069f1ebbf3f3d22c9983fc6a6761429`；20 秒 cancellation 为 `1336` bytes / `1fcbfcecdda94117fbe651b34da320e66098a7215435efca7856c03d305a3906`，12 activity / 1 trusted progress，四步同样 completed。两者均证明 write grant revoked、process quiescent、streams drained 且不持久化 credential/provider payload；四份 phase evidence 到期 `2026-08-19T08:55:56Z`。两次 same-time build byte-identical，canonical round-trip、written seal 与 current-time admission 通过。新 no-dispatch manifest 位于 `artifacts/learning-v1/fresh-probes-20260818T085556Z-v17-v9-v3-v14-v16-v5-no-dispatch/current-manifest/production-manifest.json`，`239468` bytes、SHA-256 `07f19aeb9fe4bd9b413966c2eb7782d60dcd83b610e83b8630a9b8e5e1b9f948`，exact 24 runs / 270 positions，Claude/Codex 各 12-run FIFO lane、per-lane 1 / global 2，`production_execution_admitted=true`、`formal_score_allowed=false`。manifest 绑定 frozen Agent image、12 evaluator images、diagnostic v17 / `02eb5b7b0772b2be7b5f3eda17aaa5f647b39b89ae089904b0c3b937046b2599`、capture v9 / `1b3f50313092432ee846ac80efb61c41423f3204f4e6d436bc6d72c74abdcabb`、evaluator v3 / `fe95fe0e09a25faf5b6ee49cd9decf5543680c437db3f2c613b3857dc6c5510c`、position source v14、environment factory v16、dispatcher v5 与 current sidecar。managed container/volume 为 0，无 dispatch/status artifact；没有 H2、BenchmarkRun、image rebuild/retag 或 push。gateway budget 是无 finite money/token cap 的 `oauth_subscription_unlimited`，只能声明每 phase-attempt 100 model requests / concurrency 4，不能伪造美元上限；declared deadline 的双 lane 保守 wall envelope 约 35.2 天加 host overhead。probe authorization 已消耗，dispatch 必须取得对新 exact SHA-256 的明确授权 | 2026-08-18 |

| D129 | 用户明确授权 SHA-256 `07f19aeb9fe4bd9b413966c2eb7782d60dcd83b610e83b8630a9b8e5e1b9f948` 的 exact learning-v1 production manifest 后只 dispatch 一次，authorization 随即消耗；public root 为 `artifacts/learning-v1/production-07f19aeb9fe4bd9b-dispatch-1`。终态为 24 planned / 17 started / 9 `LearningSequenceFinished` / 8 `Partial` / 7 `NotStarted`、140 completed positions（78 Solved / 62 ordinary Unsolved）、0 dispatcher failure；`protocol_complete=false`，未生成 experiment report 或 score，`formal_score_allowed=false`。Claude 完成 FeatureBench-Pandas none/AI Wiki（各 3/3、0 solved）与 Django 三种 method（各 16/16；self-improvement/none/AI Wiki 分别 10/10/6 solved），Pandas self-improvement 为 0-position Partial，SymPy 三种 method NotStarted。Codex 完成 Django 三种 method（各 16/16；AI Wiki/self-improvement/none 分别 12/11/11 solved）与 Sphinx none（16/16、10 solved）；SymPy 三个 Partial 分别完成 5/5/7 positions，FeatureBench-Pandas 三个 Partial 分别完成 1/0/0，Sphinx AI Wiki Partial 完成 4 positions（2 solved），Sphinx self-improvement NotStarted。八个 Partial 的 public typed reason 均为空，禁止推断 private cause；Partial/NotStarted 均未计为失败或正式分数。公开 finalization 只保留 evidence byte-count/SHA-256 seals，没有投影要求的 diagnostic Attempts、fresh/reused evaluation、capture/write、N+1 recall/application 与 Agent/evaluation/capture/cleanup typed timings，因此这些字段保持 unavailable，不能生成 method performance ranking。transient root 已删除，managed container/volume 均为 0；没有 H2、image rebuild/retag/replace、历史 outcome 修改或 push | 2026-08-19 |

| D130 | D129 缺失的 sanitized observability 已用真实 builder 与 dispatcher publication 两个最小 RED 确认：`LearningCompletedRunCommitment` / `LearningPartialRunCommitment` 没有 projection 字段，且 dispatcher 的 `typed_failure_reason` 只接受 dispatcher failure，导致正常 `LearningSequencePartial.failure_code` 必然为 `null`；多 Partial 时顶层 `execution_interrupted` 还会掩盖各 run 原因。修复新增 payload-free `LearningRunObservabilityProjection`，逐 run 保留 diagnostic Attempt、fresh/reused evaluation、capture attempt、observed memory write、N+1 recall/application opportunity/observed counts，以及 Agent/evaluation/capture/cleanup 的 Measured/Reused/NotRun counts 与 measured seconds；Partial 另带 exact allowlisted `LearningPartialReason`。active candidate、supervisor-owned diagnostic stop interval、capture failure timing 与 typed close substages均纳入，但 schema 没有 evidence/session/tool identity、path、selector、assertion、output、free-form text、provider/evaluator payload、credential 或 candidate patch 字段。execution status 升 v2，并严格兼容 canonical historical v1 decode；mixed legacy/projected commitments fail closed，旧 D129 artifact 不修改也不能补造。production dispatch status 升 v2，dispatcher/safe-writer bindings 升 v6/v9。确定性 runner 复现验证 `diagnostic_no_progress_stopped` 为 600.0 秒、0 sealed Attempt、1 stopped Agent timing、cleanup 3 measured + 1 reused；`capture_deadline_stopped` 为 3 fresh Attempts 后 90.0 秒、1 capture attempt、0 observed write；另验证 `evaluation_operation_failed`、`position_close_unproven` 和 1/1/1 的 N+1 write/opportunity/recall/application 投影。相关 unit 107/107、dispatcher integration 14/14、compile 与 diff check 通过；一次合并回归中 Docker daemon 的 create/start/inspect/rm 超过 30 秒造成 1 failure + 8 fixture errors，同一 admission 随后 44.44 秒通过，余下 dispatcher 12/12 通过，因此未修改协议 deadline；失败遗留的精确 test-owned probe 已验证删除，最终 admission container 为 0。没有 provider probe、credential recovery、H2、BenchmarkRun、manifest 生成/dispatch、image rebuild/retag、历史 artifact 修改或 push。下一步必须先取得 current v6/v9 bindings 的 Claude/Codex fresh phase evidence，再生成但不 dispatch 新 exact manifest | 2026-08-21 |

| D131 | 用户要求继续 D130 的 next action 后，current frozen runtime 的 source 预检已为 Claude/Codex `READY` generation 1102/1270，因此没有 credential recovery、repair、enrollment 或 UI。diagnostic/capture completion fresh probes 均通过：Claude 为 `4.202678s` / `4.546728s`，canonical safe evidence 为 `1232` bytes / `055241bf61f4819660034386bbe8d9be45b77c06c41c589f2c17d30658560659` 与 `1222` bytes / `9313eadd8e40c7e5e463df1264119f38a8be0a90ae559cfc556a6ebbf30a739e`；Codex 为 `3.579014s` / `2.683999s`，evidence 为 `1260` bytes / `0d8efa5c94a7f7db3c277d85e50137ebe083924de03862e63698f134865525ff` 与 `1247` bytes / `cd171e0571dbf140a356b2775d1934f8097ed96b2e06c685d1255635468ea92c`。两项 20 秒 capture deadline-cancellation probe 也通过 cancel/stop/reap/drain、grant revoke、process quiescence 和 stream drain：Claude 为 45 activity / 2 trusted，`1356` bytes / `9365b8cae8c7d8de52feb198c37b18d89e9e47cf1b56a0c8ec20e43eb7b4a4ad`；Codex 为 12 / 1，`1338` bytes / `d00197902ffeffbc094fb7b20d83c2f7bde075f448879c025386d0e48d1f48e7`。两者均未持久化 credential/provider payload；四份 phase evidence 到期 `2026-08-26T09:51:29Z`。两次 same-time manifest build byte-identical，canonical round-trip、written seal 与 current-time admission 通过。new no-dispatch manifest 位于 `artifacts/learning-v1/fresh-probes-20260825T095129Z-v17-v9-v3-v14-v16-v6-writer-v9-no-dispatch/current-manifest/production-manifest.json`，`239468` bytes、SHA-256 `84143b7ee03ba1a884ddbd09203d9f85116a12385ae4fd59f47ad04da49334df`，exact 24 runs / 270 positions，Claude/Codex 各 12-run FIFO lane、per-lane 1 / global 2，`production_execution_admitted=true`、`formal_score_allowed=false`；绑定 diagnostic v17、capture v9、evaluator v3、position source v14、environment factory v16、dispatcher v6、writer v9、current sidecar、冻结 Agent image 与 12 evaluator images。managed container/volume、production-labelled volume 与 probe transient root 均为 0；未运行 H2、BenchmarkRun、image rebuild/retag、dispatch 或 push。只有用户对该 exact digest 的新授权且 evidence 仍 current 时才能 dispatch | 2026-08-25 |

| D132 | 用户授权 exact manifest `84143b7ee03ba1a884ddbd09203d9f85116a12385ae4fd59f47ad04da49334df` 后只 dispatch 一次，authorization 随即消耗。终态为 24 planned / 18 started / 6 `LearningSequenceFinished` / 12 `Partial` / 6 `NotStarted`，133 completed positions（70 Solved / 63 ordinary Unsolved），0 dispatcher failure；没有 complete cover、report 或 score，`formal_score_allowed=false`。Finished 为 Claude FeatureBench-Pandas none/self-improvement、Claude Django none/self-improvement、Codex Django none、Codex Sphinx AI Wiki。Partial typed reasons 为 6 `diagnostic_no_progress_stopped`、2 `diagnostic_agent_execution_failed`、2 `diagnostic_absolute_timeout_stopped`、2 `position_close_unproven`；6 个后续 Claude runs 因 unsafe close 为 NotStarted。两个 execution failure 的公开 trace 都在 session terminal completion 后记录 `gateway_observer_loop_failed` 再记录 aggregate observation failure；一个 close failure 是 memory reconciliation，另一个是 unproven diagnostic revoke 后 finalization enter failure。旧 evidence 没有再细一级的 cleanup/observer/Agent-close reason，因此禁止推断 root cause；transient 已移除，未生成正式 score | 2026-08-26 |

| D133 | D132 后按 root-cause-first 流程先补 observability 而未修改协议 timeout 或 observer 行为。cleanup record/close evidence 新增固定 `surface / kind / attribution / occurrence_count`，覆盖 contribution refusal/deadline/exception/invalid result/id mismatch 与 boundary refusal/deadline/exception/invalid result；diagnostic revoke 新增固定 Agent-close category/failed operation/allowlisted reason/completed-operation count，并贯穿 supervisor、live control JSONL、sequence evidence 与 reused position close。gateway observer stage 后再记录固定 untrusted reason：control transport、control protocol、activation poisoned、activity projection 或 unclassified；不保留 exception text、path、provider/evaluator payload、credential 或 candidate patch。真实 filesystem drift/boundary 注入分别证明精确分类；普通 memory write、冻结 Docker AI Wiki write/close 和 source-level reused lifecycle 均通过，排除了通用 durable write、冻结 image 和共同 Docker topology 本身。bindings 升为 diagnostic v18 / `fb531f6a0ebc7ecad90dd290cc0ccd37cac610c9cb402a1730577fae8c2e15b1`、position source v15 / `b98a385431e88998978b7d52e00ce4104b31045b4a28d2d8fc034ff4b5bc84e0`、environment factory v17 / `43d27949b27e6bbf9fdcd134b0602cf62daaecb0ed37bbe3a4677cdcde02ab12`、writer v10 / `c0a9e6a38e0ef563c0670ce38860231b9e98f83072ae6140e61db4a0168d6f38`；capture v9、evaluator v3、dispatcher v6 不变。聚焦/扩大回归为 149、327（6 skips）、126、38、358（6 skips）passed，真实冻结 Docker AI Wiki close 1/1 passed；一个 20ms 测试窗口在合并负载下失败一次、随后 isolated 5/5 passed，未修改 production deadline。旧 phase evidence 因 binding drift 失效；下一步需要新的 Claude/Codex diagnostic/capture completion/capture cancellation probes，随后才能生成但不 dispatch 新 exact manifest。未运行 H2、provider probe、image rebuild/retag、push 或历史 artifact rewrite | 2026-08-26 |

| D134 | D133 后以 exact production request cap 建立 gateway progress stress RED：100 个 policy-valid synthetic model requests 在首次 cursor read 前产生 400 个 payload-free events；旧 sidecar 把 256-event control page limit 同时当作整个未确认历史容量，第 257 个 event 被丢弃并永久令 `history_complete=false`，host 因而确定性拒绝为 control-protocol unsafe。修复把单页上限保持 256，同时把独立、仍有界的 Attempt history buffer 设为 4096；它覆盖当前正式 profile 在 100 requests、concurrency 4、7200 秒 phase 与 10 秒 activity cadence 下的 3280-event 上界，不改变 600/1800/90 秒 deadline、trusted-progress 集合、provider policy 或 frozen image。GREEN 精确分页为 256 + 144；第二个 RED→GREEN 要求 activation 在 Agent 启动前拒绝 calculated event bound 超过 4096 的任意 policy，防止未来 policy drift 静默重现 incomplete history；第三个 exact-boundary test 证明 100/4/7200 正式上界仍可 activation。gateway/Docker 回归 173 passed / 1 exact-image opt-in skip，learning supervision/admission/source 回归 406 passed / 6 opt-in skips，新增 capacity/gate focused 11/11 passed。sidecar 升为 `9ffac153ac50f9f28e548641bc343bd2d9e0925bae27b85418b616cf48b96e53`，environment factory v18 / `0be5dbf736da4a5a876f1306abfacc5ed2ace2a39ead7f00a2837dcf9e71e278`。由于 D132 旧 artifact 没有新 reason projection，该确定性缺陷不被倒推成历史 exception 的唯一根因；fresh run 若复发将公开 exact allowlisted reason。未运行 provider probe、H2、BenchmarkRun、image rebuild/retag、push 或历史 artifact rewrite | 2026-08-26 |

| D135 | 为逼近 D132 ordinal 6 的 exact Django position-13 AI Wiki cleanup 边界，冻结-Docker credential-free 复现从单个 Pandas position 扩展到 Django 前 13 个 positions。第一次运行明确证明 sequence/close 已全部 Finished，但测试 Agent 重写同一文件同一内容，只有首次 capture 的 memory hash 改变；该测试断言错误而非 harness failure。修正后每个 capture 使用 Attempt ID 单向 SHA-256 marker 写不同 durable memory file，13/13 capture 均观察到 memory mutation，13/13 reconciliation、cleanup、environment close与 isolation 全部证明，`LearningSequenceFinished`，耗时 `434.04s`；随后 managed container/volume/network 均为 0，邻接 10 tests passed。由此排除“冻结 image + AI Wiki 跨 position 累积到 13”本身作为充分原因，但不倒推旧 artifact 缺失的 task-specific failure kind；该 kind 仍须由 v15 position source 的 fresh run 观测。未运行 provider probe、H2 或 BenchmarkRun | 2026-08-26 |

| D136 | D134 capacity gate 后完整 gateway/Docker/current-learning admission 回归为 227 passed / 1 exact-image opt-in skip，compileall 与 diff check 通过，managed container/volume/network 为 0。只读 exact suite preflight 重新从 manifest 展开 4 repositories / 45 CodingTasks / 24 runs / 270 positions，两条 provider FIFO lanes、global concurrency 2 / per-lane 1；冻结 Agent bindings 与 12 evaluator commitments 对应 13 个 distinct local images，missing 0；credential-free protocol 保持 `production_execution_admitted=false`。secret-free Keychain readiness 为 Claude `READY` generation 1320、Codex `READY` generation 1588，无 recovery、repair、enrollment 或 provider call。current provider probes 必须绑定 diagnostic v18、capture v9、evaluator v3、position source v15、environment factory v18 / `0be5dbf736da4a5a876f1306abfacc5ed2ace2a39ead7f00a2837dcf9e71e278`、dispatcher v6、writer v10 与 sidecar `9ffac153ac50f9f28e548641bc343bd2d9e0925bae27b85418b616cf48b96e53`；旧 probe/manifest authorizations 均不能复用 | 2026-08-26 |

| D137 | 逐 manifest SHA 的一次性 authorization 会让每次 root-cause 修复、adapter seal 或 fresh runtime evidence 更新都产生新的 bytes，并把闭环调试变成反复人工 gate。新增 canonical `LearningClosedLoopAuthorization`：外层一次性 grant 绑定 suite bytes、完整 run/position/method/scenario 语义投影、lane 顺序与并发、冻结 Agent image、evaluator catalog 与 12 evaluator images；只允许 current fresh evidence 和通过现有 admission/dispatcher canonical checks 的 adapter seals 更新。内层 dispatcher 仍收到并比较每次实际 production manifest bytes 的 exact SHA-256。scope/deadline/model/image/catalog/lane/concurrency/formal-score 任一漂移均 fail closed；interactive enrollment、H2、image mutation、push 与 formal score 固定禁止，仅在必要时允许 existing-source credential recovery。4 个 RED→GREEN contract tests 覆盖缺失 grant、scope drift、fresh-evidence rotation 与 exact inner SHA，完整 admission file 12/12、compileall 与 diff check 通过。基于已消耗的 `84143b…` manifest 只生成未授权 standing-scope artifact `artifacts/learning-v1/closed-loop-authorization-20260827/authorization.json`，2269 bytes / SHA-256 `410e4ffcc405d00c73043886412746d1fa9236e8b752ae9c44d8915e6113f186`；它本身在获得一次 exact authorization 前不允许 dispatch。当前 Docker daemon socket 不可连接，因此真实镜像 integration admission 未运行；这不等于冻结镜像被删除，且未 rebuild/retag/replace image | 2026-08-27 |

| D138 | D137 外层 grant 原语已接成 crash-recoverable closed loop。provider work 前先校验 exact outer bytes，再静态绑定 suite hash、4 scenarios / 45 tasks、3 methods、24 runs / 270 positions、Agent cover、provider lane 唯一性、冻结 Agent image、evaluator catalog / 12 images 与 mechanism runtime；fresh manifest 仍通过完整 protocol-scope hash 和 current admission。append-only canonical journal 只记录 authorization/probe/manifest/dispatch/repair/complete stages、run counts、allowlisted typed reasons 与 timings domain，不含 raw provider/evaluator/candidate/credential data；非法 transition、同-cycle manifest drift、symlink、重启序列漂移和 complete 后 replay 均拒绝。dispatcher 返回 exact payload-free 24-run state cover，升为 v7 / `2865681c77f0c0e1ae1303ef11a4ded379da0f8081a428e24a6590bb292ba9fb`；controller 只在 all-Finished + report + no failure 时封存 complete，否则进入 typed repair。`memorylab learning-closed-loop` 在同一 standing SHA 下执行 probe→双构建 byte equality→manifest exact SHA→dispatch，public/journal/private roots 必须分离且留在 repo root，probe transient 在 manifest 封存后立即清理，dispatch-start 后不确定异常绝不自动 replay。controller/admission/application/CLI/contract focused tests 均通过（23、13、3、1、3 项相邻覆盖），credential-free gateway/admission 141 passed / 1 explicit opt-in skip。outer request bytes/hash 未变化；没有 provider probe、credential recovery、H2 或 BenchmarkRun | 2026-08-27 |
| D139 | Docker daemon 恢复后，冻结 ReferenceSolutionAgent image 与 12 个 evaluator images 的 exact credential-free path 已逐 repo 验证：Django 16 positions 使用全真实 evaluator，8310.55 秒通过；SymPy 10、Sphinx 16、FeatureBench/Pandas 3 使用完整 position walk + 单一真实冻结 evaluator，其余为 credential-free trace，分别 60.03、77.51、58.80 秒通过。SymPy 首次 RED 确认是 smoke harness 将非真实 trace 的 PASS 人为覆写成 FAIL，非 candidate/reference/evaluator failure；删除该覆写后同一 exact repro GREEN。dispatcher v7、closed-loop、gateway、admission、probe、planner 与 Docker contract 合并回归 201 passed / 1 explicit opt-in skip，compileall、diff check 与 evidence seal 通过。payload-free summary 位于 `artifacts/learning-v1/credential-free-validation-20260827/summary.json`，SHA-256 `5c5d56d164424ebe35b00ca285300dca03e0cc903787e0b45b9709b337dc1043`。standing scope 另封存 24 个 exact run id/ordinal、两条 FIFO lane、并发、runtime evidence commitments 与 stop conditions 的 preview，SHA-256 `b1fe6cd114918e785b97d5ed9df45d10ec8aa5f89f5edaf45bd10f49fd9b21ca`；preview 的 source manifest authorization 已消耗且只用于证明 `production_scope_sha256=d89949…`，不允许复用 dispatch。outer grant `410e4f…` 仍未获授权，因此没有 provider probe、credential recovery、H2 或 BenchmarkRun | 2026-08-27 |
| D140 | D139 的 static preflight 只证明 agent→provider lane 唯一；exact provider/model semantics 当时要等 fresh manifest 的 `production_scope_sha256` 才比较，因此交换 provider 映射或 requested/resolved model drift 可能先运行未授权 probe、再被 post-probe admission 拒绝。RED test 先要求 pre-provider runtime verifier；outer schema 升为 v2，并为 Claude/Codex diagnostic/capture 四个 profile 直接绑定 coding agent、provider、phase、requested/resolved model 与 canonical model-parameter SHA-256。static gate 从冻结 construction spec 构建 phase-specific gateway profiles，在任何 provider work 前 exact 比较；fresh evidence 仍可旋转，adapter seal 仍由 current admission 控制。14/14 authorization tests、44/44 closed-loop/dispatcher 组合回归、202 passed / 1 explicit opt-in skip 完整 runtime 回归和真实 24-run/270-position/12-image static admission 通过；最终 credential-free summary seal 为 `464213878d016521a3adfb29a304aac9c25af89694b32272c408575edbe1aac6`。未授权 v1 `410e4f…` 已废止；最终 canonical outer artifact 为 3553 bytes / SHA-256 `78ae7c5716a829c24cce870abdeb4ea8717dc0c1a636594374f9883634912d4a`。scope/run/lane/images/capabilities 未改变；没有 provider probe、credential recovery、H2 或 BenchmarkRun | 2026-08-27 |

## Container execution feasibility checks

代码使用描述性目录名放在 `tools/feasibility_checks/container_execution_*`，结论写入对应
docs。每个检查只回答一个高风险问题：

1. 无凭证安全骨架：per-CodingTask tmpfs HOME、无 RunRecorder mount、CodingTask 结束销毁、外网 denial。
2. Claude OAuth/headless：独立 enrollment command 可以通过官方路径一次性创建 project Keychain
   `READY`；current v5 live check 只能复用该 `READY`，把 refresh token materialize 到隔离 Linux
   tmpfs credential store，在同一 CodingTask environment 内完成两次 Attempt 并证明第二次恢复同一
   provider session、观察 refresh 行为，全程不得再次显示 OAuth UI。
3. Codex OAuth/headless：独立 enrollment command 可以一次性创建 project Keychain `READY`；
   current v3 live check 只能复用该 `READY`，使用最小临时 CODEX_HOME，在同一 CodingTask
   environment 内完成两次 Attempt 并证明 thread/session 连续、观察 auth.json refresh，全程不得
   implicit enrollment 或再次显示 OAuth UI。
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
   H2 v12 将四个 context-effect events 与 `SessionEnd` cadence 分开：Claude pin 同一 executable
   的五个 registrations，Codex pin 官方支持的四个 registrations，并把缺少 native `SessionEnd`
   固化为 capability finding；process/session close evidence 不得冒充 native hook cadence。当前 canonical
   contract SHA-256 为
   `1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773`，production gateway
   sidecar program SHA-256 为
   `c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933`；sanitized
   capture/live result/provider evidence/project OAuth lifecycle/model observation schemas 为
   v8/v10/v8/v1/v3。H2 contract pins 与 passing live result 顶层都必须绑定上述 exact sidecar
   program digest，installed parser 与 runtime-lock builder 共同拒绝 pre-D73 artifact。Claude 2xx stream `error` 必须是唯一 terminal JSON event；其后任何
   冲突或 malformed JSON event 都 poison model observation 并阻止 usage seal。Codex
   `response.completed` 必须使用有界状态 selective streaming JSON validator：fatal UTF-8、JSON
   四种 whitespace、无碰撞 component-array path identity、nesting/string/number token bounds
   均必须精确，irrelevant large field 不得累计或持久化。Codex app-server terminal close 对已经
   parsed 的 pending notifications 与 unread stdout tail 必须使用同一个 closed notification/identity
   validator；`turn/start` response 可以晚于合法 terminal notification，未知、重复、迟到或
   identity mismatch frame 仍 fail closed。project OAuth lifecycle 另外绑定 exact source-runtime profile、
   CodingTask 与两个 strategy Attempt ids，并把 READY/IN_USE writeback/release receipts
   canonicalize 后交给 runtime lock 交叉验证。synthetic probe
   handler SHA-256 为
   `b85f26c1c7cc443db0b3a37c90a4dc3e9c0c7e675d34bae3e658daf86f27c208`，Claude/Codex
   probe config SHA-256 分别为
   `b9b29ea8f94abc9792ce2770ae435464aef6b3c56e945c07ba36f84bd13af956` 与
   `2ec2b50b517136d7ab5d2b02fa36beb2ee54784e03c2dba3428c4c71eb8c832d`。Claude model runtime
   必须精确为 requested `claude-sonnet-4-5`、resolved `claude-sonnet-4-5-20250929`、
   `max_tokens=32000`、`thinking_budget_tokens=31999`；Codex 必须精确为 `gpt-5.6-sol`、
   `parallel_tool_calls=false`、`reasoning_effort=high`、`verbosity=low`。gateway authoritative
   counts 与真实 wire order 必须固定：Claude CLI resume 与真正 sequential 的 long-lived
   stream-json session 都是五次 provider inference、received/provider/denied=`5/5/0`，
   denial categories 为空且五次 inference 前 local-catalog counts 均为零；旧的 batched-input
   `2/1/1` expectation 不得作为 passing evidence。Codex CLI resume
   的五次 inference 前 catalog counts 为 `2,0,0,3,0`、总 counts
   `10/5/5`，long-lived app-server 为 `2,0,0,1,0`、总 counts `8/5/3`。validated parsed envelope 必须 normalized
   后再转发，原 raw request bytes 不得转发。每个 provider scenario 使用 300 秒 absolute deadline；
   整次 acknowledged H2 最多 16 个 model turns、单 strategy 最多 5。这些 probe hashes
   不替代也不改写正式 mechanism 的
   `configuration_sha256` / `handler_sha256`；任何 native `SessionEnd` dependency 在 Codex 上必须
   fail closed。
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
   tampering 无法制造 PASS、timeout attribution 正确且 finalize model usage 为零。此阶段
   SWEBenchEvaluator 对 core-v1 保持 deferred；D82 后仅由 long-v1 的 exact evaluator catalog
   在独立 production composition 中选择。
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
   Run 数、顺序、7200 秒 Attempt 上限与预计总运行时间，然后停在 formal benchmark execution gate。
10. 只有获得用户新的明确批准，才执行任何付费 pilot 或正式 BenchmarkRuns；没有批准时不得因
    实施顺序、tests 通过、schedule 已生成或旧授权而自动开始。
11. 真实 Chat2Skill 的 integration requirements 经 spike 验证后再决定是否增加新的 typed
    contribution。

每个 module 在实现前单独评审 interface；每个阶段结束时必须有可运行的端到端证据。
