# Coding-agent memory: related work and experiment implications

Research date: 2026-09-18. Scope: external memory that improves later coding work while preserving previously passing behavior. This note records primary-source findings; the final section contains proposed experiments, not measured results from this repository. No live experiment was started.

## Eight relevant studies

### 1. SWE-ContextBench: experience selection and regression metrics

**Published:** 2026-02-09; figures below use v1. **Source:** [paper, sections 2–3](https://arxiv.org/html/2602.08316v1).

This is the closest benchmark match and already informs this repository's task corpus. It pairs 300 experience tasks with 99 related tasks, comparing no experience, autonomous retrieval, oracle retrieval, complete trajectories, and summaries.

Its table 3 contains a useful warning:

| Setting | Headline resolved rate | Tasks passing all PASS_TO_PASS tests |
| --- | ---: | ---: |
| No experience | 26.26% | 88.54% |
| Autonomous summary reuse | 22.22% | 85.87% |
| Oracle summary reuse | 34.34% | 84.95% |

The paper defines headline resolution using FAIL_TO_PASS alone. PASS_TO_PASS task percentages exclude unappliable patches, while resolution uses all 99 tasks. These columns therefore have different denominators. Oracle summary reuse improves issue fixing while weakening regression preservation in this evaluation. Some source–target pairs share a resolving PR, so transfer distance and patch overlap also need checking before selecting tasks.

**Implication:** report the intersection of target correctness and regression preservation, alongside each component. An oracle-retrieval condition reveals whether useful memory exists before testing autonomous retrieval.

### 2. Memory Transfer Learning: abstraction changes transfer risk

**Published:** 2026-04-15. **Source:** [paper, tables 1–4 and section 4.4](https://arxiv.org/html/2604.14004v1).

The study compares trajectory, workflow, summary, and abstract insight memories across six coding benchmarks. Its cross-domain memory pool excludes the target benchmark. For GPT-5-mini, insight memory improves average **Pass@3** from 52.3% to 56.0%; this is a 3.7 percentage-point gain under three attempts. Detailed trajectories hurt some individual benchmarks.

The authors examine cases where the baseline succeeds and memory fails. Their categories include misleading similarity, unjustified confidence in borrowed validation routines, and blindly transferred procedures. Their abstraction experiment keeps the memory format fixed while comparing task-specific and task-agnostic insights.

**Limit:** aggregate Pass@3 gains do not establish lower first-attempt regression risk. **Implication:** vary abstraction independently from retrieval and include superficially similar but inapplicable memories in evaluation.

### 3. ReasoningBank: learn from successful and failed experience

**Published:** 2025-09-29; subsequently ICLR 2026. **Sources:** [paper](https://arxiv.org/html/2509.25140), [official implementation](https://github.com/google-research/reasoning-bank).

ReasoningBank extracts reusable reasoning lessons from self-judged successful and failed trajectories, retrieves them for later tasks, and adds new experience. Its SWE-bench Verified results include Gemini-2.5-Pro resolution improving from 54.0% to 57.4%, with average steps declining from 21.1 to 19.8. Its separate MaTTS method spends additional compute to collect contrasting attempts.

The success/failure ablation and retrieval-count ablation are on WebArena-Shopping. In the latter, one retrieved experience performs better than two, three, or four. These are useful hypotheses for coding, with transfer still requiring measurement.

**Implication:** compare success-only extraction with extraction from failure/success contrasts. Keep extra attempts as a separate experimental factor and include judging/extraction tokens in total cost.

### 4. ExpeL: separate extracting lessons from retrieving examples

**Published:** 2023-08-20; AAAI 2024. **Source:** [paper, sections 4–5](https://arxiv.org/html/2308.10144).

ExpeL compares a failed trajectory with a successful trajectory for the same task, then also searches for common patterns across successful tasks. At evaluation time it combines extracted insights with retrieved successful examples. Its ablations include retrieval-only and insights-only conditions, directly separating two mechanisms often bundled under “memory.”

**Limit:** its principal environments are HotpotQA, ALFWorld, and WebShop. Repository test regression is outside its evidence. **Implication:** a costly trial-and-error episode is a candidate for contrastive extraction; the resulting lesson still needs a held-out transfer test.

### 5. Reflexion: reflection needs trustworthy execution feedback

**Published:** 2023-03-20; NeurIPS 2023. **Source:** [paper, section 4.3 and limitations](https://arxiv.org/html/2303.11366).

Reflexion carries textual feedback between attempts. Its coding setup combines generated tests with reflection. On its difficult Rust HumanEval subset, the baseline scores 60%, reflection without test generation scores 52%, and the complete method scores 68%. The paper also documents incorrect self-generated tests and false success signals.

**Limit:** much of this evidence concerns improvement across attempts on one task. The reported pass@1 allows internal testing and revision before final submission, so it is not equivalent to a single unassisted model call. **Implication:** measure within-task recovery separately from fresh-session transfer, and distinguish an agent's own checks from the evaluator's authoritative tests.

### 6. ACE: itemized memory updates and consolidation

**Published:** 2025-10-06; inspected v3, revised 2026-03-29. **Source:** [paper, sections 3–4 and appendix A.5](https://arxiv.org/html/2510.04618v3).

Agentic Context Engineering separates Generator, Reflector, and Curator. Memory consists of individually identified entries with helpful/harmful counters. The curator emits local updates, with deterministic merging and periodic deduplication. The paper ablates reflection, incremental updates, and repeated adaptation.

**Limit:** its principal evaluations concern AppWorld and domain-specific reasoning. They do not establish that a coding agent preserves an unrelated regression suite. Helpful/harmful attribution also requires evidence; model-generated counters alone do not prove causality.

**Implication:** compare append-only accumulation with itemized update/pruning under the same memory budget. Whole-document rewriting, extraction quality, and retrieval policy should be separate factors.

### 7. DreamBench-SWE: controlled memory failures in coding

**Published:** 2026-08-21; recent preprint. **Source:** [paper, sections 1 and 5–8](https://arxiv.org/html/2608.20664).

DreamBench-SWE makes later coding tasks depend on earlier-session evidence that is absent from the current repository and prompt. Executable hidden checks test whether memory affects the generated code. Its cases include stale architecture facts, feedback applied outside its scope, and lessons incorrectly inferred from a failure.

The main typed-plus-raw versus verbatim-memory comparison fails to establish a difference: 95/180 versus 89/180, with clustered p=0.518. Its successor distinguishes memory-bearing conditions from no memory, while explicitly declining to claim a general product ranking.

**Limit:** these are controlled memory-dependent coding tasks, with one wake model and documented validity caveats. **Implication:** use small executable scenarios to isolate a memory failure before expensive repository sequences, and include a strong plain verbatim-memory baseline.

### 8. MemGuard: preserve verification evidence through the memory lifecycle

**Published:** 2026-08-22; recent preprint. **Source:** [paper, sections 3–5 and limitations](https://arxiv.org/html/2608.21867).

MemGuard attaches verification signals to memory records and uses them in admission, retrieval, and retirement. It distinguishes positive procedural memories from failure-avoidance guards. Its controls include admission filtering without verifier-aware retrieval, helping separate “check before writing” from ongoing memory management. Experiments include SWE-bench Verified and report five-seed results.

**Limit:** its author audit reports verifier agreement of 83–86%; the paper acknowledges false admissions and accumulation of errors. These recent results have not been independently reproduced for this repository.

**Implication:** store provenance, applicability conditions, and verification status with each lesson. Test whether write-time checks suffice before adding a more complex lifecycle controller.

## Proposed experiment design for this repository

The following are recommendations from this review, not findings from a new local run.

### Define utility with paired outcomes

A memory entry's usefulness depends on the future task and the read policy. “Several failures followed by success” is a strong extraction trigger, but the final successful action may be incidental or overly specific. A useful candidate record would retain:

- The situation and applicability conditions.
- The failed approach and the observation that disproved it.
- The changed approach and the evidence supporting it.
- A scoped lesson, counterexamples, and expiry or invalidation conditions.
- Source task, source commit/environment, and verification provenance.

Judge transfer on a held-out target from the same initial code snapshot, with and without the memory. Report target success, newly failing previously passing tests, latency, and total model cost. Model-generated “I used this memory” is supporting trace evidence; the controlled comparison supplies the outcome evidence.

### Separate three kinds of deterioration

| Outcome | Meaning | Measurement |
| --- | --- | --- |
| Patch regression | A generated patch breaks existing behavior | Previously passing authoritative tests fail after the patch |
| Negative transfer | Memory makes a task worse | Paired baseline success versus memory-condition failure |
| Memory interference over time | Later accumulated memory impairs prior capability | Frozen probe tasks tested against successive memory snapshots |

Report both the fraction of patches with any regression and the fraction of individual tests newly failing. A large easy test suite can otherwise conceal a few severely affected tasks. Require all selected authoritative target and preservation tests to pass for the combined success metric. Missing evaluation results remain unknown, and should not be silently counted as passes.

### Screen mechanisms cheaply before a long sequence

1. **Select source–target pairs.** Use the corpus's actual pair mapping; adjacency in an execution list need not mean that N+1 is the relevant recall target. Check temporal direction, shared PRs, and overlapping patches. Include related targets, unrelated controls, and superficially similar incompatible targets.
2. **Freeze source experience once.** Reuse a verified trajectory corpus for initial extractor and retriever screening. Keep online memory accumulation for a later end-to-end experiment.
3. **Check an upper bound.** Compare no memory with a manually selected, evaluator-verified lesson. If this does not help the related target, improving automatic retrieval is premature for that pair.
4. **Vary one mechanism at a time.** Compare complete trajectory versus summary versus conditional lesson; success-only versus failure/success contrast; unconditional reading versus scoped retrieval versus failure-triggered retrieval. Keep the model, effort, source experience, code snapshot, and token budget fixed within each comparison.
5. **Advance promising conditions.** Recheck a small set of winners with the intended production effort, multiple task pairs, and repeated trials. Then run a chronological accumulation experiment with frozen retention probes.

Low model effort is a reasonable proposed screening configuration. It changes the agent's ability to diagnose, extract, and apply lessons, so results at that effort describe that configuration. Use a small paired calibration at low and the intended production effort before assuming method rankings transfer. Runtime optimization should also measure environment setup, agent execution, testing, extraction, and infrastructure waiting separately.

This review does not identify any method that guarantees useful accumulation with zero regression. It supplies directly testable components and evaluation controls for determining which combinations meet that objective in this repository.
