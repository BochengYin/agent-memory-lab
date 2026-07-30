# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory
mechanisms across ordered coding work. The frozen v8.1 protocol and implementation
order are defined in [`docs/design.zh.md`](docs/design.zh.md); canonical domain
language is summarized in [`CONTEXT.md`](CONTEXT.md).

The working tree implements Steps 1 through 10 as credential-free/local vertical
slices plus immutable retained evidence from completed and safely stopped,
exactly authorized formal executions. The D79 core-v1 exact-manifest Step 10
completed all six scheduled BenchmarkRuns. The later long-v1 attempts remain
non-scoreable incident evidence. The exactly authorized D92 execution of the D91
manifest safely stopped during the twenty-first BenchmarkRun and produced no audit,
summary, or score. Its recurrence of the terminal `usage_sealed` surface is now
repaired without another fixed-size Codex completed-event buffer, and the production
evidence gates were intentionally opened again. A later D94 READY-reuse check passed for
both providers, but its canonical H2 stopped before formal execution because the Codex
app-server close path rejected an already parsed, valid terminal notification. That
ordering race is now covered by a real-subprocess regression. After an explicit Codex
project-source repair, D96 retained fresh passing H2 evidence, two byte-identical
runtime-lock builds, and two byte-identical production-bound manifests. Formal execution
is now blocked only on fresh authorization for the exact current manifest described
below. The implementation includes:

- Disposable container and process feasibility checks that do not inspect host
  credentials.
- The typed protocol core, validators, policy resolution, append-only run records,
  authoritative guard verification, transactional memory setup/cleanup, isolated Git
  workspaces, diagnostic Docker execution/evaluation, retries, ordered CodingTasks,
  regression evidence, audit, and raw/effective outcome plus disposition separation.
- Claude Code and Codex agent adapters and setup renderers exercised only through
  deterministic local contracts; no provider is invoked by the default suite.
- Pinned `AIWikiNoRouterMemory` and Self Improvement Loop mechanism adapters, plus
  `NoneMemoryMechanism`, seeded-readonly, and synthetic diagnostic mechanisms.
- The four-task Flask `flask-extension-sequence` scenario and hash-pinned `core-v1`
  suite, validated with the local ReferenceSolutionAgent rather than a real model.
- The separate hash-pinned `long-v1` suite: 16 Django, 10 SymPy,
  16 Sphinx, and three large FeatureBench/Pandas CodingTasks (45 total), with
  per-task offline Git revisions, private authoritative SWE-bench test patches,
  and a 12-route digest-pinned evaluator catalog. It leaves the completed
  `core-v1` suite unchanged. See
  [`docs/long-v1.md`](docs/long-v1.md).
- A separately namespaced LongCodeBench context-pressure diagnostic, explicitly
  excluded from both core and long memory scores.
- Deterministic experiment manifests, a balanced scheduler, outcome/regression/
  efficiency metrics, JSON and Markdown reports, and the `memorylab` CLI.
- A separate three-run Claude D79 forensic plan that reacquires per-Attempt candidate
  evidence without running Codex or changing the historical core-v1 score. See
  [`docs/claude-d79-forensic-rerun.md`](docs/claude-d79-forensic-rerun.md).

Steps 1 through 9 have passed repository-wide credential-free/local verification. The
historical core-v1 Step 10 exact-manifest gate completed: all six D79 formal
BenchmarkRuns were sealed, audited, and scored without an infrastructure-invalid,
benchmark-invalid, or experiment-contaminated disposition. This single repetition is
execution evidence, not a statistically sufficient mechanism comparison. The older D71
completed execution remains immutable historical evidence. The intervening D76
current-runtime execution stopped safely at a reached `RunAbort`; it produced no
experiment-level summary or score and does not add a mechanism-comparison result.
The historical D77 fix raised both bounded Codex response-event observation limits
from 64 KiB to 1 MiB. D92 reproduced the same terminal `usage_sealed` surface above
the later fixed 4 MiB event buffer. Codex now uses bounded-state selective streaming
JSON validation, so irrelevant large response fields are neither accumulated nor
persisted; Claude retains its 4 MiB event bound. D90 H2 evidence, its runtime lock,
and the executed D91/D92 manifest are historical because their gateway-program
commitment predates this repair. D96 closed the replacement live-evidence and
deterministic-build gates. The current formal gate now requires only a new authorization
for exact manifest
`3dd8c85b547ac15f544fa095f3959bfe55f9ef2bdd3d2ae6954eae8efbf18a20`;
Step 10 has not run for those bytes. Final post-repair repository verification is
`3373 passed / 13 skipped`, including all 45 reference positions through their exact
routed evaluators, both large-event streaming regressions, and the final exact-byte/
JSON/UTF-8 review regressions.

