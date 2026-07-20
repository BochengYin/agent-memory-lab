# Production runtime image

This directory builds the Linux/arm64 Agent image used by the formal runtime. It is deliberately
separate from the OAuth feasibility tooling: neither the build nor the check reads host provider
state, forwards credentials, or makes a model call.

Immutable inputs:

- provider image:
  `agent-memory-lab-provider-cli-feasibility@sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc`
- Python builder:
  `python@sha256:20ec607c68642c64c73269ce245aa0f060913f4129d15d9687850aa158e6269c`
- AI Wiki source commit: `b6607b01140b095481a0aeaf733ae8553fea94e9`
- exact prefixed Git archive SHA-256:
  `727a8a7930b6d00b8c1a5c8a678eb5e2a00af2b93e8f3317735fefd3fd93aebd`
- deterministic AI Wiki zipapp SHA-256:
  `7478ed7e49a5699e49488c395c638938a3a52a2014e086f693060e2c41627b47`
- exact parent Agent image content ID:
  `sha256:962fd586896fcc75292619fa8df07e1bca3c25944547a3722103e99f5e23f9dd`
- exact parent provenance image content ID:
  `sha256:5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65`
- exact parent 24-file harness closure SHA-256:
  `f6e198e794e11a630105c27664932bb710561ac1af384e48ae302e04e5c4231c`
- exact current 24-file harness closure SHA-256:
  `ab3a09821b8357977a6595c6b9e8d6fe60d842cb85a1e4095beacbadfcb12b8e`
- common canonical path-set SHA-256:
  `7e41b612d5f1eed8a619f9fb453460f802ba2fa850c272094caaa0639ebf9ce4`
- sole overlay path:
  `agent_memory_lab/execution/host_deadline.py`
- sole derivative rootfs diff ID:
  `sha256:9df1383413eff4eeaaf6757e999d65881817c5d6802c22678c12c4d63ae53cb9`
- current reproducible Agent image content ID:
  `sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`
- evaluator base image:
  `swe-chain@sha256:b5bf087e258648eb81438dab7a8b8a841309202899e65ff6f4f3143ebde72d0f`
- final reproducible evaluator image content ID:
  `sha256:9ad3bb0e7fbb290c64f7a84a14f918f2155166200e4fb8941405ed34fdc08b10`

The default `build.py` path builds a one-file derivative of the exact parent; it does not read an
AI Wiki worktree. The historical full-image artifact resolver remains available only through the
explicit `--resolve-artifact-sha256 --ai-wiki-repository ...` mode. That resolver uses `git archive`
against the exact commit and never copies AI Wiki worktree files. Its pure-Python dependency wheels
are exact-version and hash pinned, and its zipapp builder fixes member order and ZIP metadata,
rejects links/non-regular files, and requires two byte-identical artifacts.

Before either derivative pass, the builder:

1. inspects the exact parent by content ID and verifies its platform, labels (including its exact
   provenance parent), and complete 23-layer rootfs closure;
2. exports that exact local image, safely extracts a bounded OCI layout, and verifies the selected
   manifest digest, every referenced blob, Docker legacy manifest mapping, config platform/labels,
   and uncompressed rootfs diff IDs;
3. probes the complete parent harness closure and compares it with the complete current closure,
   requiring the same 24 canonical paths and exactly the single replacement recorded by lock v2.

The verified parent is supplied to BuildKit as a digest-selected local
`oci-layout://...@sha256:962fd5...` named context. The derivative path never creates a mutable
parent tag and never asks a registry to resolve the parent. Each pass uses `--network=none`,
`--pull=false`, `--no-cache`, `SOURCE_DATE_EPOCH=0`, disabled provenance attestations, and
`rewrite-timestamp=true`. Only
`agent_memory_lab/execution/host_deadline.py` is copied over the parent closure.
Both independently exported Docker archives must load as exact
`sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`
with the locked labels and parent-plus-one rootfs closure before the production tag is promoted.

Temporary build-tag cleanup is identity-aware: a tag is deleted only while it still resolves to the
expected current image. Promotion failures with a possible daemon side effect are reconciled from
observed state: exact current is idempotent success, the verified previous identity or absence
preserves and re-raises the original failure, and an unknown identity is a concurrent conflict that
is neither overwritten nor deleted.

Build:

```sh
.venv/bin/python -m tools.production_runtime_image.build
```

The builder always performs two no-cache passes and requires the same locked Agent identity. It
also verifies the pre-existing evaluator exact content ID but does not rebuild or retag the
evaluator. The current image records both the exact parent content ID and current full harness
closure in its labels; the credential-free check requires the provider and full parent layer
sequences to be exact prefixes followed by the sole derivative layer.

Credential-free real-container evidence:

```sh
.venv/bin/python -m tools.production_runtime_image.check
.venv/bin/python -m tools.production_runtime_image.hook_check
.venv/bin/python -m tools.production_runtime_image.admission \
  --client-root /tmp/agent-memory-lab-production-image-admission
```

The check creates only disposable named volumes and no-network containers. The mediator sidecar
starts as root only long enough to create a root-owned socket and then drops permanently to UID/GID
10001. The Agent container is read-only, capability-free, and masks
`/opt/agent-memory-lab/raw-tools` with a root-owned mode `0700` empty tmpfs. Docker
does not preserve an explicit numeric mode of zero, so the runtime verifies the
actual mount owner/mode and Agent-user read denial instead of trusting create
argv alone. Its only Agent-visible AI Wiki executable is the mediator
client. The check executes both admitted commands and proves that `route`, `doctor`, shell
metacharacters, raw-path access, raw-path symlinks, artifact hash drift, and artifact symlinks fail
closed. The hook check separately proves the root-private handler/ledger boundary, sanitized
append-only dispatch export, transport-retry deduplication, and no-network sidecar cleanup. The
admission command resolves both exact image content IDs and proves that the evaluator image has no
Node runtime. Cleanup is part of every passing evidence result.

The image alone does not enforce the mask: production orchestration must launch the Agent and
mediator with the same mount/UID boundary exercised by `check.py`. The implemented formal and H2
runtime compositions therefore re-inspect and validate that exact image, mount, UID, tool, hook,
network, and provider-specific seccomp boundary for every admitted execution.
