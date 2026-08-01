# long-v1 formal benchmark execution protocol and authorization boundary

`long-v1` is a new Coding Agent Memory Continuity Benchmark suite. It does not
replace or mutate `core-v1`; the completed `core-v1` formal results remain
historically comparable.

> Historical protocol note: this document continues to describe the unchanged
> `long-v1` ordered-progress and formal benchmark execution history, including
> D97. The new failure-to-memory-to-later-use experiment is versioned separately as
> [`learning-v1`](learning-v1.md). It does not reinterpret or amend any
> `long-v1` outcome, artifact, authorization, or score.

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

The 12 dependency-specific evaluator image routes are declared in
`benchmarks/coding_agent_memory_continuity/suites/long-v1/evaluator-catalog.yaml`.
`tools/long_v1_evaluator_images/image-build.lock.json` binds their upstream
inputs, validated bases, admission manifests, runtime versions, and final image
content IDs. The corresponding builder verifies each input and output digest;
its final admission layer is network-disabled. It never references, rebuilds,
or retags the frozen `core-v1` production image.

The production artifact gate binds the exact checked bytes, not only their
parsed meaning:

- evaluator catalog SHA-256:
  `eb25f45917745a4c29b0dea0a3b9e6b3b4f1e6055ec87b5f08940d22ee4a6f74`;
- evaluator image-build lock SHA-256:
  `4ef30b653a3ba418bfce790397896065ef6bc6953b9398f437451f64805535da`.

Each catalog binding records the exact Python version and every
evaluator-critical distribution/version observed inside its final image. The
admission layer compares those values through `importlib.metadata`; the
production loader also requires the catalog, image-build lock, and each
binding-specific admission manifest to agree exactly. The Pandas route is
additionally bound to upstream source revision
`82fa27153e5b646ecdb78cfc6ecf3e1750443892`; the builder checks that exact
revision and a clean source tree before constructing the network-disabled
admission layer.

## Validation and formal benchmark execution boundary

Structural validation is free and does not invoke a model:

```bash
uv run memorylab validate-suite \
  --suite benchmarks/coding_agent_memory_continuity/suites/long-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --structural-only
```

The repository now contains the complete scenario data, typed evaluator catalog,
workspace materialization, authoritative patch staging, SWE-bench evaluator
command construction, per-route resource profiles, and production composition.
All 45 reference solutions pass their exact routed evaluators. All 12 final
images also pass strict local admission for content ID, `linux/arm64`, and exact
Python and dependency versions. The repeatable end-to-end reference check is:

```bash
uv run pytest tests/smoke/test_long_v1_reference_solutions.py -q -s
```

It completed all four repository chains (16 + 10 + 16 + 3) in the current
working tree. The Sphinx chain includes a reference overlay larger than one
safe process-environment entry; `ReferenceSolutionAgent` applies such files as
bounded, ordered UTF-8 chunks and restarts from an overwrite chunk after any
transport failure. This diagnostic transport is not used by scored Agents.

The checked `long-v1-batch-1-preflight-proposal` expands to 24 BenchmarkRuns:
two CodingAgents × four RepositoryScenarios × three Variants. Across those
runs, the four ordered chains contribute 270 scheduled CodingTask positions.
Generate a credential-free production-bound manifest with:

```bash
uv run memorylab plan \
  --plan experiment_plans/long-v1/batch-1-preflight-proposal.yaml \
  --suite benchmarks/coding_agent_memory_continuity/suites/long-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --output-manifest /tmp/long-v1-bound-manifest.json \
  --bind-production-runtime
```

This command does not invoke a model and is not formal benchmark execution authorization.
`memorylab run` may start only after the final manifest bytes are independently
regenerated and the user explicitly authorizes that exact SHA-256.

The first authorized invocation of manifest
`e038e025f247b3f9dfe6d836e2a58ba7417778d4651b55da061f6fcabc73a24d`
reached position 1 of the first scheduled run, then safely aborted during memory
setup before any Agent phase. Its relative `--artifact-root` propagated to a
harness-owned observation surface, which correctly rejected the non-absolute
path. The run sealed an `InfrastructureInvalid` incident and cleanup evidence;
the remaining 23 runs did not start and no audit, summary, score, or report was
produced. The CLI now resolves all required formal benchmark execution paths before admission,
with a regression test. The incident artifact is retained, and any retry still
requires deterministic manifest regeneration plus fresh exact-manifest
authorization.