Useful free local commands include:

```bash
uv run pytest

uv run memorylab validate-suite \
  --suite benchmarks/coding_agent_memory_continuity/suites/core-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --evaluator-image swe-chain@sha256:b5bf087e258648eb81438dab7a8b8a841309202899e65ff6f4f3143ebde72d0f

uv run memorylab validate-scenario \
  --scenario-root benchmarks/coding_agent_memory_continuity/repository_scenarios/flask-extension-sequence \
  --suite benchmarks/coding_agent_memory_continuity/suites/core-v1/suite.yaml \
  --evaluator-image swe-chain@sha256:b5bf087e258648eb81438dab7a8b8a841309202899e65ff6f4f3143ebde72d0f

uv run memorylab plan \
  --plan experiment_plans/core-v1/batch-1-preflight-proposal.yaml \
  --suite benchmarks/coding_agent_memory_continuity/suites/core-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --output-manifest /tmp/resolved-experiment.json

uv run memorylab plan \
  --plan experiment_plans/core-v1/claude-d79-forensic-rerun-v1.yaml \
  --suite benchmarks/coding_agent_memory_continuity/suites/core-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --output-manifest .private-artifacts/manifests/claude-d79-forensic-v1.json \
  --bind-production-runtime

uv run memorylab score \
  --experiment-manifest /tmp/resolved-experiment.json \
  --run-summary path/to/run-1-summary.json \
  --run-record-file path/to/run-1/records.jsonl

uv run memorylab replay-attempt \
  --run-summary path/to/run-1-summary.json \
  --run-record-file path/to/run-1/records.jsonl \
  --task-position 3 \
  --attempt-number 7 \
  --output /tmp/replayed-candidate
```

The two validation commands fail closed unless the evaluator image is an exact
`name@sha256:<digest>` reference already present in the local Docker daemon. They do
not pull or build an image, inspect credentials, start an Agent, or invoke a model.
Executable validation resolves suite-owned policies, verifies scenario membership and
content hash, materializes every CodingTask, and runs both the pristine task-entry and
Attempt evaluation plans so attempt-only selectors are exercised. Every planned
observation must finish as `PASS` or `FAIL`, guard assets must remain verified, and all
evaluator containers must be proven removed.

For schema/hash checks when Docker is intentionally unavailable, replace
`--evaluator-image ...` with `--structural-only`. That mode prints `Structural only:
executable baseline UNVERIFIED` and must not be treated as executable validation.
The same structural command can target
`benchmarks/coding_agent_memory_continuity/suites/long-v1/suite.yaml`. Executable
`long-v1` validation and production composition use its checked 12-route evaluator
catalog and image build lock. All 45 reference solutions and all 12 exact image
admissions pass locally, including exact dependency-version checks. Production
artifact creation also pins the exact catalog and build-lock file bytes. These
images do not reuse, rebuild, or retag the frozen
`core-v1` image; readiness and manifest generation still do not authorize a formal run.

`memorylab plan` validates and displays the resolved run count, balanced order,
independent Agent/close deadlines, and maximum-duration estimate without starting a
run. The checked-in `batch-1-preflight-proposal.yaml` is a planning/feasibility proposal,
not formal BenchmarkRun execution authorization. Its single repetition is deliberately
minimal and does not claim statistical sufficiency. `memorylab run` re-resolves the
original plan, suite, scenario store, policies, and schedule; requires their result to
exactly match the resolved manifest; and requires a current-invocation
`--authorize-exact-manifest-sha256` value bound to that manifest's exact bytes. The
authorization is intentionally not stored in the plan or resolved manifest. The command
still fails closed without a complete production runtime composition and does not create
the requested artifact root before that composition and plan-wide formal admission pass.

