# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory mechanisms
across ordered coding work while keeping the surrounding protocol explicit and reproducible.

## Language

**Agent Memory Lab**:
The controlled experiment platform that composes memory mechanisms, agents, execution,
evaluation, evidence, and reporting without itself being a benchmark.
_Avoid_: membench2, MemBench

**Coding Agent Memory Continuity Benchmark**:
The named benchmark for measuring whether coding-agent memory mechanisms preserve, retrieve,
update, and correctly use information across ordered coding work.
_Avoid_: AgentMemBench, CodeMemoryBench

**BenchmarkSuite**:
An immutable, versioned manifest of RepositoryScenario identities and content hashes with one
scoring and protocol definition.
_Avoid_: Dataset folder, case list, suite run

**RepositoryScenario**:
One repository evolution scenario containing a source revision, ordered CodingTasks, private
evaluation assets, reusable facts, reference solutions, and code-state policy.
_Avoid_: BenchmarkCase, World, repo

**ExperimentPlan**:
An immutable declaration that pins one BenchmarkSuite, an optional scenario subset from that
suite, the Variants, repetition counts, and budgets to run.
_Avoid_: Experiment config, run config

**Variant**:
One immutable experimental condition, normally differing from its peers only by memory mechanism.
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
Only its agent phase runs through the CodingTaskSession; later Attempts continue that same session.
_Avoid_: Independent agent invocation, new session, retry process

**CodingAgent**:
The problem-solving role filled by Claude Code or Codex in formal runs.
_Avoid_: Model, runner

**ReferenceSolutionAgent**:
A diagnostic CodingAgent that applies a known-correct solution to validate a RepositoryScenario
and the harness; it is excluded from formal agent and memory comparisons.
_Avoid_: GoldAgent, oracle agent

**MemoryMechanism**:
The complete external-memory condition under test, including capture, storage, retrieval,
read/write policy, and maintenance.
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

**MemoryState**:
The mutable state owned by one MemoryMechanism within one BenchmarkRun; it may persist across
CodingTasks but never across BenchmarkRuns or RepositoryScenarios.
_Avoid_: Workspace state, shared memory volume

**AgentInstructions**:
Provider-neutral standing instructions rendered into the project instruction source understood by
the selected CodingAgent.
_Avoid_: CLAUDE.md section, AGENTS.md prompt, prompt pointer

**MemoryAudit**:
The experiment-level post-execution verdict on whether memory behavior stayed within declared
state and information access rules after all BenchmarkRuns are sealed.
_Avoid_: Runtime guard, feedback sanitizer, memory evaluation

**PrivateEvaluationResult**:
The evaluator's confidential correctness result, which may contain hidden-test information.
_Avoid_: Test output, feedback

**PublicFeedback**:
The explicitly sanitized projection of a PrivateEvaluationResult that may be shown to a later
Attempt or consumed by a pre-installed memory integration allowed by the protocol.
_Avoid_: Raw test result, private feedback
