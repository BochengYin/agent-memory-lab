# long-v1 authoring and execution boundary

`long-v1` is a new Coding Agent Memory Continuity Benchmark suite. It does not
replace or mutate `core-v1`; the completed `core-v1` formal results remain
historically comparable.

## Suite contents

| RepositoryScenario | Source | Ordered CodingTasks | Purpose |
|---|---|---:|---|
| `swe-context-django-16` | SWE-ContextBench Django world | 16 | existing experience/related chain |
| `swe-context-sympy-10` | SWE-ContextBench SymPy world | 10 | existing experience/related chain |
| `swe-context-sphinx-16` | full SWE-ContextBench data | 16 | an additional 8-pair chain |
| `featurebench-pandas-large-3` | FeatureBench full split | 3 | fewer, larger feature tasks |

The suite therefore contains 45 ordered CodingTasks. Every task uses
`code_state_policy: reset` and names one exact revision in a hash-pinned,
offline Git bundle. The synthetic bundle commits preserve the upstream tree
while omitting unrelated Git history. `private/source_metadata.json` retains
the upstream instance ids, revisions, roles, pair map, and source commitment.
Safe repository-internal file symlinks are dereferenced to regular copies before
the candidate becomes agent-visible; absolute, escaping, directory, or broken
links fail closed.

Each hidden authoritative guard is an exact test patch plus upstream
FAIL_TO_PASS/PASS_TO_PASS selectors. Evaluation uses a private copy of the
frozen candidate: a fresh private baseline is created from the task's verified
bundle/revision, then test-patch targets and selector-owned test files are
restored before the hash-verified patch is applied. Candidate `.git` metadata is
not trusted. The candidate cannot
make a failing solution pass by editing or deleting those tests. Django labels,
pytest node ids, bare SymPy test names, and FeatureBench test-file selectors are
normalized separately rather than passed through one ambiguous command form.

## Reproducible builders

- `tools/scenario_builders/import_membench_world.py` converts the existing
  Django and SymPy membench worlds.
- `tools/scenario_builders/build_swe_context_sphinx.py` builds the pinned
  Sphinx chain from the full SWE-ContextBench data and official source mirror.
- `tools/scenario_builders/build_featurebench_pandas.py` builds the three
  pinned large Pandas tasks from FeatureBench.

These are offline authoring tools once their declared input datasets and
mirrors are present. They do not start an Agent or a formal BenchmarkRun.

## Validation and formal-run boundary

Structural validation is free and does not invoke a model:

```bash
uv run memorylab validate-suite \
  --suite benchmarks/coding_agent_memory_continuity/suites/long-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --structural-only
```

The repository contains the scenario data, typed loader, workspace
materialization, authoritative patch staging, and SWE-bench evaluator command
construction. A formal `long-v1` execution additionally requires separately
admitted, digest-pinned evaluator images with the appropriate Django, SymPy,
Sphinx, and Pandas dependency environments. The frozen `core-v1` production
image must not be rebuilt or retagged for this purpose. No `long-v1` formal
manifest or authorization is implied by authoring or validating the suite.

## LongCodeBench separation

`benchmarks/context_pressure/longcodebench-v1/diagnostic.yaml` is deliberately
outside the Coding Agent Memory Continuity suite. Its typed loader requires
`score_namespace: context-pressure` and `included_in_memory_score: false`.
It reports resolved rate by pinned 32K–1M context tier and must never be folded
into `core-v1` or `long-v1` memory scores.

The standalone, credential-free evidence commands are:

```bash
python -m agent_memory_lab.context_pressure.cli verify-artifact \
  --diagnostic benchmarks/context_pressure/longcodebench-v1/diagnostic.yaml \
  --artifact /path/to/LongSWE_Bench.zip

python -m agent_memory_lab.context_pressure.cli report \
  --diagnostic benchmarks/context_pressure/longcodebench-v1/diagnostic.yaml \
  --artifact /path/to/LongSWE_Bench.zip \
  --results /path/to/official-harness-results.jsonl
```

The first command verifies the exact ZIP bytes, tier metadata, declared Arrow
files, and Hugging Face Dataset fingerprints. The second re-verifies that same
artifact before importing exact-schema JSONL verdicts bound to the diagnostic
id, source revision, artifact hash, context tier, `instance_id`, and `num_files`.
A task identity is the exact `(instance_id, num_files)` pair from that Arrow row.
Each tier must contain its own 100 unique, hash-committed row identities; the
sets intentionally differ between tiers. The command emits only a separately
namespaced resolved-rate report with `included_in_memory_score: false`.

These commands do not invoke a model and do not replace the official
LongCodeBench execution harness. Producing the JSONL model verdicts is a later,
separately authorized diagnostic run; it is not a `long-v1` formal run and it
cannot affect the core memory score.

The manifest's six task-id-set commitments were derived from the exact pinned
Arrow streams. Maintainers can reproduce that authoring check (with optional
`pyarrow`, which is not a runtime dependency) using:

```bash
python tools/scenario_builders/verify_longcodebench_task_ids.py \
  --diagnostic benchmarks/context_pressure/longcodebench-v1/diagnostic.yaml \
  --artifact /path/to/LongSWE_Bench.zip
```
