# One-time reusable project OAuth enrollment

This is the only command allowed to display provider OAuth UI. It first checks
the project-owned macOS Keychain item. A `READY` item exits without Docker or
UI; a missing item opens one disposable declared-gateway Agent topology,
performs one official login, exports and registers one stable credential
snapshot, destroys the credential-bearing Agent container, closes the OAuth
bootstrap, and only then persists the project item as `READY`.

The helper path, helper binary SHA-256, and lock root must be the same values
bound into the production project-OAuth-source runtime configuration. The
command never reads an ambient Claude/Codex credential source, never mounts a
host credential directory, and emits only secret-free JSON.

Codex enrollment drives the pinned app-server protocol and inspects its bounded
stdout/stderr entirely inside the disposable Agent container. The trusted root
supervisor initializes the complete production credential-store layout, starts
the provider as capability-free uid/gid `10001`, stops and drains it, and runs
the credential-derived bootstrap-output scanner before returning a fixed
terminal verdict. The dedicated enrollment-only fixed host seam carries the
canonical verification URL, canonical repr-hidden `loginId`, and `userCode`;
`loginId` and `userCode` are
both registered together with the rejecting secret registry before the system
dialog can display the user code. Provider RPC messages and raw stdout/stderr
remain container-local. Nonempty provider stderr is accepted only after that
scan completes and the captured bytes have been discarded inside the container;
incomplete scanning fails closed. The direct non-relay OAuth transport retains
its stricter empty-stderr contract. The relay implementation is tested
feasibility plumbing, not a new independently pinned production contract:
the current official Codex profile continues to hash-bind the two registered
transients and their registration timing, while fresh retained READY-reuse and
H2 evidence bind the live harness that consumes it.

Before the project-only Codex relay starts, one fixed credential-free
`docker exec` samples `process.hrtime.bigint()` in the same Agent container.
The host validates one bounded canonical decimal result with empty stderr and
proven process lifecycle, then conservatively translates the fixed host work
deadline into provider and completion deadlines expressed as canonical
container-monotonic BigInt strings. The provider deadline is at least ten
seconds earlier. Provider execution, close, descendant drain, and credential
scan all consume those decreasing absolute budgets; none restarts a relative
clock. Calibration round-trip latency is also subtracted from the prompt-time
UI budget. A fixed two-second system-UI subprocess cleanup allowance is reserved
as well, so the separate thirty-second login-completion reserve remains whole.

Fresh enrollment emits the fixed
`topology` → `declared_routes` →
`official_login_and_stable_snapshot` → `reusable_source_record` → `cleanup`
stage list under schema `agent-memory-lab.project-oauth-enrollment-live/v2`.
Each stage is only `not_reached`, `passed`, or `failed`; exception text and
provider output are never included. Cleanup is always attempted and a cleanup
failure is the authoritative gate even when an earlier stage also failed. If
any failed path may have persisted a new item, the command transitions that
item away from `READY` to `UNCERTAIN` before reporting failure.

Every `status=failed` result also contains exactly one closed, secret-free
`failure_kind`. Its fixed vocabulary is:

- `topology_open_failed`
- `declared_routes_unproven`
- `oauth_bootstrap_activation_failed`
- `credential_store_preparation_failed`
- `authorization_challenge_unavailable`
- `explicit_user_interaction_failed`
- `credential_capture_failed`
- `official_login_completion_failed`
- `credential_scan_failed`
- `stable_snapshot_export_failed`
- `project_credential_persist_failed`
- `reusable_source_record_unproven`
- `cleanup_unproven`
- `unexpected_internal_failure`

The stage-level `gate`, fixed stages, and `failure_kind` are validated together;
arbitrary exception text can never become a failure kind. When cleanup is
unproven, `cleanup_unproven` takes precedence while any earlier failed stage
remains visible in the stage list.

After cleanup is proven, an admitted fixed local diagnostic may be written to
stderr as `operator_diagnostic=<OfficialOAuthOperatorDiagnosticKind>`. If
cleanup itself is unproven, that diagnostic is suppressed and stderr instead
contains exactly one
`cleanup_diagnostic=<canonical-json>` line. Its JSON has exactly
`credential_container_absence_proven`, `bootstrap_close_status`, and
`bootstrap_close_failed_operation`; status is `closed`, `partial`, `failed`, or
`evidence_mismatched`, and only `partial` may name one of the five fixed close
operations. Container removal and bootstrap close consume one shared absolute
cleanup deadline; the close clock keeps its own policy ceiling but is bounded
by the parent's remaining time. A failed or partial close is never retried in
the same enrollment attempt.

The production credential-store root control path starts from `--cap-drop ALL`
and admits only the fixed capability set `CHOWN`, `DAC_READ_SEARCH`, `KILL`,
`SETGID`, and `SETUID`. `FOWNER` is intentionally absent. Credential-store
preparation therefore creates the provider directory as root, applies its final
owner-only `0700` mode with `chmod`, and only then transfers ownership to uid/gid
`10001` with `chown`. Reversing those last two operations would require
`FOWNER` after ownership transfer or would fail; the fixed ordering keeps that
broader capability out of the container contract. The provider process running
as the Agent user is separately required to have empty inheritable, permitted,
effective, and ambient capability sets.

```bash
uv run python -m \
  tools.feasibility_checks.project_oauth_enrollment.live_enroll \
  --acknowledge-one-time-project-oauth-enrollment \
  --provider claude_code \
  --helper-executable /absolute/private/bin/agent-memory-lab-oauth-keychain \
  --helper-content-sha256 <exact-binary-sha256> \
  --lock-root /absolute/private/locks
```

Run once for `claude_code` and once for `codex`. Later invocations return
`ready_reused` without user interaction. Formal `memorylab run` has no
enrollment path and only accepts a pre-existing `READY` project source.

An `UNCERTAIN` item is never silently replaced. After investigating the failed
lifecycle, an operator may run the same command with the additional exact
`--acknowledge-repair-uncertain-project-oauth` flag. Repair is admitted only
when the existing item is `UNCERTAIN`; it performs another fresh disposable
login and atomically replaces the project item as generation 1.
