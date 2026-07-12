# AttemptGrant and in-flight stream revocation

Uses a deterministic fake gateway. It verifies `ACTIVE -> REVOKING -> REVOKED`,
new-request rejection before cancellation/drain, active-count zero before usage
seal, and attribution of late usage to the old Attempt.

```bash
python3 check.py
```
