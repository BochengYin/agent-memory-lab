# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory mechanisms
across ordered coding work while keeping the surrounding protocol explicit and reproducible.

## Language

**Agent Memory Lab**:
The controlled experiment platform that composes memory mechanisms, agents, execution,
evaluation, evidence, and reporting without itself being a benchmark.
_Avoid_: membench2, MemBench

**Coding Agent Memory Continuity Benchmark**:
The named benchmark for comparing complete external-memory mechanisms by how reliably and
efficiently they help coding agents complete ordered coding work.
_Avoid_: AgentMemBench, CodeMemoryBench

**BenchmarkSuite**:
An immutable, versioned manifest of RepositoryScenario identities and content hashes with one
scoring and protocol definition, including canonical AttemptPolicy and PhaseDeadlinePolicy.
`core-v1` is the frozen historical four-task suite; `long-v1` is a separate 45-task suite and
therefore starts a new comparison line rather than rewriting old scores.
_Avoid_: Dataset folder, case list, suite run

**ContextPressureDiagnostic**:
A separately namespaced long-context stress measurement whose manifest must declare
`included_in_memory_score: false`. LongCodeBench belongs here and is never aggregated into a
Coding Agent Memory Continuity Benchmark score.
_Avoid_: LongCodeBench memory score, extra RepositoryScenario

**EvaluatorCatalog**:
An immutable suite-specific mapping from exact `(RepositoryScenario, repository revision)`
identities to digest-pinned evaluator images and bounded resource profiles. `long-v1` has 12
routes covering all 45 revisions; a missing, overlapping, or unadmitted route fails before formal
execution. Production artifact creation also binds the exact catalog/build-lock bytes and the
resolved evaluator dependency versions. It does not replace the suite, plan, or evaluator
implementation.
_Avoid_: Image tag map, dependency guess, core-v1 evaluator replacement

**RepositoryScenario**:
One repository evolution scenario containing a source revision, ordered CodingTasks, hash-pinned
public/private authoritative evaluation assets, reusable facts, reference solutions, and code-state
policy.
_Avoid_: BenchmarkCase, World, repo

**ExperimentPlan**:
An immutable declaration that pins one BenchmarkSuite, an optional scenario subset from that
suite, the Variants, repetition counts, and scheduling policy to run. It resolves the suite-owned
canonical execution policies; any explicit override makes the plan non-canonical and
non-comparative.
_Avoid_: Experiment config, run config

**AttemptPolicy**:
The BenchmarkSuite-owned canonical limits applied uniformly to CodingTask Attempts. It bounds retry
count and Agent-phase duration without acting as a cross-task scoring budget. Canonical suite
loading rejects Agent-phase durations above the production gateway's 7,200-second limit before
formal artifact creation.
_Avoid_: Run budget, cost score, provider timeout

**PhaseDeadlinePolicy**:
The BenchmarkSuite-owned canonical safety ceilings for memory setup, individual evaluation
invocations, the whole evaluation phase plus its setup/teardown overhead margin, Agent-phase close
barrier, finalization, memory cleanup, and environment close. Agent work and its close barrier use
independent clocks. It
requires typed candidate, mechanism, or infrastructure attribution rather than acting as a scoring
budget.
_Avoid_: Attempt timeout, provider timeout, one global timeout

**EvaluationInvocationPlan**:
The validator-compiled, deterministic list of authoritative evaluation invocations, required
partitions, ordering or concurrency groups, and worst-case deadline bound for one snapshot.
_Avoid_: Ad hoc pytest command, evaluator-selected test list, unbounded suite run

**Variant**:
One immutable experimental condition. Within a head-to-head mechanism comparison, peer Variants
differ only by MemoryMechanism.
_Avoid_: Arm, treatment

**BenchmarkRun**:
One independent execution of one Variant against one RepositoryScenario for one repetition, with
isolated workspace, memory, feedback, credentials, and run records.
_Avoid_: Trial, arm run, suite run

**CodingTask**:
One ordered coding problem inside a RepositoryScenario.
_Avoid_: Task, Step

**CodingTaskSession**:
The continuous CodingAgent session owned by one CodingTask; it persists across that CodingTask's
Attempts and is destroyed before the next CodingTask begins.
_Avoid_: TaskAgentSession, BenchmarkRun session, shared agent session, per-attempt session

**Attempt**:
One complete agent-phase, private-evaluation, and optional-public-feedback cycle for a CodingTask.
Only its bounded agent phase runs through the CodingTaskSession; later Attempts continue that same
session under the same AttemptPolicy.
_Avoid_: Independent agent invocation, new session, retry process

**CodingAgent**:
The problem-solving role filled by Claude Code or Codex in formal runs.
_Avoid_: Model, runner