A separately authorized retry of the same manifest used absolute formal benchmark execution
paths and passed pristine evaluation, memory setup, and task-entry evaluation
for the first position. It then stopped before any model request because the
suite declared a 14,400-second Agent phase while the frozen production gateway
accepts at most 7,200 seconds. Emergency cleanup was proven safe, but the raw
activation `ValueError` exposed a lifecycle gap: the reached position had a
12-record prefix without `RunAbort`, `PositionSealed`, or a terminal
disposition. That prefix is retained as non-scoreable incident evidence with
SHA-256
`0e44883c6d80fe25777999c65ef46d67a714de0a9fb0c667b4b230ee92493ccb`.

Canonical suite loading now rejects any Agent-phase timeout above 7,200 seconds
before formal artifact creation. `long-v1` uses that supported limit, and an
Agent-phase activation contract `ValueError` is sealed as a reached
infrastructure-invalid abort. The frozen production image and its source
closure are unchanged. Because the suite bytes changed, the `e038...` manifest
and its authorizations cannot be reused; a retry requires a newly regenerated
exact manifest and authorization for its new digest.

At the historical D86 gate, after the complete 3362-pass repository suite,
45/45 reference-position smoke,
and zero-finding final spec/hard-standards reviews, two independent
production-bound manifests were byte-identical. That formal benchmark execution candidate
SHA-256 is
`9e65dc6eabc6a4eeb6da939600de21d55a1b76e800ce15a5a4e8511daceffc31`.
It binds 24 BenchmarkRuns, 270 scheduled positions, five canonical Attempts,
and the 7,200-second Agent phase. Its later authorization and stopped
invocations are recorded below; they consumed their one-time execution
authorizations.

The first authorized invocation of this manifest was rejected before artifact
creation or any BenchmarkRun because the formal project-source readiness gate
found Claude `UNCERTAIN`; Codex remained `READY` at generation 233. No model,
evaluator, or Docker run resource started. The evidence supports the inference
that the earlier unsealed activation exception bypassed normal task-environment
close and left a stale Claude lease, which the next readiness check safely
converted from `IN_USE` to `UNCERTAIN`. The new reached-error path now performs
the standard close/seal flow, but the already uncertain item requires separately
authorized explicit Claude repair. The failed invocation consumed its manifest
authorization; formal benchmark execution requires fresh authorization after repair.

The separately authorized Claude repair completed all five enrollment stages,
returned the project source to `READY` generation 1, and proved disposable
credential-container destruction without persisting provider output or raw
credential material. A fresh exact authorization then started manifest
`9e65dc6eabc6a4eeb6da939600de21d55a1b76e800ce15a5a4e8511daceffc31`.
Thirteen BenchmarkRuns reached and sealed raw `FailedAt` outcomes. The
fourteenth run, Codex / FeatureBench Pandas / AI Wiki No Router, reached
position 1 but aborted in the evaluation phase before an `AttemptRecord` was
created: candidate-evidence capture exceeded its fixed 120-second safety
deadline. Its 21-record journal is retained at SHA-256
`8ac7c64df4bd7b9eade061db3f4d530379e126cfee6e19bbc7344974c738e5e9`
with `RunAbort(partial_state=agent_partial, evidence_integrity=false)`,
`InfrastructureInvalid`, proven environment/credential destruction, safe
resource cleanup, and `batch_continuation_safe=false`. The remaining ten runs
did not start; no experiment audit, summary, score, or report was produced, so
the first thirteen outcomes cannot be published as a formal comparison.

The retained path metadata identified 1,415 newly generated `.pyc` files: the
Pandas evaluator snapshot grew from 54,107,148 to 85,310,660 apparent bytes.
The append-only secret filter previously traversed every newly observed file
once per historical credential-registration generation. It now merges all
pending keyed and rolling fingerprints by secret byte length and traverses the
content once per distinct length, preserving the exact registered-byte check,
the full evaluator-visible tree, and the 120-second ceiling. Candidate-evidence
unit/integration coverage passes 78 tests, and the repository-wide suite passes
3,364 tests with 13 skips. A synthetic 64-generation,
three-length seal of the retained 57-to-90 MiB snapshots completed in 51.483
seconds (13.943 seconds with an empty registry). Any retry still requires two
byte-identical current manifests and fresh authorization for their exact
digest; this stopped invocation cannot be resumed implicitly.

