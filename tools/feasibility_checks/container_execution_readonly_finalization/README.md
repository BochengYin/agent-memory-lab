# Read-only, network-free finalization

Runs one disposable container from a cached image with a synthetic candidate bind
mounted read-only and a synthetic memory-state bind mounted writable. It verifies
candidate mutation is denied, memory flush succeeds exactly once, network access is
denied, a harness-side synthetic gateway observes zero accepted model requests, and
the container is removed.

```bash
python3 check.py
```
