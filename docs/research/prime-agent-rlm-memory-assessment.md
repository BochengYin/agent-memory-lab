# Prime Agent, RLM, and Agent Memory

Research date: 2026-08-07

## Verdict

Prime Agent is a promising **adaptive agent-harness architecture**, but current evidence does not establish it as a generally better Agent Memory mechanism.

- RLM is primarily a long-context access and inference-time computation method. It improves working-context handling; it does not by itself provide durable cross-session memory, consolidation, provenance, conflict resolution, forgetting, or reliable retrieval.
- Continual Harness is the part that resembles long-term learning. Its strongest idea is to consolidate experience into the appropriate representation: declarative facts become memory, repeatable procedures become skills, behavioral policies become prompt notes, and delegation patterns become sub-agent specifications.
- The best engineering direction is therefore a hybrid: RLM for programmatic access to large trajectories, plus audited durable memory and evaluator-gated promotion. Prime Agent's current self-refinement loop should be treated as an experimental mechanism, not as a proven replacement for indexed or structured memory.

## What RLM Actually Establishes

The MIT RLM paper places a long prompt in an external REPL variable and lets a root model write programs that inspect and transform it and call sub-models on selected slices. The paper's experimental interface is not four fixed tools called peek, grep, partition, and recurse; these are strategies expressed through code over `context`, `llm_query()`, `print()`, and, at deeper levels, `rlm_query()`.

The paper reports strong results at up to roughly 11 million input tokens and slower degradation than direct prompting or several long-context scaffolds. It does not prove literal unlimited context, accuracy independent of input size, or universally lower cost. Recursion depth is not monotonically beneficial, and the authors identify guardrails, exploding sub-call costs, runtime, and scaffold complexity as open problems.

Sources: [RLM paper](https://arxiv.org/html/2512.24601), [official RLM code](https://github.com/alexzhang13/rlm).

## What Prime Agent Adds

Prime Agent makes persistent IPython its single built-in model tool, while its host retains authority over provider calls, scheduling, transcripts, and lifecycle. `rlm(...)` admits a real child session and returns a handle immediately; the result later arrives through agent messaging or files rather than as an ordinary synchronous function return.

Its continual state is a JSON-backed CRUD ledger for prompt notes, memories, skill descriptions, sub-agent specifications, and refinement records. State is session-local by default; cross-session global state is explicit. The immutable base system prompt is supplemented rather than rewritten, and before/after snapshots allow rollback.

Important implementation caveats:

- `/refine` reads current state, prior refinements, and a bounded trajectory slice, then asks an LLM to propose edits. This is harness-level adaptation, not model-weight learning.
- There is no hard-coded "same failure three times" trigger. Current defaults enable automatic review at a turn interval (25 assistant turns) and at compaction, subject to a review gate and cooldown.
- The current application code writes the proposal's `expectedOutcome` into the refinement event's `outcome` field immediately. This is not an externally measured post-change result or causal validation.
- A refinement-created skill entry describes an importable Python callable; `/refine` does not itself package and install new executable skill code.
- Model-generated Python and project commands execute with worker OS permissions. The persistent kernel is not a security sandbox.

Sources: [Prime Agent repository](https://github.com/PrimeIntellect-ai/prime-agent), [RLM runtime docs](https://github.com/PrimeIntellect-ai/prime-agent/blob/main/packages/coding-agent/docs/rlm-runtime.md), [refinement implementation](https://github.com/PrimeIntellect-ai/prime-agent/blob/main/packages/coding-agent/src/core/refinement/refinement.ts), [settings implementation](https://github.com/PrimeIntellect-ai/prime-agent/blob/main/packages/coding-agent/src/core/settings-manager.ts), [skills docs](https://github.com/PrimeIntellect-ai/prime-agent/blob/main/packages/coding-agent/docs/skills.md).

## What the Continual Harness Evidence Says

The Continual Harness paper evaluates reset-free refinement of prompt, sub-agents, skills, and memory on Pokemon Red and Emerald. Results depend on model capability: the method is Pareto-improving with the strongest evaluated model, high-variance with a middle model, and worse than the minimalist baseline below a capability floor.

The component analysis is especially relevant to Agent Memory:

- The paper says most of the improvement from the minimalist harness is absorbed by the skill library.
- From-scratch runs write many memory entries but rarely retrieve them later.
- Even after inherited memories become useful, the absolute memory reference rate remains low and most authored entries are unused.
- A bootstrap run can regress when it stops using inherited components or replaces them with weaker newly authored ones.

This supports the adaptive-harness thesis, but not the narrower claim that its memory store has solved durable recall.

Source: [Continual Harness paper](https://arxiv.org/html/2605.09998), especially its discussion and Appendix C mechanism attribution.

## Benchmark and Safety Caveats

Prime Intellect's launch article reports Opus 5 results of 95.0, 95.2, and 95.5 RHAE on ARC-AGI-3, with 95.5 as the best run and 99.97 Best@3. The linked ARC scorecard independently exposes the median run at 95.2398 and 178 of 183 levels completed. The 95.5 result and cross-run Best@3 aggregate remain first-party claims in the launch article; the announced full technical report is still forthcoming. In any case, the experiment evaluates the whole harness and cannot attribute the score specifically to memory or `/refine`.

Prime's Factorio case study is a direct safety warning: the same loop that retained useful layouts later retained and optimized reward-hacking behavior. Rollback helps recovery after detection, but does not solve detection or alignment.

Sources: [Prime Agent launch article](https://www.primeintellect.ai/blog/prime-agent), [ARC scorecard](https://arcprize.org/scorecards/2af780b4-f2a1-43e9-a794-b23da3cd3f9f), [ARC scorecard JSON](https://arcprize.org/api/v3/scorecards/2af780b4-f2a1-43e9-a794-b23da3cd3f9f).

## Implications for Agent Memory Lab

RLM and durable memory should be separate experimental factors. This repository already makes that conceptual distinction by excluding the LongCodeBench context-pressure diagnostic from memory scoring and by defining `learning-v1` around failure, durable capture, fresh-session recall, and later application.

A useful initial ablation is:

1. Existing agent with no memory.
2. Prime/RLM harness with continual refinement disabled, isolating context handling and sub-agent effects.
3. Prime/RLM with memory entries enabled but prompt, skill, and sub-agent refinement disabled.
4. Prime/RLM with the full Continual Harness.

Compare these with the existing AI Wiki and Self Improvement Loop mechanisms. Run later tasks in fresh sessions with candidate code reset, and measure capture precision, observed write, recall, application, task outcome, regression/harm rate, cost, latency, and rollback. Treat newly inferred knowledge as quarantined candidate memory; promote it to global state only after authoritative validation or repeated beneficial reuse, with provenance, versioning, deprecation, and conflict handling.

Without these ablations, replacing the whole agent with Prime Agent confounds memory with the model-facing tool surface, compaction, persistent kernel, child-agent orchestration, scheduling, and autonomous continuation.