**ProjectOAuthEnrollment**:
The explicit operator command that may perform one official provider login outside a BenchmarkRun
and persist a reusable project-owned macOS Keychain item only after disposable credential-container
destruction and bootstrap close are proven. An existing `READY` item is reused without UI. Codex
keeps provider RPC and raw streams inside the disposable container; its dedicated fixed enrollment
envelope registers canonical `loginId` and `userCode` together before presenting the user code.
Container removal and bootstrap close share one absolute cleanup deadline, and a failed close is
not retried.
_Avoid_: Per-CodingTask login, implicit enrollment, ambient host credential import

**ProjectOAuthCodingTaskCredentials**:
The READY-only lease that materializes the enrolled source into one CodingTask's private Linux
tmpfs credential store, commits initial and per-Attempt rotation writebacks, and returns the source
to `READY` only after store destruction is proven. It exposes no login, browser handoff, or device
authorization capability. Claude's reusable materialization subprocess keeps ordinary CLI config
under `/home/agent/.claude` while the only secure-storage target remains
`/credential-store/.claude/.credentials.json`; Codex keeps its independent `.codex` store.
Claude initial-generation failures may attach the separately pinned, failure-only
materialization diagnostic only after the OAuth bootstrap grant has entered revocation,
all provider processes are quiescent, and the grant is closed. That diagnostic contains
only a closed phase, bounded request counts, and fixed credential-state booleans; it never
contains token/scope values, provider output, or raw exceptions.
_Avoid_: ProjectOAuthEnrollment, shared credential mount, interactive task authentication

**ReferenceSolutionAgent**:
A diagnostic CodingAgent that applies a known-correct solution to validate a RepositoryScenario
and the harness; it is excluded from formal agent and memory comparisons.
_Avoid_: GoldAgent, oracle agent

**MemoryMechanism**:
The complete external-memory experimental condition under one Variant, including capture,
storage, retrieval, read/write policy, and maintenance. Null and diagnostic conditions may use
the same contract but are excluded from production-mechanism ranking.
_Avoid_: Memory mode, memory environment

**MemoryIntegrationPoint**:
A declared surface through which a MemoryMechanism is installed before a CodingTask begins.
_Avoid_: Runtime callback, checkpoint, layer

**MemoryContribution**:
One provider-neutral element that a MemoryMechanism requests to install at a
MemoryIntegrationPoint.
_Avoid_: Element, hook config, memory effect

**MemorySetupPlan**:
An immutable declaration of a MemoryMechanism's contributions, state ownership, capability
requirements, and audit policy for one CodingTask within a BenchmarkRun.
_Avoid_: Memory event handlers, runtime setup, callback plan

**AppliedMemorySetupRecord**:
The immutable terminal form of an AppliedMemorySetupJournal, including complete or partial paths,
managed blocks, mounts, processes, hashes, owners, typed cleanup descriptors, and setup status. It
is the sole input used to remove task-scoped surfaces without calling the
MemoryMechanism again.
_Avoid_: Mutable setup state, uninstall callback, mechanism cleanup hook

**AppliedMemorySetupJournal**:
The append-only transactional journal opened before the first setup side effect. It seals each
prepared/applied contribution and cleanup descriptor so a partial setup can be rolled back in
reverse order and finalized as an AppliedMemorySetupRecord.
_Avoid_: Best-effort cleanup list, record created only after setup succeeds

**MemoryCleanupRecord**:
The immutable result of bounded reverse-order rollback or normal task-surface reconciliation from
an AppliedMemorySetupRecord: `cleaned`, `rolled_back`, or `cleanup_failed`, with typed attribution.
_Avoid_: Mutating AppliedMemorySetupRecord, best-effort teardown log

**MemoryState**:
The mutable state owned by one MemoryMechanism within one BenchmarkRun; it may persist across
CodingTasks but never across BenchmarkRuns or RepositoryScenarios.
_Avoid_: Workspace state, shared memory volume

**MemoryUsageEvidence**:
Harness-observed evidence that an installed memory surface was read, written, queried, or injected.
It is diagnostic evidence, not a mechanism-quality score or a universal `memory call` count.
_Avoid_: Memory call count, proof of usefulness

**AgentInstructions**:
Provider-neutral standing instructions rendered into the project instruction source understood by
the selected CodingAgent.
_Avoid_: CLAUDE.md section, AGENTS.md prompt, prompt pointer

**MemoryAudit**:
The experiment-level post-execution typed verdict on whether memory behavior stayed within declared
state and information access rules after all BenchmarkRuns are sealed, including attribution,
disposition, and the earliest affected CodingTask position when a violation is localizable.
_Avoid_: Runtime guard, feedback sanitizer, memory evaluation