A later fresh authorization started the same D86 manifest and retained 20 run
journals. Nineteen runs sealed raw `FailedAt` outcomes. The twentieth run,
Codex / Django / None calibration, completed positions 1 through 5 on Attempt
1, then aborted while closing the Agent phase at reached position 6. The close
prefix proves revoke, process stop, inflight cancellation, both stream drains,
process/gateway quiescence, and `before_usage_seal_completed`; `usage_sealed`
then returned `operation_failed` about 1.087 seconds after close began. The
142-record journal has SHA-256
`527d9e25ea4e6dddae562909f9ca117cc801ebfb9d2e9f67384ea76fdfaeea24`
and seals `RunAbort(phase=agent, partial_state=agent_partial,
evidence_integrity=false)`, `InfrastructureInvalid`, safe resource cleanup,
and `batch_continuation_safe=false`. Four runs did not start, and no
experiment audit, summary, score, or report was produced.

The fixed abort metadata does not persist the sidecar's internal rejection
predicate, so it cannot by itself prove which usage-exactness check failed. A
credential-free production-sidecar contract test does reproduce the exact
fast `usage_sealed` failure with a valid Codex `response.completed` event just
over the previous 1 MiB observation bound. The current implementation binds
the usage-line and response-event limits at 4 MiB, matching the bounded Agent
process output envelope: a 1 MiB-plus event seals exact model and token usage,
while an event over 4 MiB still poisons observation and fails closed. The new
sidecar program SHA-256 is
`e0906a1422dea8adcf3170cb1468ca4fdf9bc0b5246adc0c08d8b49196ff330b`,
and the corresponding H2 v12 semantic contract SHA-256 is
`c39d915185c1fe0f25115bfd65261b2918150f1ed58138a553fc2f634e13a25d`.
The old retained H2 result and runtime lock are intentionally invalid under
these commitments. A separately authorized D90 run reused existing READY
project sources without repair, enrollment, or UI: Claude and Codex v5/v3
envelopes have SHA-256 `37a7bb41b52e5bfb51b8aa5af77fa000c77a16b9cca77359037d38cd1d88d2d1`
and `1898e333dd53d6f5c1cd96058fd79dde447a37b7cb91cb712e9e3480c389a5fc`,
and the passing H2 artifact has SHA-256
`7dfa26f42ae52eae0b63536d5a8bb05796ed518d512f34378ff85e7c8c9af1f2`.
Two independent runtime-lock builds were byte-identical at SHA-256
`e9cafe6d27437d011e22cc3e2f1ee77019feddb3436caf064bf98a6525529bb4`;
two production-bound manifests were byte-identical at SHA-256
`3d854dc05b8e1c9b10e042e09aa6cccb106dd8fbcc6a4f958d53050af3b595d6`.
The D90 evidence and lock are now historical commitments.

The latter manifest was exactly authorized and executed once as D92. Twenty
BenchmarkRuns sealed raw `FailedAt` outcomes. The twenty-first run, Codex / Django /
AI Wiki No Router, completed positions 1 through 6 on Attempt 1, then reached position
7. Its Agent phase ran about 740.265 seconds. Close completed revoke, process stop,
inflight cancellation, both stream drains, process/gateway quiescence, and
`before_usage_seal_completed`; `usage_sealed` rejected about 1.352 seconds into its
independent 120-second close budget. The 165-record journal SHA-256 is
`2220fb6b847933069645922d0d26a637b82b3f76804e767fbe23dab498a3c5f7`.
The remaining three runs did not start. Cleanup was proven safe, and no MemoryAudit,
summary, score, or report was produced.

The D92 artifact proves the terminal rejection boundary but, like D89, predates the
new safe reason-code field and therefore cannot prove which internal predicate fired.
Given the repeated boundary and the credential-free reproduction, a Codex completed
event above the fixed 4 MiB buffer remains the strongest evidence-backed inference,
not an artifact-proven fact. The repair removes that fixed event-size dependency:
Codex SSE data is validated by a selective streaming JSON observer with maximum
nesting 256, selected strings bounded at 4096 bytes, and number tokens bounded at 128
bytes. Large irrelevant fields are consumed without accumulation; model identity and
usage are still extracted exactly; malformed JSON still fails closed; no response body
is persisted. Streaming UTF-8 decoding is fatal, selected paths use collision-free
component-array identities, and only the four JSON whitespace code points are accepted.
An 8 MiB-plus valid event seals exact model and usage in the local
contract test, while the same event with trailing malformed JSON is rejected.

