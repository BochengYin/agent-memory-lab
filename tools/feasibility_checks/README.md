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
| `container_execution_readonly_finalization` | Can finalization keep candidate code read-only, memory state writable, networking denied, and model usage at zero? |
| `container_execution_provider_cli_preflight` | Does the pinned Linux image expose the expected Claude/Codex versions, Codex stable hooks, and Claude's credential-free init-only SessionStart seam? |

Run all currently authorized checks from the repository root:

```bash
python3 tools/feasibility_checks/container_execution_safety_skeleton/check.py
python3 tools/feasibility_checks/container_execution_agent_phase_lease/check.py
python3 tools/feasibility_checks/container_execution_attempt_grant_stream/check.py
python3 tools/feasibility_checks/container_execution_readonly_finalization/check.py
python3 tools/feasibility_checks/container_execution_provider_cli_preflight/check.py
```

The Docker checks require a running daemon and a locally cached
`python:3.11-alpine` image. They never pull an image.
The provider CLI preflight instead requires the separately built pinned image
documented in `container_execution_provider_cli_image/README.md`; it also uses
`--pull never` and reports the resolved Linux architecture and local content ID
in its fixed schema.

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
direct provider egress is not evidence for refresh or the required gateway-only
topology.

## Known host-side deadline gate

The current Agent-phase watchdog and main-thread signal interrupt prove bounded
shutdown for Python-level adapter code and for all work delegated through the
process transport. Python cannot guarantee hard interruption of an
uncooperative native extension, or of adapter code that deliberately catches
`BaseException` and never returns. Production provider adapters therefore must
either run their host-side control loop behind a separately supervised process
boundary, or provide equivalent executable evidence that they perform no such
unbounded host-thread work. This gate must pass before a production OAuth adapter
is admitted; the credential-free diagnostic harness does not claim that proof.

## Remaining feasibility gates

- Claude OAuth/headless continuation and refresh are blocked because this host
  currently has no authenticated Claude credential source.
- Codex access-token continuation passes, but forced refresh is deliberately not
  exercised. The real host refresh token is never staged.
- Gateway-only OAuth refresh remains unimplemented for both providers.
- Real turn hook cadence, Codex project trust, and exact hook-hash trust remain
  separate checks; credential-free `--init-only` proves only Claude SessionStart.

Neither the synthetic preflight nor the direct-egress Codex continuation result
is evidence that the combined provider OAuth/gateway topology works.
