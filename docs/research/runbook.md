# Agent Memory Lab research runbook

The lab studies whether coding agents can reuse earlier experience while their model weights stay fixed. Each task in a sequence starts from its own repository snapshot and a fresh session. Target tests check the new requirement. Fixed regression checks measure the behaviors the candidate must preserve. Memory delivery records show what reached a session.

These entries use the dates in the experiment records. Git commit dates reflect when the work was assembled for publication.

## Aug 18 to Sep 18, 2026 · Replace long diagnostic runs with smaller probes

- **Problem or observation.** Long sequences made it expensive to find out where memory failed. The traces could leave capture, recall, and application unresolved.
- **Experiment.** Run ordered tasks across two agents, three memory conditions, and four repositories. Audit completion, evaluator time, and the recorded memory lifecycle.
- **Result.** On Aug 18, nine of 24 planned sequences finished. The saved cycle examined on Sep 18 finished nine sequences and 147 task positions. Django accounted for 96.4% of measured fresh evaluator time on completed positions.
- **Decision.** Use smaller, timed probes. Give capture its own phase after verified source success, check delivery to a fresh reader, and retain the target and regression checks for candidate evaluation.

[Learning protocol](../learning-v1.md) · [Runtime audit](2026-09-18-learning-runtime-audit.md) · [Redesign](2026-09-18-memory-experiment-redesign.zh.md)

## Sep 18 to 19, 2026 · Check whether tasks can reveal transfer

- **Problem or observation.** A correct source card might contain something the target already has. Easy tasks can also pass every arm without showing whether a card helped.
- **Experiment.** Run a first probe, then a five-stage study covering capture, delivery, timing, independent writing, and accumulation. Inspect the starting tree and candidate edits on a SymPy task pair.
- **Result.** The first probe produced one valid source card, four executed target conditions, and two unrun conditions. The observed pairs tied. In the five-stage study, each synthetic condition passed 6/6 and each real-task condition passed 1/4. The SymPy starting tree already contained the source fix. Every arm missed the full target.
- **Decision.** Look for development pairs where earlier experience adds a specific piece of information that is absent from the starting tree and task prompt.

[First probe](2026-09-18-memory-probe-first-results.zh.md) · [Five-stage results](2026-09-19-memory-five-stage-results.zh.md) · [SymPy candidate review](2026-09-19-real-transfer-posthoc.zh.md)

## Sep 20 to Oct 9, 2026 · Stop expanding the Pandas sequence

- **Problem or observation.** The Pandas study could retrieve different memory as the library grew. To interpret those differences, the target also needed to be solvable within the allotted budget.
- **Experiment.** Compare an empty library, one fixed source, and accumulated experience from two sources. Run Codex recovery runs through Oct 9 and a separate Claude reproduction.
- **Result.** Codex had zero safe completions across two runs per condition. Claude also had 0/2 in each condition, with one regression failure in the fixed-memory arm. The notes distinguish budget stops, provider interruptions, and submitted outcomes.
- **Decision.** Shrink the target within a real repository, qualify a no-memory reader, and test a concrete piece of transferable history before expanding the sequence.

[Pandas accumulation and recovery](2026-09-20-pandas-accumulation-results.zh.md) · [Claude reproduction](2026-09-28-pandas-accumulation-claude-results.zh.md)

## Oct 27 to 31, 2026 · Require a concrete contribution from the source

- **Problem or observation.** Passing source tests confirmed the source solution. The useful question for transfer was what that success taught a reader about its next task.
- **Experiment.** Give a SymPy development target the source code diff, the original experience card, or no memory, then rerun with a different model configuration. Apply an information-increment check to an xarray source before dispatching its readers.
- **Result.** Both SymPy comparisons missed the full target in all three arms and passed the fixed regression checks. The xarray source passed on its first formal submission. Its captured history lacked the planned cross-layer diagnostic evidence, and the target already contained its main code insight.
- **Decision.** Stop the xarray pilot before the eight planned target runs. Qualify the source's contribution before using a pair to rank memory mechanisms.

[SymPy decision](2026-10-27-rsi-memory-decision-after-sign.zh.md) · [Rerun](2026-10-29-sympy-sign-abs-astra-low-rerun.zh.md) · [xarray source qualification](2026-10-31-xarray-transfer-admission.zh.md)