Future terminal rejections return only an allowlisted, binding-checked reason code
such as `response_event_malformed`, `response_model_inexact`, or
`response_stream_incomplete`; the partial close record retains that enum and never raw
provider data. The current sidecar SHA-256 is
`c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933`, and the
current H2 v12 semantic contract SHA-256 is
`1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773`.
This change intentionally invalidates the D90 H2 result, runtime lock, and D91/D92
manifest for any new execution. At that point the gate reopened and required fresh
READY-reuse H2, byte-identical runtime-lock builds, byte-identical exact-manifest builds,
and a new exact-manifest authorization before another formal benchmark execution.

A D94 retry retained fresh Claude v5 and Codex v3 READY-reuse envelopes, then stopped
at the canonical H2 gate `codex_cleanup_unproven_streams_drained`; it did not create a
runtime lock, manifest, or BenchmarkRun. The fixed failure label did not retain the
internal close predicate. A credential-free real-subprocess regression subsequently
reproduced the same close result when a valid terminal notification was parsed before
a delayed `turn/start` response: unread stdout tail used the closed notification
allowlist, while the already parsed pending queue was rejected wholesale. Both sources
now share the exact same allowlist and identity validation. The contract binds that
ordering policy, while unknown, response, duplicate terminal, late item, and mismatched
identity frames remain fail closed. The D94 failed H2 remains immutable historical
evidence and cannot satisfy the fresh-H2 gate.

The next authorized H2 attempt stopped before model execution because the Codex project
source had fail-closed to `UNCERTAIN`; its cleanup-proven artifact SHA-256 is
`d6df7ceae8aa33ed7bb006e667448b79ceb7a4543f889eb9b527ca7478978cb4`.
An independently authorized official-UI repair returned that source to `READY`
generation 1. One later authorized H2 process exited successfully, but its stdout was
not retained and therefore was deliberately excluded from the evidence chain. A fresh
authorization produced the retained D96 passing artifact SHA-256
`07726e4e0f7348dddf7744b5480bfc0979be178245e22d3b99586d93b157505c`.
It binds the current contract and sidecar exactly, proves cleanup, persists no raw
credential values, and retains received/provider/denied counts of Claude `5/5/0` and
`5/5/0`, plus Codex `10/5/5` and `8/5/3`, across 14 of the allowed 16 model turns.

Two independent D96 runtime-lock builds were byte-identical at SHA-256
`8f98f44761c3eb5c767decfbd2c73d7075725627c7dff8a03f1fbdf4a91b0df7`.
After updating the checked runtime lock, two independently resolved production-bound
manifests were byte-identical at SHA-256
`3dd8c85b547ac15f544fa095f3959bfe55f9ef2bdd3d2ae6954eae8efbf18a20`.
The manifest binds 24 BenchmarkRuns and 270 CodingTask positions. Its later authorized
partial execution is recorded below; that exact-manifest authorization is consumed.
The complete post-review repository suite is `3373 passed / 13 skipped`, including
both 8 MiB-plus streaming-event regressions, the catalog exact-byte and streaming
JSON/UTF-8 regressions, and all long-v1 reference chains.

The subsequent authorized execution of that manifest is retained as D97 historical
evidence. Its first nine BenchmarkRuns each exhausted five Attempts at position 1 and
sealed `FailedAt`; the legacy scheduler incorrectly started the next BenchmarkRun after
each terminal benchmark failure. The tenth started run, Claude / Django, stopped during
production gateway Agent close after its third Attempt and sealed `RunAbort` /
`InfrastructureInvalid`. The remaining fourteen BenchmarkRuns never started. No complete
experiment MemoryAudit, summary, formal score, or report exists, and the first nine
outcomes cannot be published as a standalone formal comparison. The manifest
authorization is consumed. Because this execution predates the lane-bound manifest and
`ExperimentPaused` status contract, it is retained incident evidence rather than a
checkpoint that the new resume protocol may silently continue.

## Formal benchmark execution pause and resume protocol

Every new production-bound manifest records a `provider_lanes_fifo` protocol rather than
leaving concurrency as process-local behavior. Claude and Codex use distinct lanes with
stable lane/provider/CodingAgent identities and lane-local ordered run ids. Each lane is
strictly serial, so no provider has more than one active BenchmarkRun; the total maximum
is two. OAuth lease, gateway, container, workspace, recorder, candidate evidence,
credential destruction, and cleanup evidence are isolated by lane.

