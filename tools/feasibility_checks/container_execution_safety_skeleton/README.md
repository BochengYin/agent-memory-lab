# Container execution safety skeleton

Runs one disposable, credential-free container from an already cached image. It
verifies a read-only root filesystem, tmpfs task HOME, no bind mounts, no general
network, no RunRecorder or credential path, and deletion after the check.

```bash
python3 check.py
```