`memorylab score` and `memorylab report` require one `--run-record-file` for every
`--run-summary`, paired in argument order. Each summary is a deterministic cache bound
to its append-only `records.jsonl` by a source seal and exactly one terminal summary
commitment. Scoring verifies the commitment's exact record prefix and recomputes the
summary semantic SHA-256, so records remain the sole fact source; missing, unsafe,
malformed, mismatched, or summary-tampered evidence fails closed.

Every newly frozen Attempt snapshot also seals private candidate evidence before private evaluation
and mutable runtime cleanup:
the task-entry source snapshot, adjacent-Attempt delta, task-cumulative patch, artifact seals,
changed paths, source revision, and exact evaluator tree hash. `replay-attempt` verifies the same
summary/record commitment plus both patch chains before reconstructing a read-only candidate. It
reports only aggregate recorded outcomes and the committed verdict when available; it does not expose or re-run
hidden tests. Formal evidence is retained indefinitely. Diagnostics have a 90-day minimum retention
gate, but no artifact is pruned without a future independently encrypted replay archive. See
[`docs/candidate-evidence.md`](docs/candidate-evidence.md) for the complete contract and the explicit
limitation for historical runs whose candidate snapshots were already cleaned.
Pending append-only secret-registry generations are merged by byte length before new or modified
candidate bytes are scanned, avoiding one full traversal per historical registration while retaining
the exact registered-byte guarantee and the fixed 120-second seal deadline.

The deterministic local image/runtime gate is closed at current Agent image
`sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`,
derived from exact parent
`sha256:962fd586896fcc75292619fa8df07e1bca3c25944547a3722103e99f5e23f9dd`
(itself provenance-bound to
`sha256:5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65`),
and evaluator image
`sha256:9ad3bb0e7fbb290c64f7a84a14f918f2155166200e4fb8941405ed34fdc08b10`;
local verification combines exact image admission with topology inspection of the
relay, tool surface, isolation, and provider-aware Codex workspace-write seccomp
contract. The retained D78 evidence proves both project-owned OAuth sources were
`READY` at that gate. A later D87 formal preflight found Claude `UNCERTAIN` and
Codex `READY`; separately authorized Claude repair restored the source to
`READY` generation 1. A fresh exact-manifest invocation then sealed thirteen raw BenchmarkRun
outcomes before a fourteenth run safely stopped on the candidate-evidence
deadline. No experiment audit or score was produced. The scan-complexity fix is
covered by unit/integration and retained-snapshot performance evidence; formal
retry still requires fresh exact-manifest authorization.
The next authorized invocation retained 20 journals: 19 raw `FailedAt` outcomes,
then a reached-position-6 infrastructure `RunAbort` in Codex / Django / None
calibration when terminal `usage_sealed` failed. The remaining four runs did not
start and no audit, summary, score, or report was produced. Cleanup was safe and
no Agent Memory Lab Docker resource remained. A credential-free integration
regression reproduces the exact failure above the former 1 MiB response-event
bound; the current bounded fix and its new H2 commitment are documented in
[`docs/long-v1.md`](docs/long-v1.md).
Historical D90 READY-reuse envelopes passed through the declared gateways, and the
D90 H2 v12 provider-native hook live result passed with cleanup proven and its then
exact 4 MiB gateway-program commitment in the canonical preimage. The READY-reuse
commands used two tool-free turns per provider and neither enrolled nor repaired OAuth.
Enrollment is the only path allowed to display provider OAuth UI; later H2 and formal
runs can only reuse pre-existing READY project Keychain items. Current retained OAuth
evidence requires `agent-memory-lab.claude-oauth-refresh-live/v5` for Claude and
`agent-memory-lab.codex-declared-gateways-refresh-live/v3` for Codex. Claude v4 and
Codex v2 envelopes are historical evidence only and are rejected by the current
runtime lock. The pre-D51 live-login entrypoints are retired as current gates; only
the explicit project enrollment command may start provider login or OAuth UI.
The current H2 v12 contract SHA-256 is
`1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773`;
its sanitized capture/live result/provider evidence/project OAuth lifecycle/model
observation schemas are v8/v10/v8/v1/v3. The live result and contract both bind the
exact production gateway sidecar source SHA-256, so a pre-D73 H2 artifact is rejected.
The current production gateway sidecar
program SHA-256 is
`c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933`.
Codex completed events are now validated by a bounded-state selective streaming JSON
observer: nesting, selected strings, and numeric tokens remain bounded, but irrelevant
large response fields are never accumulated or persisted. Fatal streaming UTF-8,
component-array path identity, and exact JSON whitespace rules close byte/path
ambiguity; malformed events still fail closed. Terminal seal rejections retain only an allowlisted reason code in the partial
record, so future incidents can distinguish malformed response evidence, model drift,
incomplete streams, and other exactness failures without provider bodies.
Codex app-server close now validates already parsed pending notifications and unread
stdout tail notifications through the same closed allowlist. A delayed `turn/start`
response may therefore follow valid terminal notifications without causing a false
`streams_drained` failure; unknown methods and mismatched thread/turn identities still
fail closed.