**PrivateEvaluationResult**:
The evaluator's confidential correctness result, including the typed EvaluationSnapshot and any
hidden-test information used to decide task correctness.
_Avoid_: Test output, feedback

**EvaluationSnapshot**:
A harness-produced, immutable set of stable per-test observations for one frozen candidate-code
state. It keeps visible and hidden test partitions separate and records tests that were not run as
unobserved rather than passed.
_Avoid_: Agent-reported pytest output, feedback, final test result

**AttemptCandidateEvidence**:
Recorder-owned, Agent-inaccessible evidence sealed for one frozen Attempt snapshot before private
evaluation and mutable runtime cleanup. It binds the task-entry source snapshot, the Attempt delta from the preceding evaluated
state, the cumulative task delta, their artifact SHA-256/size/changed paths, the repository source
revision, and the exact evaluator product-source tree hash. Deterministic `.git` control data is
the only excluded path. Formal evidence is retained indefinitely; diagnostic evidence has a
90-day minimum retention gate and cannot be pruned without a separately encrypted archive. Pending
secret-registry generations are merged by byte length before content traversal so scan cost does
not grow once per historical registration batch; exact-byte rejection and generation rechecks
remain unchanged.
_Avoid_: Agent patch, public diff, Git working tree, cleanup log

**CandidateEvidenceReplay**:
An offline reconstruction that first verifies the run summary commitment and exact
`records.jsonl` source seal, then verifies every referenced candidate artifact (including the
preceding Attempt), rebuilds the evaluator product-source tree, and confirms its tree hash. The
recorded private test observations and correctness verdict, when evaluation completed, are
authenticated by the same records commitment; replay does not silently re-run hidden tests.
_Avoid_: Re-running an Agent, trusting an unsealed patch, public hidden-test report

**ForensicRerun**:
A post-hoc, separately identified, non-comparative execution used to reacquire immutable evidence
for a historical question. It preserves the original suite and policies but does not replace or
amend historical scores. Provider-backed execution still requires a new exact-manifest
authorization, and a successful or failed rerun is evidence about the new execution rather than a
retroactive reconstruction of missing history.
_Avoid_: Formal repetition, replacement run, D79 repair, historical replay

**AuthoritativeGuardAsset**:
A hash-pinned, harness-owned visible or hidden test asset used for correctness or regression
evidence. Evaluation combines it with candidate product source; a writable candidate copy is never
the authoritative assertion source.
_Avoid_: Any repository test file, Agent-written test, candidate-controlled test source

**GuardAssetDivergence**:
Evidence that an Agent-visible candidate copy of an authoritative guard no longer matches its
manifest hash. A pre-run pristine mismatch is BenchmarkInvalid; a post-start divergence is a Scored
ProtocolFailed outcome. Actor is derived from clean hashes, ownership, and
observer evidence and may be candidate, mechanism, or unknown; it is never inferred from phase
alone. Neither can create PASS, recovery, or regression-free evidence.
_Avoid_: Test failure, BehaviorRegression, harmless patch

**CodingTaskOutcome**:
The terminal per-position result `Completed`, `Exhausted(max_attempts)`, `MechanismFailed(phase)`,
`ProtocolFailed(actor, reason)`, or `NotReached`. The separate `first_green_attempt: int | None`
preserves when candidate code first passed even if finalization or cleanup later failed. Ordered
terminal failure events are retained; terminal precedence is ProtocolFailed, MechanismFailed, Exhausted,
Completed, with the earliest sealed event as the tie-break within one class. Lifecycle code appends
events and calls one reducer; it never overwrites a prior outcome directly.
_Avoid_: GreenOutcome, AttemptsToGreen integer for every task, pass boolean

**CodingTaskPositionJournal**:
The append-only raw record opened by an atomic `PositionReached(k)` marker immediately before the
PreSetupEvaluation phase. `NotReached` means that marker never existed. The journal seals after the
raw outcome or RunAbort plus cleanup/close evidence. A later finding becomes a BenchmarkRunIncident;
before the next position is reached it may also seal a run-level `FailedBetweenPositions`, otherwise
audit derives an effective outcome. Neither path reopens raw position history.
_Avoid_: Attempt journal, mutable task result, inferring reached from an Attempt

**TerminalCodingTaskFailureEvent**:
One append-only, ordered `Exhausted`, `MechanismFailed`, or `ProtocolFailed` event that blocks the
current CodingTask from completing. Ordinary failed Attempts, candidate test timeouts, and
BehaviorRegressions remain in their own records and do not enter this terminal journal. All terminal
events remain even though a deterministic reducer derives one CodingTaskOutcome.
_Avoid_: Every failed Attempt, BehaviorRegression, overwriting the previous terminal failure