Any `BenchmarkRunOutcome.FailedAt`, including `Exhausted(max_attempts)`, atomically moves
the experiment scheduler to `PAUSE_REQUESTED`. No lane may claim a new BenchmarkRun.
The triggering lane cannot advance, and an active peer cannot start another Attempt,
CodingTask, or BenchmarkRun. At its next safe lifecycle seam the peer revokes its grant,
stops and reaps processes, cancels inflight work, drains streams, closes the gateway,
destroys the credential/environment state, and seals its exact record prefix plus
cleanup/isolation evidence. This is a neutral partial pause, not `RunAbort`,
`InfrastructureInvalid`, `BenchmarkInvalid`, or `ExperimentContaminated`.

Races have deterministic evidence semantics. If both lanes have already sealed
`FailedAt`, both runs remain completed and the lowest manifest ordinal is the recorded
trigger. If pause reaches a peer that has already sealed another terminal outcome, that
run remains completed; if it is still active, it must neutral-close. Only after every
active lane is completed or safely neutral-paused may the scheduler seal
`ExperimentPaused`.

If a peer seals a structurally neutral pause graph but its cleanup or isolation proof is
insufficient, or if the completed triggering `FailedAt` run lacks isolation evidence, the
scheduler seals `PAUSE_BLOCKED` / `ExperimentPauseBlocked` after every active lane has
closed. This state preserves the blocked prefix without inventing `RunAbort` or a failure
disposition, sets `resume_permitted=false`, and creates no resume-authorization request.

If the bounded pause-drain deadline expires, the global start gate remains closed while
the parent force-stops and reaps every remaining isolated worker process group using a
separate short force-stop budget, including descendants left after a lane leader exits.
Only after all writers are gone may it inspect records. Interrupted records have a fixed
64 MiB observation ceiling; an oversized source is classified unsafe before open, hash,
or decode.
A terminal or neutral pause already sealed at the deadline edge keeps its real meaning;
otherwise the run is sealed in a distinct timed-out partition of `PAUSE_BLOCKED`. That
evidence proves only worker reap and an opaque digest/size of stable record bytes when
available. It explicitly does not prove a safe lifecycle seam, credential destruction,
environment close, or isolation, and never invents a `RunAbort` or failure disposition.
The parent wait set contains both worker sentinels and a one-shot process-shared pause
notification. A child publishing durable `FailedAt` therefore wakes an otherwise unbounded
wait and starts the drain deadline; the wake itself is not treated as deadline expiry.

Ready workers use a two-phase reduction under that same 64 MiB uncommitted-record ceiling.
Every reaped worker, including a post-fork uncertain `Process.start()`, is first recovered
through the pinned artifact-root/no-follow records chain. Durable `Completed`, `FailedAt`,
`RunAbort`, and neutral-pause terminals keep their protocol meaning. All recoverable `FailedAt`
terminals in the ready batch are then sealed before any lower-ordinal
worker/recovery error is resolved. A peer that has exited without an accepted run or neutral-pause
terminal is archived only after reap, then represented by `WorkerExitedUnsealedRunEvidence` with
its truthful exit code and bounded opaque record observation. Safe-seam, credential-destruction,
environment-close, isolation, resume, `RunAbort`, and failure-disposition claims remain false, so
the result is scoreless, non-resumable `PAUSE_BLOCKED`. If no `FailedAt` is recoverable, the
original worker/recovery error remains authoritative and no experiment pause is synthesized.

Pause publication and lifecycle start are ordered at a short reservation seam; the
cross-process lock never surrounds `Process.start()` or Agent/container lifecycle I/O. A reserved
launch failure remains `NotStarted` and may yield to a concurrently recoverable `FailedAt` only
when it is explicitly proven that `BaseProcess.start()` was never invoked. At or after that call,
worker creation is uncertain and the run is no longer NotStarted. If a separate recoverable
`FailedAt` exists and the process group is conclusively reaped, durable records are recovered
first; only a run with no accepted terminal is archived as `WorkerExitedUnsealedRunEvidence` and
the experiment seals non-resumable `PAUSE_BLOCKED`; without
that trigger, the original launch error remains authoritative. The pool retains the process until
bounded process-group stop/reap succeeds, even when its first cleanup attempt fails. If final reap
cannot be proven, no pause status may claim worker cleanup.

