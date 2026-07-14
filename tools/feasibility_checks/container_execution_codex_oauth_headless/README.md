# Codex OAuth/headless continuation

This disposable check rebuilds a minimal managed-ChatGPT auth file inside a fresh
Linux container. It streams only `access_token`, `id_token`, `account_id`, and
`last_refresh` JSON values from the authorized host source; it deliberately omits
the real `refresh_token`. Pinned Codex requires that field to exist, so the check
sets it to the fixed unusable value `agent-memory-lab-refresh-disabled`. Before
staging the real values, a local isolated probe returns only a
boolean proving that the access token remains valid beyond the whole check
window. The check never places the credential in argv, environment, an image
layer, or a bind mount. It rejects bounded provider output containing selected
credential values or the scanner's known reversible encodings. The check verifies
the exact local image
content ID, Linux platform, and non-root image user before running by content ID.
The container uses tmpfs HOME/CODEX_HOME, `--rm`, and a finite watchdog, and is
force-removed by immutable container ID in `finally`.

This is intentionally a machine-local feasibility check. Its Docker client path,
size, and SHA-256 are pinned to the reviewed local installation; a Docker Desktop
update fails closed until those values are reviewed and updated.

The check performs two tiny turns through the production `CodexCodingAgent` and
requires the second turn to resume the provider thread created by the first.
Shell, unified-exec, and JavaScript execution features are disabled, and any tool
item at any observed lifecycle stage fails the check. It also proves both the
isolated auth file and host credential source stayed byte-for-byte unchanged and
reports only fixed-schema sanitized evidence.

The scanner is a fail-closed check for explicitly enumerated values and encodings,
not a general DLP system. Python may create immutable intermediate objects, so
best-effort wiping of mutable buffers is not a strong process-memory zeroization
guarantee.

Run only with explicit credential/model authorization:

```bash
uv run python -m tools.feasibility_checks.container_execution_codex_oauth_headless.check \
  --credential-source ~/.codex/auth.json
```

This check intentionally uses direct provider egress. It does **not** prove OAuth
refresh or the required gateway-only topology. Because the real refresh token is
excluded, its placeholder cannot refresh, and no forced refresh is requested,
`refresh_gate` remains `not_exercised_no_forced_refresh` even when both turns
pass.
