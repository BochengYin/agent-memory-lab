"""Candidate-only container transport for the existing public checker and handoff."""

from dataclasses import dataclass
from hashlib import sha256
import json

from .mechanism_handoff_bindings_v1 import HandoffBindings, HandoffTempSession
from .mechanism_protocol_bindings import _bound
from .mechanism_pytest_temp_bindings_v2 import _write_receipt
from .validation_docker_runtime_v1 import (
    SCHEMA,
    DockerPayload,
    PublicDockerRuntime,
    public_payload,
    run_registered_docker_check,
)
from .validation_evidence_v2 import snapshot_workspace


@dataclass
class _ActiveCheck:
    start_snapshot: str | None = None
    result: dict | None = None


class DockerHandoffTempSession(HandoffTempSession):
    """Keep the trusted V2 journal and route only its check subprocess."""

    def __init__(self, *args, public_runtime, **kwargs):
        if type(public_runtime) is not PublicDockerRuntime or kwargs.get("snapshot_fn") not in (None, snapshot_workspace):
            raise ValueError("public Docker checks need the qualified runtime and original snapshot")
        self.public_runtime = public_runtime
        self._docker_check = None
        self._docker_cleanup_unproven = False
        super().__init__(*args, **kwargs)

    def start(self):
        self.public_runtime.verify_local_client()
        super().start()
        try:
            runtime = self.public_runtime.commitment()
            _write_receipt(self.evidence_root / "docker-runtime-session.json", {
                "schema": SCHEMA, "session_id": self.session_id, "role": self.role,
                "workspace_lifetime_id": self.handoff.workspace_lifetime_id, "runtime": runtime,
                "runtime_commitment_sha256": sha256(json.dumps(runtime, sort_keys=True).encode()).hexdigest(),
            })
        except BaseException:
            self.finalize()
            self.cleanup_workspace()
            raise
        return self

    def _execute(self, check):
        if self._docker_check is not None or self._docker_cleanup_unproven:
            raise RuntimeError("the registered Docker execution is still owned")
        self._docker_check = _ActiveCheck()
        try:
            return super()._execute(check)
        finally:
            self._docker_check = None

    def _snapshot(self):
        digest = super()._snapshot()
        active = self._docker_check
        if active is None:
            return digest
        if active.start_snapshot is None:
            active.start_snapshot = digest
        elif active.result is not None:
            # The inherited _execute reads this same result immediately after
            # taking the endpoint snapshot and before assigning completeness.
            active.result["docker_runtime"]["source_snapshot_live_end"] = digest
            if digest != active.start_snapshot:
                active.result["stop_reason"] = active.result["stop_reason"] or "docker_live_source_changed"
        return digest

    def _payload(self, check, ordinal):
        return public_payload(check, ordinal)

    def _spawn(self, payload):
        active = self._docker_check
        if active is None or active.start_snapshot is None or type(payload) is not DockerPayload:
            raise RuntimeError("Docker payload lacks the registered start snapshot")
        result = run_registered_docker_check(self, self.public_runtime, payload, active.start_snapshot)
        active.result = result
        if result["docker_runtime"]["owned_cleanup_confirmed"] is not True:
            self._docker_cleanup_unproven = True
            self._issues.append("docker_owned_cleanup_unproven")
            self._stop.set()
        return result

    def cleanup_workspace(self):
        if self._docker_cleanup_unproven:
            raise RuntimeError("owned Docker cleanup requires independent resolution")
        return super().cleanup_workspace()


class DockerHandoffBindings(HandoffBindings):
    """Inject the qualified host-owned runtime only for an E8 candidate arm."""

    def __init__(self, *args, public_runtime, **kwargs):
        if type(public_runtime) is not PublicDockerRuntime:
            raise ValueError("one explicit qualified public Docker runtime is required")
        self.public_runtime = public_runtime
        super().__init__(*args, **kwargs)

    def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
        def session_constructor(*args, **kwargs):
            return DockerHandoffTempSession(*args, public_runtime=self.public_runtime, **kwargs)

        run = _bound(HandoffBindings.run_role, HandoffTempSession=session_constructor)
        return run(self, provider, workspace, public_task_text, role, memory_text, seconds)
