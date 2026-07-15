# Gateway-only topology and AttemptGrant revocation

This credential-free, disposable check creates two Docker internal networks: an
Agent/Gateway network and a separate Gateway/Upstream network. A local fake OAuth
and model upstream is reachable only by the gateway. The long-lived Agent
container keeps one synthetic CodingTask identity across two Attempts while the
gateway activates a fresh grant for each Attempt.

The check uses real TCP streams and proves that:

- the Agent cannot resolve or connect to the fake upstream, cannot route to its
  upstream-network IP, and cannot reach a general-Internet probe address;
- fake OAuth refresh and model traffic reach the upstream only from the
  gateway's upstream-network address;
- `REVOKING` rejects a new request before cancelling the in-flight downstream
  stream, drains the upstream stream, attributes its late usage to Attempt 1,
  seals at active-count zero, and only then enters `REVOKED`;
- Attempt 2 keeps the CodingTask identity, uses a distinct grant, refreshes
  again through the gateway, and receives an independent usage ledger entry;
- no provider credential environment variable is forwarded, and all containers
  and networks are removed.

It requires a running Docker daemon and an already cached
`python:3.11-alpine` image. It uses `--pull never`, immutable image content ID,
read-only roots, tmpfs, no host mounts, dropped capabilities, bounded resources,
and fixed-schema output. Every Docker CLI subprocess receives fresh, empty,
temporary `HOME` and `DOCKER_CONFIG` directories; host Docker contexts, auth
configuration, TLS certificate paths, and credential helpers are neither read
nor forwarded. It never reads credentials, calls a provider, or uses external
network access.

```bash
python3 tools/feasibility_checks/container_execution_gateway_only_topology/check.py
```
