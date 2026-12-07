"""Expose a bounded observation for existing candidate handoff list items."""

import json
import re

from .mechanism_docker_handoff_bindings_v2 import (
    DockerHandoffBindings,
    DockerHandoffTempSession,
)
from .mechanism_handoff_bindings_v1 import HandoffBindings
from .mechanism_protocol_bindings import _bound
from .validation_evidence_v2 import SCHEMA, _read_regular, _sha
from .validation_handoff_v1 import HandoffCoordinator, HandoffValidationSession


ENDPOINT_FIELD = "registered_endpoint_state"
UNKNOWN = "unknown"
ENDPOINT_STATES = frozenset((
    "entry_nonzero_to_final_zero", "entry_zero_to_final_zero", "other_complete_pair", UNKNOWN,
))
_DEFINITION_FIELDS = ("script_sha256", "expected_sha256", "mode", "source_path")
_RUN_FIELDS = _DEFINITION_FIELDS[:-1]
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MANIFEST_LIMIT = 32 * 1024 * 1024


def _ordinal(value):
    return type(value) is int and value > 0


def _rows(manifest, name, check_id):
    rows = manifest.get(name)
    if type(rows) is not list or any(type(row) is not dict for row in rows):
        return []
    return [row for row in rows if row.get("check_id") == check_id]


def _same_observation(run, check, snapshot):
    return (run.get("complete") is True and run.get("source_unchanged") is True
            and run.get("source_start_sha256") == run.get("source_end_sha256") == snapshot
            and all(run.get(field) == check[field] for field in _RUN_FIELDS)
            and run.get("registration_sequence") == check["registration_sequence"]
            and all(_ordinal(run.get(field)) for field in ("run", "start_sequence", "end_sequence"))
            and check["registration_sequence"] < run["start_sequence"] < run["end_sequence"]
            and type(run.get("exit_code")) is int)


def _require_proven_pair_identity(manifest, check, pair):
    if pair.get("status") != "proven":
        return
    before, after = pair.get("before_run"), pair.get("after_run")
    if not _ordinal(before) or not _ordinal(after) or before >= after:
        raise ValueError("endpoint proven pair has invalid run pointers")
    runs = manifest.get("runs")
    if type(runs) is not list or any(type(run) is not dict for run in runs):
        raise ValueError("endpoint proven pair has no authenticated run roster")
    registration = check.get("registration_sequence")
    for pointer in (before, after):
        matching = [run for run in runs if run.get("run") == pointer]
        if len(matching) != 1 or not _ordinal(matching[0].get("run")):
            raise ValueError("endpoint proven pair does not name one original run")
        run = matching[0]
        if (run.get("check_id") != check["check_id"] or not _ordinal(registration)
                or not _ordinal(run.get("registration_sequence")) or run["registration_sequence"] != registration
                or any(run.get(field) != check[field] for field in _RUN_FIELDS)):
            raise ValueError("endpoint proven pair run differs from its offered registration")


def registered_endpoint_state(manifest, check_id, descriptor):
    """Project a public definition from an already authenticated implementation manifest."""
    if (manifest.get("schema") != SCHEMA or manifest.get("scope") != "registered_validation_only"
            or manifest.get("role") != "implementation" or manifest.get("complete") is not True):
        return UNKNOWN
    entry, final = manifest.get("role_entry_snapshot"), manifest.get("role_final_snapshot")
    if not all(type(snapshot) is str and _DIGEST.fullmatch(snapshot) for snapshot in (entry, final)):
        return UNKNOWN
    checks = _rows(manifest, "checks", check_id)
    pairs = _rows(manifest, "pairs", check_id)
    if len(checks) != 1 or len(pairs) != 1:
        return UNKNOWN
    check, pair = checks[0], pairs[0]
    if (not all(field in descriptor and check.get(field) == descriptor[field] for field in _DEFINITION_FIELDS)
            or check.get("registration_snapshot") != entry or not _ordinal(check.get("registration_sequence"))
            or pair.get("status") != "proven" or pair.get("source_changed") is not (entry != final)):
        return UNKNOWN
    before_id, after_id = pair.get("before_run"), pair.get("after_run")
    if not _ordinal(before_id) or not _ordinal(after_id) or before_id >= after_id:
        return UNKNOWN
    runs = _rows(manifest, "runs", check_id)
    if not runs or runs[0].get("run") != before_id:
        return UNKNOWN
    before = runs[0]
    after_rows = [run for run in runs if _ordinal(run.get("run")) and run["run"] == after_id]
    if (sum(run.get("run") == before_id for run in runs) != 1 or len(after_rows) != 1
            or before.get("role_entry_match") is not True or not _same_observation(before, check, entry)):
        return UNKNOWN
    after = after_rows[0]
    if not _same_observation(after, check, final) or before["end_sequence"] >= after["start_sequence"]:
        return UNKNOWN
    final_zero = after["exit_code"] == 0
    if any(_same_observation(run, check, final) and before["end_sequence"] < run["start_sequence"]
           and (run["exit_code"] == 0) != final_zero for run in runs):
        return UNKNOWN
    if not final_zero:
        return "other_complete_pair"
    return "entry_zero_to_final_zero" if before["exit_code"] == 0 else "entry_nonzero_to_final_zero"


