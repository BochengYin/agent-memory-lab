# Claude OAuth authority compatibility

This disposable check proves the credential-free transport path needed before
Claude enrollment:

`Agent container -> http://oauth:8082 -> CONNECT platform.claude.com:443
-> verified TLS -> POST /v1/oauth/token`.

It uses the exact current production image, production gateway sidecar, fixed
`oauth` network alias, and bootstrap policy/close evidence. The request body is
the fixed invalid value
`grant_type=agent_memory_lab_credential_free_probe`. It supplies no
authorization header, code, state, token, host credential, or model request.
The client observes only the HTTP status class and never reads or emits the
response body.

The command is inert without its explicit acknowledgement:

```bash
uv run python -m \
  tools.feasibility_checks.claude_oauth_authority_compatibility.check \
  --acknowledge-credential-free-claude-oauth-token-post
```

Success requires an HTTP `4xx`, exact OAuth gateway counts
received/provider/denied=`1/1/0`, zero model requests, no raw gateway
persistence, exact Agent isolation, and identity-verified removal of the Agent,
gateway, and both networks. Cleanup failure overrides every earlier diagnostic.
