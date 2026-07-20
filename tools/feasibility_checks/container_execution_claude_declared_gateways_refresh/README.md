# Claude declared-gateways refresh feasibility check

This disposable check prepares the Claude Code 2.1.185 execution contract. Its
current retained gate is Claude v5 and is deliberately split into two evidence
levels:

- the executable credential-free path verifies the pinned CLI, an empty private
  tmpfs credential store, absence of provider variables and host mounts, process
  quiescence, device-write lockdown, the shared atomic gateway state machine, and
  controlled-DNS lockdown;
- the acknowledged v5 command accepts only a pre-enrolled project Keychain
  `READY`, then observes real model and refresh routes, credential rotation,
  session continuity, independent clocks, terminal scanning, and cleanup. It has
  no login, browser, handoff, device-authorization, or implicit-enrollment
  capability.

Claude v4 and Codex v2 retained envelopes are historical only; the current
runtime lock accepts only Claude v5 and Codex v3. The pre-D51 Claude
`live_check.py` entrypoint is retired and returns a fixed refusal without
opening UI, Docker, OAuth, or a model. The separate project enrollment command
is the only path allowed to display provider OAuth UI.

The free path never runs `claude auth login`, `claude setup-token`, or `claude -p`.
It only runs `claude --version` and `claude auth status --json`; the latter's raw
output is parsed inside the disposable container and only fixed booleans cross
the Docker seam.  No host directory is mounted and the Docker client uses an
empty temporary `HOME` and `DOCKER_CONFIG`.

The credential tmpfs is root-owned. A fixed observer program creates one private
Claude directory for uid `10001` and a separate root-only evidence directory in
that same disposable tmpfs. The free probe proves the Agent process has empty
inheritable, permitted, effective, and ambient capability sets. Fixed observer
commands can later validate, capture, force-expire, compare, and scan the Claude
credential without returning token bytes to the host. Captured credential copies
remain inside the tmpfs and disappear with the container.

D61 narrows only the READY-source materialization subprocess: its ordinary
`CLAUDE_CONFIG_DIR` is `/home/agent/.claude`, while
`CLAUDE_SECURESTORAGE_CONFIG_DIR` remains `/credential-store/.claude`. A
credential-free, `--network none`, synthetic-token check proves failed login
sidecars stay in the ordinary config root and the secure root remains empty.
Official enrollment and the Agent runtime environment are unchanged; Codex's
environment and independent `.codex` store are unchanged.

The current retained live envelope is
`agent-memory-lab.claude-oauth-refresh-live/v5`; the corresponding current
Codex envelope is
`agent-memory-lab.codex-declared-gateways-refresh-live/v3`. Historical Claude
v4 and Codex v2 envelopes remain separately decodable for provenance but are
ineligible for the current runtime lock. Claude v5 retains the corrected
confinement semantics introduced in historical v4: it does not require
`/home/agent`, `/workspace`, and `/tmp` to remain unchanged across whole Agent
Attempts, because normal provider session, cache, and workspace activity writes
there. It separates credential-confinement evidence into:

- exact snapshots of those three noncredential roots immediately before and
  after only the forced-expiry mutation, performed by one agent-uid action after
  Attempt 1 is `REVOKED` and before Attempt 2 becomes `ACTIVE`;
- runtime Docker inspection proving the Agent rootfs is read-only, the declared
  writable tmpfs topology is exact, and host mounts are absent; and
- a bounded scan of the noncredential writable roots for the bootstrap values
  and current/captured access and refresh token encodings known at scan time.

The final scan must complete and report no known-secret exposure, but it is not
an exhaustive noninterference proof: it does not cover transient, deleted, or
derived encodings.

The following login implementation is retained only to validate historical v4
evidence; it is not reachable from the current v5 gate.
`bootstrap_relay.py` was the only historical contract allowed to see the bounded
login prompt and one-time browser handoff. It accepts exactly the pinned subscription authorize
origin/path, client, callback, mandatory `code=true` response mode, PKCE method,
and exact pinned scope set (`org:create_api_key` plus the five `user:*`
subscription scopes). It rejects
duplicate or unknown query fields, registers state, PKCE-like values, and the
returned authorization code in the root-only scanner before each raw relay, and
destroys the consumed buffers. This exact set is the pinned `--claudeai` builder
output; it is neither an inference-only nor a Console route. The full URL can go
only to the official-browser relay; the handoff can go only back to the login
process. After credential materialization, the container-local scanner checks
every retained surface and the fixed-schema evidence against both bootstrap
values and the current/captured access and refresh tokens. Any shape it cannot
parse fails closed.
`live_raw_io.py` is the fixed RawIO implementation for that historical run. It starts
only `docker exec --interactive ... claude auth login --claudeai` in the isolated
Docker client environment, bounds both output phases, sends the allowlisted URL
only to the official-browser callback, sends the hidden handoff only to the CLI's
stdin, kills and reaps the process group on failure, and scans retained output.
Its mutable owned buffers are overwritten and released. This is not a claim of
cryptographic erasure for immutable `bytes`/`str` values temporarily required by
the Python protocol.

`live_gateway.py` and `live_environment.py` implement one owned gateway deployment
with two distinct logical aliases/ports and one atomic AttemptGrant state. The
model reverse proxy accepts only `POST /v1/messages` or
`POST /v1/messages?beta=true` and routes only to `api.anthropic.com`. The OAuth
surface accepts only CONNECT authority `platform.claude.com:443`. The agent stays
on the internal network; only the gateway deployment has egress, and controlled
DNS is locked down after bootstrap topology proof. Because CONNECT cannot reveal
the encrypted request path, refresh route evidence is deliberately a correlation:
forced expiry, Attempt-2 OAuth CONNECT, access/expiry rotation, a successful
Attempt-2 model route, and continued direct-route denial must all agree. It does
not claim direct observation of TLS-internal `/v1/oauth/token`.

