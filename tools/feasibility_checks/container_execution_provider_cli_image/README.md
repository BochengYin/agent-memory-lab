# Pinned provider CLI feasibility image

This disposable Linux image contains only the two CLI versions pinned for the
Step 6 contract checks:

- Claude Code `2.1.185`
- Codex CLI `0.144.1`

Its base is the digest-pinned Linux Node image
`node@sha256:33cf7f057918860b043c307751ef621d74ac96f875b79b6724dcebf2dfd0db6d`.
Do not infer an architecture from this README: the executable provider CLI
preflight records the resolved image platform (for example `linux/arm64` or
`linux/amd64`) and local content ID in each result. The build command below
creates a mutable local tag; the preflight does not turn that tag into a pinned
distribution artifact. A formal image manifest must still select and pin the
approved image digest for each supported platform before BenchmarkRuns.

No credential is copied into an image layer. Credential-bearing checks create a
fresh container with tmpfs `HOME`, stream one allowlisted file over stdin, and
remove the container in `finally`.

Build from the repository root:

```bash
docker build \
  --tag agent-memory-lab-provider-cli-feasibility:claude-2.1.185-codex-0.144.1 \
  tools/feasibility_checks/container_execution_provider_cli_image
```