The D90 runtime lock was regenerated twice from its fresh live evidence with
byte-identical output; its historical SHA-256 is
`e9cafe6d27437d011e22cc3e2f1ee77019feddb3436caf064bf98a6525529bb4`.
Two independently resolved, production-bound manifests were also byte-identical;
the resulting D91/D92 long-v1 Step 10 manifest SHA-256 was
`3d854dc05b8e1c9b10e042e09aa6cccb106dd8fbcc6a4f958d53050af3b595d6`.
It was exactly authorized and executed once. Twenty BenchmarkRuns sealed raw
`FailedAt` outcomes; the twenty-first, Codex / Django / AI Wiki No Router, completed
positions 1 through 6 on Attempt 1 and reached position 7 before Agent close failed at
`usage_sealed`. The 165-record journal SHA-256 is
`2220fb6b847933069645922d0d26a637b82b3f76804e767fbe23dab498a3c5f7`.
The remaining three runs did not start, cleanup was proven safe, and no experiment
audit, summary, score, or report was produced. The D90 H2 result, runtime lock, and
D91 manifest are now historical evidence only because the current gateway source and
H2 contract commitments changed. D96 retained a passing H2 artifact with SHA-256
`07726e4e0f7348dddf7744b5480bfc0979be178245e22d3b99586d93b157505c`;
two independent runtime-lock builds were byte-identical at
`8f98f44761c3eb5c767decfbd2c73d7075725627c7dff8a03f1fbdf4a91b0df7`, and two
production-bound long-v1 manifests were byte-identical at
`3dd8c85b547ac15f544fa095f3959bfe55f9ef2bdd3d2ae6954eae8efbf18a20`.
The latter binds 24 BenchmarkRuns and 270 CodingTask positions and has not been run;
Step 10 requires fresh authorization for that exact digest. The historical D79 manifest
`05e8da70bf7b86cd38eda6ce8b247713592bb4137093bcd742d05e451db5c22f`
was exactly authorized and completed all six scheduled core-v1 runs. Every disposition is
`Scored`, every audit is `clean`, every terminal summary commitment re-scores from its
sealed record source, and the counts for `InfrastructureInvalid`, `BenchmarkInvalid`,
and `ExperimentContaminated` are all zero. Codex completed 4/4 positions on Self
Improvement Loop, AI Wiki No Router, and none calibration, with every position green on
Attempt 1. Claude completed prefix 2 for all three variants: positions 1 and 2 went
green on Attempts 1/2, 1/8, and 1/1 respectively; position 3 exhausted the canonical
10-Attempt policy and position 4 was not reached. The canonical score/report JSON
SHA-256 is `e89d547a5fd4e5b82242a99c27441787b80561ff0cb98a8b9b0a77bd4a78b97c`;
the Markdown report SHA-256 is
`4b86f3e4954a9cb30d78a7958a4bfced8735482ac2e60686399c10dd28f4e307`.
Codex model-turn/tool-action/token totals are `4/41/923498`,
`4/126/2132298`, and `4/39/727297` in that variant order. Claude totals are
`unavailable/unavailable/60815`, `339/314/104526`, and `251/239/79771`.
All six runs have complete regression coverage and zero persistent visible or hidden
regressions. Five are regression-free; Claude Self Improvement Loop recovered from one
regression-introducing Attempt (`1/13`) and therefore has regression-free-run rate
`0/1`, while Claude AI Wiki and none are `0/19` and `0/12` introducing Attempts and
Codex is `0/4` for each variant. Latency and monetary cost were unobserved for all six
runs, so the report does not invent either metric.
The historical D75 manifest `cdc396845899af8f6734c3764e8658e46fbd6d8f51f7fe4536e5c9f39950bc66`
was also exactly authorized, but its D76 formal execution safely stopped at a reached
`RunAbort` in task position 4 of the Codex AI Wiki No Router run. That close barrier
completed through `before_usage_seal_completed` but `usage_sealed` failed closed; the
run was classified `InfrastructureInvalid`, emergency cleanup was proven safe, the
remaining four runs did not start, and no experiment audit, summary, score, or report
was produced. This was not an OAuth failure, and no `aml-*` Docker resource remained.

