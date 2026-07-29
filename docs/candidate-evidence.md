# Candidate evidence and offline replay

Agent Memory Lab cleans mutable workspaces, provider processes, and credentials between benchmark
boundaries. Beginning with the candidate-evidence schema v1, each frozen Attempt snapshot is sealed
under the private run record root before private evaluation starts and before cleanup can run.

## Evidence retained per Attempt

The `AttemptRecord.candidate_evidence` projection binds:

- the repository source revision and exact task-entry product-source snapshot;
- `attempt_delta`, from the preceding evaluated state to this evaluator snapshot;
- `task_cumulative`, from task entry to this evaluator snapshot;
- artifact SHA-256, byte count, sorted changed paths, base/result tree hashes, and the evaluator
  snapshot tree hash;
- the retention class and seal time.

`.git` is excluded because it is deterministic harness control data, not evaluator product source.
No other candidate path is excluded. Artifacts are regular `0o400` files under the recorder-owned
`records/private-candidate-evidence/` directory. That directory is never mounted into the Agent
environment.

Before any patch is written, capture rejects links and special files, verifies stable file identity,
and scans paths plus raw bytes for every exact secret already registered by runtime infrastructure.
This is an exact registered-byte guarantee, not a heuristic credential detector.
Byte-identical files reuse the preceding immutable tree's completed scan verdict; newly added or
modified bytes are always scanned. Each verdict also records its append-only secret-registry
generation, so unchanged files are scanned against every secret registered by later rotations. A
registry lease prevents registration from interleaving between scan and artifact fsync. This keeps
long repository chains incremental without weakening the pre-seal check.
When several registry generations remain to be checked, their keyed and rolling fingerprints are
merged by byte length before the file is traversed. Each distinct secret length therefore requires
one content pass rather than one pass per historical registration batch. A generation registered
during an unlocked standalone scan is still detected by the existing generation check and a bounded
follow-up scan; the production seal lease prevents that interleaving during artifact creation.
Freeze, scan, and artifact fsync share a 120-second host wall-clock safety ceiling. Expiry aborts
the run as infrastructure-invalid before evaluator execution. The standalone journal append occurs
after the alarm is disarmed so an asynchronous signal cannot tear RunRecorder's atomic write/fsync
boundary.

## Replay one Attempt

```bash
uv run memorylab replay-attempt \
  --run-summary path/to/run-summary.json \
  --run-record-file path/to/run/records.jsonl \
  --task-position 3 \
  --attempt-number 7 \
  --output /tmp/replayed-candidate
```

The destination must not exist. Replay fails closed unless all of the following agree:

1. the summary's exact record-source SHA-256, byte count, and record count;
2. the terminal summary commitment and summary semantic SHA-256;
3. the requested Attempt and, when applicable, preceding Attempt identities;
4. the recorded size and SHA-256 of every source snapshot and patch;
5. both the adjacent-Attempt and task-cumulative tree chains;
6. the final evaluator snapshot tree SHA-256.

On success, the command reconstructs the candidate and prints only aggregate private test outcome
counts, the recorded correctness verdict, its availability, and verification booleans. If the
evaluator failed before producing a result, the verdict is `null` and availability is false. Hidden test ids, assertions,
paths, and raw output remain private. Those test observations and the verdict are authenticated as
part of the sealed record journal; this command does not re-run the evaluator or an Agent.

Runs produced before schema v1, including already-cleaned D79 snapshots, cannot recover a missing
candidate patch retroactively. Replay reports that the Attempt predates retained candidate evidence.

## Retention

Formal BenchmarkRun artifacts use indefinite retention. Diagnostic artifacts carry a 90-day
minimum retention gate. There is intentionally no automatic deletion path: a future pruning flow
must first create and verify an independently encrypted, replayable archive. Until that flow exists,
expired diagnostic evidence remains stored rather than being deleted unsafely.
