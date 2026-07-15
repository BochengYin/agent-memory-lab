# Host process hard deadline

This credential-free check proves that a host-side Python control loop cannot
defeat its Agent-phase deadline by catching `BaseException`. The control loop
runs in a fresh OS process group; the parent supervisor requests `SIGKILL`,
reaps the direct worker, proves no process-group member remains executable, and
returns only typed, fixed-schema evidence. A transient orphan zombie is treated
as quiescent, not as a runnable process.

It uses no provider CLI, model, network, or credential source.

Run from the repository root:

```bash
python3 tools/feasibility_checks/host_process_hard_deadline/check.py
```