## Nov 13 to 15, 2026 · Write reusable checks and qualify the reader

- **Problem or observation.** A reader needs a lesson it can verify against the current task. An unstable no-memory baseline makes it hard to attribute a later change to memory.
- **Experiment.** Write cards around a reusable invariant, its scope, and how to check it. Qualify a Claude workflow with independent implementation and review. Run a ten-position SymPy sequence with and without accumulated cards.
- **Result.** The Claude no-memory qualification passed 8/8 on a development task. Both SymPy arms solved the same three positions. The memory arm wrote three cards, delivered cards to six later positions, and had one budget stop with no formal verdict. The ten positions covered eight distinct evaluator contracts.
- **Decision.** Use the qualified reader for follow-up comparisons. Register a multi-repository comparison with target passes per planned position as the primary measure and regression outcomes reported separately.

[Writeback v2](2026-11-13-memory-writeback-v2-design.zh.md) · [Reader qualification](2026-11-14-rsi-weaker-reader-progress.zh.md) · [SymPy sequence](2026-11-15-sympy-sequential-memory-initial-results.zh.md) · [Multi-repository protocol](2026-11-15-multirepo-medium-target-primary-design.zh.md)

## Nov 20 to 26, 2026 · Measure selector cost and verify delivery

- **Problem or observation.** Passing targets alone leaves open whether a selector retrieved useful cards and how much those cards cost to deliver.
- **Experiment.** Compare two selectors on four authored Astropy-style tasks. Run online accumulation across nine repositories and compare frozen cards against empty histories on the 13 positions where both roles received memory. Check delivery in a separate two-repository adapted Continual Learning Bench run.
- **Result.** Both selectors passed all four targets and regressions. The candidate reduced reported tokens from 1,087,548 to 940,101 (13.6%), with one run per arm per task. The nine-repository matched comparison had one gain and 12 ties. In 16 adapted benchmark pairs, the single pair with verified delivery to both roles tied.
- **Decision.** Adopt the combined rule within the Astropy-style experiment on its measured cost. Require delivery evidence when interpreting downstream comparisons and investigate cases where useful history was omitted or the wrong card was selected.

[Selector search design](2026-11-20-multidimensional-memory-rule-rsi.zh.md) · [Benchmark survey](2026-11-24-continual-coding-memory-benchmarks.zh.md) · [Late-stage results](2026-12-07-memory-rule-search-results.md)

## Nov 27 to Dec 7, 2026 · Use four-way controls and retain partial outcomes

- **Problem or observation.** An improved public check can coexist with a missed target. A protocol change can also help an empty-history reader independently of its effect on memory.
- **Experiment.** On one xarray development task, cross the incumbent and candidate protocols with the same historical card and with an empty library. Then vary verification and the handoff from implementation to review while keeping the target fixed.
- **Result.** All 40 cells in the initial ten rounds missed the target and passed the fixed regression checks. At the Dec 4 follow-on checkpoint, 322 scored cells had the same outcome and six remained unknown. The Dec 7 stop record lists 92 scientifically complete follow-on rounds, zero adoptions, and 22 unstarted cells. The final started round had a partial result.
- **Decision.** Retain the incumbent and stop the campaign. Keep unknown and unstarted cells in the report. The adoption record applies to this development task and these protocols.

[Late-stage methods and results](2026-12-07-memory-rule-search-results.md)

## Record the next decision

Copy this format when a result changes what the lab will do next. Use the actual dates. Record the comparison and the criterion for changing course before running it.

```markdown
## YYYY-MM-DD · Name the change in direction

- **Problem or observation.** What failed or surprised us, and which question follows?
- **Experiment.** Which conditions did we compare? Record the task revisions and order, model, budget, evaluator, and decision criterion.
- **Result.** State the planned and scored counts, target and regression outcomes, confirmed delivery, and any unknown or unstarted cells.
- **Decision.** What did we change, stop, or keep? What evidence supported that choice, and where does it apply?

[Plan](relative-path) · [Dated results](relative-path)
```

Link to public plans, code, and summaries. Keep the original run logs in the local experiment archive.