The retained D78 Claude v5 and Codex v3 READY envelopes have SHA-256
`4832ff92c7c6873412286ec732ed97cbeb2ac52ad3fbf6b5a6335d6de674093b`
and `52c8a3278bb42fdd5dde29026b7ce65d3aad74dc1710fc69d5ec592536a1315b`.
The D78 passing H2 result has SHA-256
`a28585aae5cd2463f668f6dbb5a6eb3700f0f4dbd267834f16ac07deff20c6ac`.
The historical D71 authorized formal manifest has SHA-256
`5c2a849c5109071bef2091f59d6fd6e05810bdfa995d28c762e7213bf7d34723`,
and its canonical score/report JSON has SHA-256
`23184c223f79435dcddccc63f0bac514422da92a29c38a6fa6de0ada66ea9d50`.
Codex completed all four positions for all three mechanism variants. Claude reached
completed prefixes of three, three, and two positions for Self Improvement Loop,
AI Wiki No Router, and the none calibration respectively; each later failure was a
clean benchmark outcome rather than an evidence or infrastructure failure.
These D71/D72 hashes remain immutable historical evidence. Their old or absent
gateway-program binding could not close the then-current D73 gates and cannot bind the
historical D77/D78 gateway/runtime evidence; the D90 commitments above supersede
them for any new formal execution.

The separate credential-free D53 proof runs the current production image with
`--cap-drop ALL` and adds exactly `CHOWN`, `DAC_READ_SEARCH`, `KILL`, `SETGID`,
and `SETUID` for root-only credential-store preparation. It requires Agent/provider
uid 10001 to retain no permitted or effective capabilities and proves the production
`mkdir -> chmod -> chown -> verify` preparation order without `FOWNER`,
`DAC_OVERRIDE`, privileged mode, a bind mount, or credentials.

Claude v5 retains the corrected confinement semantics first introduced by historical
v4: it does not compare `/home/agent`, `/workspace`, and `/tmp` across whole Agent
Attempts, because provider session, cache, and workspace writes are expected there.
It instead combines an exact pre/post snapshot around only the same-action, quiescent
forced-expiry mutation, Docker inspection proving a read-only rootfs with the exact
declared tmpfs topology and no host mounts, and a bounded terminal scan for then-known
access/refresh secret encodings. That scan is deliberately limited: it does not claim
coverage of transient, deleted, or derived encodings. The credential-free hook
relay assigns one non-reusable dispatch id per provider delivery and only replays a cached
result for a transport retry of that same id; it does not claim provider-level
exactly-once. These checks are documented under `tools/feasibility_checks`; no formal
rerun is implicitly authorized by the completed Step 10 execution. Any future formal
execution remains subject to a newly generated exact manifest and its own authorization.

Claude READY-reuse materialization failures retain only one of four fixed outer phases.
After a proven bootstrap abort, an `initial_generation` failure may additionally retain
the separately pinned `claude-ready-reuse-materialization-diagnostic-v1` contract
(`754dac296a5501d5b8e8e193b5d325f6bedcb2768b7b98ecb1c2abd72cecf5a9`): one closed
internal phase, three request counts, and seven credential-state booleans. It never
retains token or scope content, provider output, or raw exceptions, and it does not
widen the declared OAuth routes.
