# Public dependencies for memory-probe-v2

This is a **new** solver image, independently admitted and pinned in
`solver-image.lock.json`. It does not change historical learning-v1 images or
evaluators. The parent agent CLI, tools, security policy and Python remain fixed.

The wheel sets contain public testing dependencies. SymPy and Sphinx themselves
are deliberately absent: imports must resolve to the active candidate repository.
No evaluator repository, hidden tests, gold patches or provider credentials enter
the build context. The harness retains Python 3.11.2. Historical tasks should use
the separately pinned **`python3.9 -m pytest`** (Python 3.9.23) because Sphinx 4.1's
base code imports an obsolete `types.Union` symbol on newer Python versions.
This does not claim complete dependency parity with every evaluator environment.

`requirements.in` records the initial top-level selection. For reproduction use
**requirements.lock** (Python 3.11) and **requirements-py39.lock** (Python 3.9),
which fix every transitive version and wheel SHA256:

```sh
# Use the pinned Python builder image to download Linux ARM64 CPython 3.11 wheels.
# Mount this directory read-only at /spec and a new wheel directory at /wheels.
python -m pip download --require-hashes --only-binary=:all: \
  --dest /wheels --requirement /spec/requirements.lock

.venv/bin/python -m tools.memory_probe_solver_image.build \
  --wheel-root PATH_TO_PY311_WHEELS --task-wheel-root PATH_TO_PY39_WHEELS \
  --output NEW_OUTPUT_DIRECTORY
```

The build uses no network and stages only the exact Dockerfile, wheels, locked
requirements, pytest wrapper and public image-admission manifest. Input hashes
and the resulting local image content ID are recorded. A unique temporary alias
lets BuildKit use the local parent image; its content ID is checked first and the
alias is removed afterward. A rebuild may receive a different image content ID
because Docker metadata is not normalized; always use the recorded content pin,
and freshly admit a rebuilt image instead of silently replacing this lock.

Obtain Python 3.9 wheels with the task interpreter image specified in the lock,
and `--requirement /spec/requirements-py39.lock`; do not resolve from the `.in`
file for replication. The official Python interpreter image is also digest
pinned. Its `/usr/local` directory is relocated to `/opt/probe-python39`, leaving
the harness Python paths and shebangs unchanged.

Runtime integration:

```python
from agent_memory_lab.experiment_orchestrator.memory_probe_environment import (
    admit_probe_solver_image,
)
image = admit_probe_solver_image(client_root)
# Bind this same exact admission in construction_spec.agent_images,
# agent_runtime.image, and create_learning(agent_image=...).
```

Artifacts and validation evidence are in `artifacts/memory-probe-v2/environment`.
The first direct read-only snapshot test revealed Sphinx copies read-only modes
into its temporary fixtures. The representative validation therefore copies the
unchanged public task-entry contents into a disposable writable `/workspace` and
runs as UID 10001, with networking disabled and the image root read-only.

The `synthetic-solver.lock.json` in that artifact directory is a historical
preflight pin that failed before provider execution because its only Docker tag
was moved. Do not use it. The builder now preserves a permanent tag for every
content ID. New campaigns should freeze the final `build-005/solver-image.lock.json`.
