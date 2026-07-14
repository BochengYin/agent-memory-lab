# Result: Codex OAuth/headless continuation

Date: 2026-07-14 (AEST)

Pinned CLI: Codex `0.144.1`

Status: passed for direct-egress access-token continuation

The executable check completed two tiny subscription-backed turns in one
disposable Linux CodingTask environment. The second invocation used `exec resume`
for the provider thread observed during the first invocation. Only selected
managed-auth values were streamed into tmpfs; the real refresh token was replaced
with a fixed unusable placeholder. The exact image content, platform, non-root
user, and host Docker client digest were verified before staging credentials.
Shell and JavaScript execution features were disabled, no tool lifecycle event
was observed, and no check container remained afterward.

Sanitized evidence:

```json
{
  "access_token_fresh_for_check": true,
  "attempts_completed": 2,
  "check": "container_execution_codex_oauth_headless",
  "cli_version": "0.144.1",
  "container_removed": true,
  "credential_profile": "managed_auth_with_disabled_refresh_placeholder",
  "disabled_refresh_placeholder_installed": true,
  "docker_client_sha256": "d47cb47a20588824b34d3cbce275a12d2095e9ce5cce14cb467899d7c788b0a1",
  "forced_refresh_requested": false,
  "host_credential_unchanged": true,
  "image_content_id": "sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc",
  "image_platform": "linux/arm64",
  "image_user": "10001:10001",
  "isolated_auth_changed_during_attempts": false,
  "isolated_auth_private_regular_file": true,
  "isolated_auth_unchanged_after_attempts": true,
  "isolated_auth_unchanged_after_status": true,
  "isolated_refresh_field_present": true,
  "logical_session_stable": true,
  "provider_thread_resumed": true,
  "refresh_gate": "not_exercised_no_forced_refresh",
  "refresh_observation": "not_exercised",
  "refresh_token_staged": false,
  "secret_exposure_detected": false,
  "sensitive_tools_disabled": true,
  "status": "passed",
  "tool_actions_observed": 0
}
```

The `secret_exposure_detected` field covers the selected credential values and
the scanner's enumerated reversible encodings within bounded captured output; it
is not a claim of general DLP or strong process-memory zeroization.

This result does not pass the combined F0 gate. It does not demonstrate forced
OAuth refresh, gateway-only auth/model routes, general-Internet denial during a
model turn, in-flight stream revoke/drain through a real provider gateway, or
Codex exact hook-hash/project-trust activation.
