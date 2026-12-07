# Independent Django slow-track solver

The separate image in `solver-image.lock.json` derives from the preserved
`782cacda...` memory-probe solver and adds only public `asgiref==3.8.1` and
`sqlparse==0.5.3`, to both Python environments. The versions match the existing
Django 4.0 evaluator's public dependency metadata. No Django project package,
evaluator workspace, hidden tests, gold patches or credentials enter this build.

The image is preserved under a permanent content tag. Existing solver images and
their locks remain unchanged. Use the existing `admit_probe_solver_image` with
this explicit lock path. The lock retains the root production-runtime pin and
adds the immediate solver-parent image ID and parent lock SHA256.

The public candidate is imported from the workspace:

```sh
PYTHONPATH=. python3.9 tests/runtests.py expressions --settings=test_sqlite --parallel=1
```

All conditions must receive the same environment guidance. At the unmodified
`exp-14017` base revision, the full **public expressions module** ran 156 tests
successfully, with 2 expected skips, inside Codex's `workspace-write` sandbox.
The image root was read-only, networking disabled, user 10001, and cleanup was
proven. This is a focused public test dependency set, not all optional Django
full-suite dependencies. The original formal evaluator remains a separate image.

The first validation omitted `PYTHONPATH=.` and failed to import the source
checkout. Both that failed preflight and corrected pass are retained in
`artifacts/memory-probe-v2/django-environment/validation-001` and `validation-002`.

Reproduction requires the exact public universal wheels in `requirements.lock`:

```sh
.venv/bin/python -m tools.memory_probe_django_solver_image.build \
  --wheel-root PATH_TO_WHEELS --output NEW_DIRECTORY \
  --parent-lock artifacts/memory-probe-v2/environment/build-005/solver-image.lock.json \
  --parent-manifest artifacts/memory-probe-v2/environment/build-005/build-context/agent-image-admission.json

.venv/bin/python -m tools.memory_probe_django_solver_image.validate \
  --workspace PUBLIC_UNMODIFIED_BASE_CHECKOUT \
  --lock NEW_DIRECTORY/solver-image.lock.json --output NEW_VALIDATION_DIRECTORY
```

Build installation is offline and hash checked. Rebuilt Docker metadata can
produce a new digest; re-admit and validate that digest. The proposed unchanged
formal evaluation, source-memory control and budgets are recorded in
`artifacts/memory-probe-v2/django-environment/slow-track-proposal.json`.