class EndpointHandoffCoordinator(HandoffCoordinator):
    """Freeze the endpoint views at implementation close for this lifetime only."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._endpoint_states = {}

    def _capture(self, session):
        super()._capture(session)
        if not self._offers:
            return
        try:
            path = session.evidence_root / "manifest.json"
            receipt = session._final_result
            if receipt["manifest_path"] != str(path):
                raise ValueError("endpoint manifest path differs from the recorded finalization")
            raw = _read_regular(path, _MANIFEST_LIMIT)
            if _sha(raw) != receipt["manifest_sha256"]:
                raise ValueError("endpoint manifest differs from the recorded finalization")
            manifest = json.loads(raw)
            if (type(manifest) is not dict or manifest.get("schema") != SCHEMA
                    or manifest.get("scope") != "registered_validation_only"
                    or manifest.get("session_id") != self._sessions["implementation"]
                    or manifest.get("role") != "implementation"
                    or manifest.get("complete") is not True or manifest.get("status") != "complete"):
                raise ValueError("endpoint manifest belongs to a different role or finalization")
            states = {}
            for handle, (check_id, definition) in self._offers.items():
                descriptor = definition.descriptor()
                checks = _rows(manifest, "checks", check_id)
                pairs = _rows(manifest, "pairs", check_id)
                if (len(checks) != 1 or len(pairs) != 1
                        or any(checks[0].get(field) != descriptor[field] for field in _DEFINITION_FIELDS)):
                    raise ValueError("endpoint roster differs from the offered definition")
                _require_proven_pair_identity(manifest, checks[0], pairs[0])
                states[handle] = registered_endpoint_state(manifest, check_id, descriptor)
            self._endpoint_states = states
        except BaseException:
            self.close()
            raise

    def close(self):
        self._endpoint_states.clear()
        super().close()


class _EndpointList:
    def __init__(self, *args, handoff, **kwargs):
        if not isinstance(handoff, EndpointHandoffCoordinator):
            raise ValueError("the endpoint view needs its own scoped handoff coordinator")
        super().__init__(*args, handoff=handoff, **kwargs)

    def _handoff_action(self, operation, request):
        content = super()._handoff_action(operation, request)
        if operation == "handoff-list":
            # The base response and its list event reference these same offer dicts.
            # The original writer records the digest after this projection.
            states = self.handoff._endpoint_states
            if any(states.get(offer["handle"]) not in ENDPOINT_STATES for offer in content["offers"]):
                self._issues.append("handoff_endpoint_projection_integrity_failure")
                raise ValueError("endpoint projection is absent for an eligible offer")
            for offer in content["offers"]:
                offer[ENDPOINT_FIELD] = states[offer["handle"]]
        return content


class EndpointHandoffValidationSession(_EndpointList, HandoffValidationSession):
    """Original host recorder equipment with the endpoint view for qualification."""


class DockerEndpointHandoffTempSession(_EndpointList, DockerHandoffTempSession):
    """Original candidate Docker recorder equipment with the endpoint view."""


class DockerEndpointHandoffBindings(DockerHandoffBindings):
    """Opt in at the candidate-only dispatcher without rewriting the renderer."""

    def _coordinator_for(self, workspace, role):
        original = _bound(HandoffBindings._coordinator_for, HandoffCoordinator=EndpointHandoffCoordinator)
        return original(self, workspace, role)

    def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
        def session_constructor(*args, **kwargs):
            return DockerEndpointHandoffTempSession(*args, public_runtime=self.public_runtime, **kwargs)

        original = _bound(HandoffBindings.run_role, HandoffTempSession=session_constructor)
        return original(self, provider, workspace, public_task_text, role, memory_text, seconds)
