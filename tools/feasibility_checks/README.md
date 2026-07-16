# Container execution feasibility checks

These checks are disposable experiments. Production modules must not import them.
Credential-free checks use only synthetic data and locally cached tools. A
credential-bearing check is listed separately, requires explicit authorization,
and must return only fixed-schema sanitized evidence.

## Runnable without credentials

| Check | Question answered |
| --- | --- |
| `container_execution_safety_skeleton` | Can a task container use tmpfs HOME, no recorder/credential mounts, no network, and leave no container behind? |
| `container_execution_agent_phase_lease` | Can every exit path use one close barrier, with a close clock independent from the Agent clock? |
| `container_execution_attempt_grant_stream` | Can REVOKING reject new requests, drain/cancel in-flight streams, and retain late usage on the old Attempt? |
| `container_execution_gateway_only_topology` | Can real internal networks enforce separately declared fake auth/model gateway routes while independent Attempt grants revoke and drain real streams? |
| `container_execution_hook_init_only` | Can pinned provider CLIs activate immutable local hook configuration without credentials or model turns, including timeout and failure dispatch? |
| `container_execution_readonly_finalization` | Can finalization keep candidate code read-only, memory state writable, networking denied, and model usage at zero? |
| `container_execution_provider_cli_preflight` | Does the pinned Linux image expose the expected Claude/Codex versions, Codex stable hooks, and Claude's credential-free init-only SessionStart seam? |
| `host_process_hard_deadline` | Can a separate OS-process supervisor kill and reap host adapter code that catches `BaseException` forever? |

Run all currently authorized checks from the repository root:

```bash
python3 tools/feasibility_checks/container_execution_safety_skeleton/check.py
python3 tools/feasibility_checks/container_execution_agent_phase_lease/check.py
python3 tools/feasibility_checks/container_execution_attempt_grant_stream/check.py
python3 tools/feasibility_checks/container_execution_gateway_only_topology/check.py
python3 tools/feasibility_checks/container_execution_hook_init_only/check.py
python3 tools/feasibility_checks/container_execution_readonly_finalization/check.py
python3 tools/feasibility_checks/container_execution_provider_cli_preflight/check.py
python3 tools/feasibility_checks/host_process_hard_deadline/check.py
```

Docker-backed checks require a running daemon and never pull an image. The
safety skeleton, gateway-only fake-upstream topology, and read-only
finalization checks use a locally cached `python:3.11-alpine` image. Both the
provider CLI preflight and the hook init-only check instead require the
separately built provider image documented in
`container_execution_provider_cli_image/README.md`; both use `--pull never`
and report the resolved Linux architecture and local content ID in their fixed
schemas. The safety skeleton and read-only finalization checks likewise resolve
their cached tag once, execute by immutable local content ID with `--pull never`,
and report that ID and platform. A local tag remains a feasibility input, not
the formal per-platform production image digest.

## Explicitly authorized credential-bearing check

| Check | Question answered |
| --- | --- |
| `container_execution_codex_oauth_headless` | Can one fresh, isolated Codex managed access token complete two tool-free turns while resuming one provider thread without staging the real refresh token? |

Run only after explicit credential and model-call authorization:

```bash
uv run python -m tools.feasibility_checks.container_execution_codex_oauth_headless.check \
  --credential-source ~/.codex/auth.json
```

The check pins the local Docker client and provider image content, streams
selected values into a tmpfs HOME, substitutes an unusable refresh placeholder,
never emits raw provider output, proves both isolated and host sources stayed
unchanged, and force-removes the finite-lifetime container by immutable ID. Its
direct provider egress is not evidence for refresh or the required declared-gateways
topology.

## Host-side deadline gate

Python-level signal interruption remains insufficient for an uncooperative
native extension or adapter code that catches `BaseException`. The
`host_process_hard_deadline` tracer now proves the reusable separate-process
boundary: deadline expiry kills the fresh process group, reaps the direct
worker, proves no group member remains executable, and fails closed with typed
evidence in less than the bounded override. Worker result IPC is size-bounded
and remains under the same absolute deadline.
Production OAuth adapters must execute their host-side control loop through this
boundary; the tracer alone does not claim that an adapter has been integrated.

## Remaining feasibility gates

- Claude host OAuth/headless smoke passes through the official CLI. Isolated Linux
  credential materialization and forced refresh through declared gateways remain open.
- Codex access-token continuation passes, but forced refresh is deliberately not
  exercised. The real host refresh token is never staged.
- Real provider OAuth refresh remains unimplemented for both providers. The
  credential-free fake-upstream topology now proves the separately declared network and grant
  lifecycle substrate, but cannot establish either provider CLI's OAuth route
  compatibility.
- Real hook cadence remains unresolved for both the long-lived-process and
  per-Attempt CLI-resume implementations. This includes Claude
  `SessionStart`/`SessionEnd`, per-turn `UserPromptSubmit`/`Stop`, and Codex's
  supported native events.
- Duplicate-event handler idempotency, real `Stop` exit-2 blocking, Claude
  `PostToolUse` payload/context injection, and the three pinned
  SelfImprovementLoop matcher/payload/context mappings remain unproven.
- Codex project trust and exact hook-hash trust remain separate gates. The
  credential-free init-only check proves Claude `SessionStart` dispatch,
  immutable config/handler, all three init-only exit statuses, and
  timeout/failure mechanics, but cannot substitute for authorized provider
  turns.
- `ToolBundle` currently records an `expected_surface_only` declaration and
  fails closed unless the composition root supplies exact image-provided
  executable/version/revision/hash evidence. Frozen v8.1 has no whole-shell
  command-policy seam, so exact subcommand enforcement and proof that an Agent
  cannot bypass the declared executable remain a formal-run feasibility gate.

Neither the synthetic preflight nor either host/direct-egress continuation result
is evidence that the combined provider OAuth declared-gateways topology works.
