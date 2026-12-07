# Offline Pandas probe solver

The solver remains a derivative of the pinned clean probe agent image. A separate
build stage reads the already-local pinned Pandas evaluator image and exports only:

- Eight explicit third-party runtime dependencies and their metadata.
- 44 compiled Pandas extension modules from upstream revision
  `82fa27153e5b646ecdb78cfc6ecf3e1750443892`.
- Its generated `_version_meson.py` version metadata.

No installed Pandas Python implementation, tests, source checkout, wheelhouse,
reference patch, or evaluator image layer enters the solver. The fallback import
hook resolves native modules after candidate Python resolution; it cannot provide
the missing GroupBy Python methods. It does not modify the candidate tree.

Builds use `--network=none --pull=false`; both source images must already exist.
The dependency export and source image identities are recorded in the generated
solver lock and extraction manifest. Admission preserves the agent CLI/tool
versions. `verify.py` checks file hashes and source absence, imports the masked
public baseline, verifies three required methods remain absent, and runs six
existing visible tests with networking disabled. It never reads hidden assertions
or reference solutions.

Use `python -m pytest` (Python 3.11), not the historical SWE Python 3.9 interpreter.
Pandas reports the frozen development version `0+untagged.1.g82fa271`; this is
intentional. Work from the current repository root; the original upstream task's
`/testbed` wording does not override the harness workspace.

```sh
.venv/bin/python -m tools.memory_probe_pandas_solver_image.build \
  --output artifacts/memory-probe-pandas-v1/environment/build-001 \
  --parent-lock tools/memory_probe_solver_image/solver-image.lock.json \
  --parent-manifest artifacts/memory-probe-v2/environment/build-005/build-context/agent-image-admission.json

.venv/bin/python -m tools.memory_probe_pandas_solver_image.verify \
  --lock artifacts/memory-probe-pandas-v1/environment/build-001/solver-image.lock.json \
  --candidate artifacts/memory-probe-pandas-v1/environment/baseline-001/candidate \
  --output artifacts/memory-probe-pandas-v1/environment/verification-001
```

This validates offline task dependencies. Network isolation of actual agent
sessions, including the inference gateway's tool restrictions, is a separate
experiment preflight requirement.
