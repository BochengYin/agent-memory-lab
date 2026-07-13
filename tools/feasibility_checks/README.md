# Container execution feasibility checks

These checks are disposable experiments. Production modules must not import them.
They use only synthetic data and locally cached tools; none reads host credentials,
copies OAuth files, calls a model, or changes provider authentication state.

## Runnable without credentials

| Check | Question answered |
| --- | --- |
| `container_execution_safety_skeleton` | Can a task container use tmpfs HOME, no recorder/credential mounts, no network, and leave no container behind? |
| `container_execution_agent_phase_lease` | Can every exit path use one close barrier, with a close clock independent from the Agent clock? |
| `container_execution_attempt_grant_stream` | Can REVOKING reject new requests, drain/cancel in-flight streams, and retain late usage on the old Attempt? |
| `container_execution_readonly_finalization` | Can finalization keep candidate code read-only, memory state writable, networking denied, and model usage at zero? |

Run all currently authorized checks from the repository root:

```bash
python3 tools/feasibility_checks/container_execution_safety_skeleton/check.py
python3 tools/feasibility_checks/container_execution_agent_phase_lease/check.py
python3 tools/feasibility_checks/container_execution_attempt_grant_stream/check.py
python3 tools/feasibility_checks/container_execution_readonly_finalization/check.py
```

The Docker checks require a running daemon and a locally cached
`python:3.11-alpine` image. They never pull an image.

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

## Authorization gates

The following design checks remain intentionally unimplemented and unrun until the
user gives new, explicit authorization to handle isolated credential material:

- Claude OAuth/headless session continuation and refresh.
- Codex OAuth/headless thread continuation and `auth.json` refresh.
- Gateway-only OAuth refresh for either provider.
- Real provider hook cadence, project trust, and hook-hash trust checks when they
  would read or modify provider configuration.

A synthetic check passing is not evidence that any provider OAuth topology works.