The gateway deployment is a single cleanup resource even though evidence names
the model and OAuth logical surfaces separately. Therefore both removal booleans,
and the in-memory usage-source removal boolean, derive from the same
identity-verified gateway deletion. `cleanup_driver.py` receives only a bounded,
secret-free ownership manifest, scans it while the credential-owning agent still
exists, then attempts every container/network removal. Docker cleanup output is
not persisted or emitted; the subprocess emits only the fixed boolean envelope.
Physical resource removal plus environment-close proof and cleanup-control-output
inspection are classified independently. A missing observer cannot relabel
successful physical removal as `cleanup_unproven`, but a passing gate still
requires both axes. Materialization failures expose exactly one fixed outer
classification: `gateway_open`, `initial_generation`, `gateway_close`, or
`gateway_abort`. Only `initial_generation` may attach the separately pinned
failure-only diagnostic after provider quiescence and a successful bootstrap
abort. That nested payload contains one closed internal phase, three bounded
request counts, and seven booleans; raw exceptions, credential/scope content,
and provider output never enter either diagnostic. The nested contract id is
`claude-ready-reuse-materialization-diagnostic-v1`, with SHA-256
`754dac296a5501d5b8e8e193b5d325f6bedcb2768b7b98ecb1c2abd72cecf5a9`.
Provider cleanup keeps its fixed one-second deadline. An exact Linux `State: Z`
record for uid 10001 is already non-executable and owns no drainable process
streams, so it is not a kill target while the disposable container's PID 1 has
not reaped it. Every other state remains a cleanup target; missing or malformed
status and any process that stays executable still fail closed.

`ready_reuse_execution.py` is the current v5 control path. It adapts the reviewed
execution substrate to an already acquired project OAuth lease and deliberately
does not expose the historical login capabilities. Behind its exact
acknowledgement, the resulting run must obtain the actual evidence below:

- pre-existing project Keychain `READY`, immediate `IN_USE` acquisition, exact
  initial and per-Attempt rotation writebacks, and destruction-proven `READY`
  release;
- two tool-free Attempts in one logical session, with a second-turn challenge
  whose marker is intentionally absent from the resume prompt;
- one 7200-second Agent clock per Attempt, an independent Attempt close clock,
  and a separately bounded environment-close clock;
- `ACTIVE -> REVOKING -> REVOKED`, with process stop, stream drain, zero active
  counts, and transcript/usage seals in that order;
- forced expiry plus provider refresh comparison inside the tmpfs, with exact
  noncredential-root equality limited to the same-action quiescent mutation
  window after Attempt 1 is `REVOKED` and before Attempt 2 is `ACTIVE`;
- runtime Docker storage-topology evidence and the bounded noncredential-root
  known-secret scan required by the v5 confinement envelope;
- secret inspection of both Attempt streams and terminal control output before
  cleanup on every credential-bearing failure path; any missing scan marks
  terminal evidence unproven; and
- independent cleanup verdicts for container, credential store, model gateway,
  OAuth gateway, usage source, DNS forwarder, networks, and captured output.
  A host-owned POSIX timer wraps Agent activation/start/poll, every close-barrier
  control operation, and environment-close start/poll/termination/drain. The
  environment controller also exposes an identity-based emergency stop path so
  a driver started before a blocked start call returned can still be killed,
  reaped, and drained. Running outside the host main thread or without that timer
  fails closed.

The control path is contract-tested with synthetic capabilities and connected to
one READY-only live entrypoint. The default `check` remains credential-free, and
the current entrypoint refuses before Docker or artifact creation unless its
exact acknowledgement and project-source path/hash/lock-root preimage are
present and the provider item is already `READY`.

Run it from the repository root:

```bash
.venv/bin/python -m \
  tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check
```

A successful free check reports
`status=credential_free_passed_oauth_open` and still lists every credential-bearing
gate under `open_gates`.  That status is not an OAuth feasibility pass and cannot
authorize a BenchmarkRun.

The concrete topology/cleanup contract can also be exercised against real Docker
without starting login or a model turn:

```bash
.venv/bin/python -m \
  tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_contract_check
```

Success reports `status=credential_free_passed_oauth_unstarted` together with
`oauth_started=false` and `model_started=false`. The real-Docker probe also proves
that both Attempt grants reject the model wrong-method/wrong-path requests and an
OAuth wrong-authority CONNECT without producing any provider request. After each
grant enters `REVOKING`, it also proves that a newly submitted otherwise-allowed
model request and OAuth CONNECT are immediately rejected, then proves agent
process quiescence before stream drain and seal.

The separately authorized live command is:

```bash
uv run python -m \
  tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_live_check \
  --acknowledge-real-claude-two-tool-free-model-turns-with-project-oauth-reuse \
  --project-oauth-helper-executable /absolute/path/to/agent-memory-lab-oauth-keychain \
  --project-oauth-helper-content-sha256 <lowercase-sha256> \
  --project-oauth-lock-root /absolute/path/to/project-oauth-locks
```

This command starts two tool-free model turns but never starts official login or
OAuth UI. It requires the one-time project enrollment to have completed first
and must not be confused with a formal `BenchmarkRun`. The historical
`live_check.py` command is retired and cannot satisfy this gate. Until the
READY-only command completes successfully, every credential-bearing gate in
`DISCOVERY.md` remains open.

Pinned inputs and provider-specific discovery are recorded in
[`DISCOVERY.md`](DISCOVERY.md).