**EffectiveCodingTaskOutcome**:
The protocol-qualified outcome derived by metrics after MemoryAudit. An attributable audit
violation turns its earliest affected task into ProtocolFailed and later positions into NotReached;
an unlocalizable run-wide violation conservatively starts at position one. Raw outcomes remain
append-only diagnostics.
_Avoid_: Mutating raw CodingTaskOutcome, counting unaudited passes

**BenchmarkRunOutcome**:
The raw execution-seal result for a Scored run: `Completed`,
`FailedAt(task_position, CodingTaskOutcome)`, or `FailedBetweenPositions(after, before, incident_id)`
when an attributable protocol failure is discovered after one position seals and before the next is
reached. The boundary variant preserves both adjacent raw position outcomes and maps through its
incident's earliest affected position. It remains append-only after audit.
_Avoid_: BenchmarkRunDisposition, completion boolean, invalid status

**EffectiveBenchmarkRunOutcome**:
The protocol-qualified result derived after MemoryAudit: `Completed` or
`FailedAt(task_position, EffectiveCodingTaskOutcome)`. An audit violation maps to its earliest
affected position, or conservatively position one when it cannot be localized.
_Avoid_: Mutating BenchmarkRunOutcome, top-level post-audit ProtocolFailed run variant

**BenchmarkRunDisposition**:
Whether a run is `Scored`, `InfrastructureInvalid`, `BenchmarkInvalid`, or
`ExperimentContaminated`. Candidate/mechanism failures remain Scored ITT failures; only the other
three dispositions are excluded from effect estimation under a predeclared replacement policy.
_Avoid_: Valid boolean, one generic invalid status, excluding mechanism failures

**ExperimentContaminated**:
The block-level excluded disposition used when cross-Run or cross-Variant isolation can no longer be
proven. Scope starts at the earliest affected block, otherwise after the last verified clean
boundary, otherwise at the first block of the formal plan. Replacement is whole-block,
structure-equivalent, deterministically seeded, interleaved, retained alongside originals, and
bounded by pre-approved allowance.
_Avoid_: Dropping one bad-looking Run, ad hoc rerun, deleting contaminated evidence

**RunAbort**:
The phase, optional target task position, optional reached task position, partial state, and
evidence-integrity verdict sealed when an excluded run stops before an honest terminal
BenchmarkRunOutcome exists. A workspace-transition failure can target position k before it is
reached; a reached unresolved task is never mislabeled NotReached.
_Avoid_: CodingTaskOutcome for infrastructure failure, empty run result

**AgentPhaseCloseFailureReason**:
An allowlisted, provider-data-free reason retained only when the Agent close barrier diagnoses a
terminal `usage_sealed` rejection. It may identify the safe close predicate that failed, but never
stores a raw exception, provider response, stream content, credential, or candidate evidence.
_Avoid_: Free-form error text, raw gateway output, inferring a reason not returned by the bound sidecar

**BenchmarkRunIncident**:
One append-only lifecycle or audit incident. A later infrastructure teardown incident does not erase
an already sealed Scored failure unless it proves that failure's evidence is itself unverifiable.
_Avoid_: Last error wins, mutating prior incident attribution

**BehaviorRegression**:
A stable visible or hidden regression-guard test changing from PASS in one comparable
EvaluationSnapshot to a non-infrastructure non-pass attributable to setup or candidate state in the
next. Visible and hidden sources
are reported separately. Pre-setup to post-setup transitions are SetupRegression; post-setup and
later adjacent Attempt transitions are NewAttemptRegression. Any-source aggregates are boolean
rates, not sums of visible and hidden test counts.
_Avoid_: Any edited file, protected-file violation, hidden-test failure only

**SetupRegression**:
A task-local BehaviorRegression from PreSetupEvaluation to TaskEntryEvaluation. It never opens an
OpenRegressionEpisode; removing the setup surface is neither recovery nor an episode-close reason.
A later CodingTask may produce a new independent SetupRegression.
_Avoid_: Setup episode, cross-task setup regression ledger, task_surface_removed closure

**OpenRegressionEpisode**:
A source-separated run-level record of a candidate-caused NewAttemptRegression that has not
recovered. Under a continue code-state policy it may remain open across CodingTasks; recovery, guard
retirement, and a reset boundary close it with different reasons. An unobserved guard remains open
with unknown recovery status.
_Avoid_: One task's adjacent transition, persistent failure count without history

**PublicFeedback**:
The explicitly sanitized projection of a PrivateEvaluationResult that may be shown to a later
Attempt or consumed by a pre-installed memory integration allowed by the protocol.
_Avoid_: Raw test result, private feedback