The canonical partial status binds the exact manifest bytes, trigger run and bounded
allowlisted outcome projection, completed run ids and canonical `records.jsonl`
commitments/paths, trigger-time closing runs, final
neutral partial runs, and the exact NotStarted suffix for every lane. NotStarted runs are
not failures, and a neutral partial run is not rewritten as NotStarted. A paused status
must state that MemoryAudit, complete summary, and formal score were not generated. The
all-terminal barrier permits experiment-level audit, complete summary, score, and report
only after every manifest BenchmarkRun reaches a protocol-allowed terminal state.

Resume is manifest-bound and separately authorized. Its canonical request re-verifies
the original manifest bytes, paused-status bytes, completed and neutral-partial record
commitments/paths, completed run ids, and every lane's paused prefix and NotStarted
suffix. Any manifest, status, records, id, or suffix drift fails closed. All earlier
exact-manifest and resume authorizations are consumed; a resume requires fresh explicit
authorization for the exact current request bytes.

The status/request wire never copies arbitrary `ProtocolFailed.reason` text. It retains
only the failure kind plus allowlisted `max_attempts`, mechanism phase, or protocol actor;
the exact raw outcome remains verifiable through the committed records source. Every
neutral paused run has matching closing evidence.

An isolated pause operation stages the request first and publishes the matching status
last as the epoch commit marker. Each file is fully written and fsynced under a private
same-directory staging name, then atomically renamed with no replacement to
`formal-benchmark-execution/status/epoch-N.json` and
`formal-benchmark-execution/resume-authorization-request/epoch-N.json` artifacts.
`PAUSE_BLOCKED` creates only the status artifact.
`memorylab status --artifact-root <artifacts>` validates and renders the latest status.
`memorylab resume` requires those exact epoch paths plus a fresh
`--authorize-exact-resume-request-sha256`; the historical exact-manifest authorization
is a different scope and is rejected. Runtime preflight is reversible and starts no
BenchmarkRun; a failed preflight leaves the request unconsumed and still requires a new
explicit CLI invocation to retry. After successful preflight, all control bytes and
records commitments/paths are revalidated through a pinned artifact-root descriptor and
a no-follow ancestor chain; the full ancestor/file identity must match the preflight read.
Control directories are created through that same pinned root, and each bound parent link is
fsynced even when a retry observes a pre-existing directory.
The CLI applies the same canonical epoch check and 1 MiB bound before hashing request
authorization bytes. The accepted request digest is then
exclusively sealed under `formal-benchmark-execution/resume-authorization-consumed/`
immediately before dispatch, making it one-shot.
Live records receive their first seal through the same rooted no-follow chain. Paused and
blocked run trees move only between pinned owner-controlled directories via atomic no-replace
rename after every required ancestor link is rebound and fsynced, so a retry, ancestor symlink, or
occupied epoch cannot redirect, overwrite, or make unreachable the run workspace, candidate
evidence, or records. A restored `RunAbort` must, before preflight or authorization consumption,
re-prove an unreached first-position abort, no `PositionReached` prefix, safe emergency cleanup,
`batch_continuation_safe=true`, and its exact incident kind/actor/integrity-to-disposition mapping.

Terminal-sealed completed BenchmarkRuns are never rerun. A neutral partial run retains
its old epoch and record prefix, then—only after full resource, credential, gateway,
environment, and workspace cleanup is proven—restarts from that BenchmarkRun's initial
state in a new epoch. It does not restore a candidate patch or provider session, because
neither may be persisted or transferred. The new epoch stays in the same provider lane
and precedes that lane's NotStarted suffix.

These workflow changes do not modify `core-v1`, any historical formal score, retained
manifest digest, or the frozen production image. They do not authorize image rebuild or
retag, OAuth repair/enrollment, H2, or a provider-backed BenchmarkRun. Raw credentials,
provider payloads, private evaluator details, and candidate patches remain forbidden in
status/resume artifacts and documentation. All current and historical manifest
authorizations are consumed; there is no live formal benchmark execution authorization.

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
separately authorized diagnostic run; it is not a `long-v1` formal benchmark execution and it
cannot affect the core memory score.

The manifest's six task-id-set commitments were derived from the exact pinned
Arrow streams. Maintainers can reproduce that authoring check (with optional
`pyarrow`, which is not a runtime dependency) using:

```bash
python tools/scenario_builders/verify_longcodebench_task_ids.py \
  --diagnostic benchmarks/context_pressure/longcodebench-v1/diagnostic.yaml \
  --artifact /path/to/LongSWE_Bench.zip
```
