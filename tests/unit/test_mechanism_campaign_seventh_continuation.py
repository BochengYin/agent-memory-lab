"""Public document and file fixtures for the tool-epoch admission boundaries."""

from contextlib import contextmanager
import copy
import hashlib
import json

import pytest

from tools.personal_memory import mechanism_campaign_seventh_continuation as epoch


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _source_documents():
    # Synthetic source pins exercise document compatibility without claiming a run.
    qualified_sources = {
        str(path): _sha(str(path).encode()) for path in epoch.QUALIFICATION_SOURCE_PATHS
    }
    qualified = {
        "schema": "personal-memory/qualified-public-handoff-checker-root-readback/v1",
        "status": "VERIFIED_PROVIDER_FREE_QUALIFIED_CHECKER_HANDOFF",
        "issuer": "/root",
        "source_before": dict(qualified_sources),
        "source_after": dict(qualified_sources),
        "actual_os_wait_exit": 0,
        "observed_role_runs": {"implementation": 1, "review": 2},
        "all_registered_manifests_complete": True,
        "base_environment_verified": True,
        "exact_owned_absence_closed": True,
        "owned_temporary_root_absent": True,
        "native_submission_proven": False,
        "model_delivery_proven": False,
        "semantic_use_proven": False,
        "formal_T_R_computed": False,
    }
    paid = {
        **{str(path): qualified_sources[str(path)] for path in epoch.TOOL_PATHS},
        "tools/personal_memory/mechanism_campaign_seventh_continuation.py": "c" * 64,
        "tools/personal_memory/mechanism_campaign_seventh_continuation_reporting.py": "d" * 64,
    }
    freeze = {"paid_sources": paid, "qualification_sources": dict(qualified["source_before"])}
    review = {
        "schema": "personal-memory/tool-epoch-source-review-coverage/v1",
        "status": "INDEPENDENTLY_REVIEWED_RUNTIME_SOURCE_GRAPH",
        "issuer": "/root", "reviewed_runtime_source_sha256": dict(paid),
        "independent_review_refs": [{
            "path": "artifacts/public-fixture-peer-review.json", "sha256": "e" * 64,
        }],
    }
    return freeze, qualified, review


def test_qualification_and_review_cover_different_exercised_source_scopes():
    freeze, qualified, review = _source_documents()
    assert "tools/personal_memory/mechanism_campaign_seventh_continuation.py" not in qualified["source_before"]
    epoch.verify_epoch_source_evidence(freeze, qualified, review)


def test_self_consistent_qualification_of_other_code_cannot_admit_current_runtime():
    freeze, qualified, review = _source_documents()
    wrong = copy.deepcopy(qualified)
    name = "tools/personal_memory/mechanism_handoff_bindings_v1.py"
    wrong["source_before"][name] = wrong["source_after"][name] = "f" * 64
    with pytest.raises(ValueError):
        epoch.verify_epoch_source_evidence(freeze, wrong, review)


def test_qualification_cannot_change_source_between_its_before_and_after_records():
    freeze, qualified, review = _source_documents()
    qualified["source_after"]["tests/unit/test_mechanism_handoff_bindings_v1.py"] = "f" * 64
    with pytest.raises(ValueError):
        epoch.verify_epoch_source_evidence(freeze, qualified, review)


def test_review_of_another_reporter_cannot_cover_current_runtime():
    freeze, qualified, review = _source_documents()
    review["reviewed_runtime_source_sha256"][
        "tools/personal_memory/mechanism_campaign_seventh_continuation_reporting.py"] = "f" * 64
    with pytest.raises(ValueError):
        epoch.verify_epoch_source_evidence(freeze, qualified, review)


def test_review_must_cover_runtime_only_files_without_claiming_they_were_executed():
    freeze, qualified, review = _source_documents()
    del review["reviewed_runtime_source_sha256"][
        "tools/personal_memory/mechanism_campaign_seventh_continuation.py"]
    with pytest.raises(ValueError):
        epoch.verify_epoch_source_evidence(freeze, qualified, review)


def test_checker_test_source_is_part_of_the_qualification_commitment():
    freeze, qualified, review = _source_documents()
    del freeze["qualification_sources"]["tests/unit/test_mechanism_handoff_bindings_v1.py"]
    with pytest.raises(ValueError):
        epoch.verify_epoch_source_evidence(freeze, qualified, review)


@pytest.fixture
def public_handoff_root(tmp_path, monkeypatch):
    # Exercise the real project-relative path and digest readers in a temporary root.
    root = tmp_path.resolve()
    monkeypatch.setitem(epoch.file_ref.__globals__, "ROOT", root)
    return root


@contextmanager
def _public_handoff_metadata(public_handoff_root):
    execution = public_handoff_root / "execution-001"
    cell = {"cell_id": "candidate_none", "protocol": "candidate", "arm": "none",
            "case": {"task_id": "public-toy"}}
    plan = {"round_number": 75}
    directory = execution / "cells/candidate_none/xarray/none"
    row = {"roles": {"implementation": {}, "review": {}}, "evidence_pins": {}}
    manifest_sha = {}
    receipts = {}

    def write(path, value):
        raw = (json.dumps(value, sort_keys=True) + "\n").encode()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return _sha(raw)

    for role in row["roles"]:
        path = directory / "verification" / role / "manifest.json"
        manifest_sha[role] = write(path, {"session_id": role + "-public-session"})
    for role in row["roles"]:
        path = directory / "verification" / role / "handoff-receipt.json"
        receipt = {
            "schema": "personal-memory/validation-handoff/v1", "role": role,
            "session_id": role + "-public-session",
            "scope": {"epoch": str(epoch.EPOCH), "round_number": 75, "task_id": "public-toy",
                      "cell_id": "candidate_none", "arm": "none"},
            "workspace_lifetime_id": "a" * 32,
            "implementation_manifest_sha256": manifest_sha["implementation"],
            "local_validation_manifest_sha256": manifest_sha[role],
            "semantic_classification_verified": False, "provider_delivery_verified": False,
        }
        row["evidence_pins"][str(path)] = write(path, receipt)
        receipts[role] = (path, receipt)

    def replace(role, field, value):
        path, document = receipts[role]
        document[field] = value
        # Re-pin the actual changed receipt, so rejection must concern the
        # cross-document claim, not a stale raw SHA.
        row["evidence_pins"][str(path)] = write(path, document)

    yield execution, plan, cell, row, replace


def test_same_lifetime_and_actual_local_manifests_are_accepted(public_handoff_root):
    with _public_handoff_metadata(public_handoff_root) as (execution, plan, cell, row, _):
        epoch.audit_handoff_sidecars(execution, plan, cell, row)


def test_different_well_formed_review_lifetime_is_rejected(public_handoff_root):
    with _public_handoff_metadata(public_handoff_root) as (execution, plan, cell, row, replace):
        replace("review", "workspace_lifetime_id", "b" * 32)
        with pytest.raises(ValueError):
            epoch.audit_handoff_sidecars(execution, plan, cell, row)


@pytest.mark.parametrize("token", [None, True, "a" * 31, "g" * 32])
def test_invalid_lifetime_token_is_rejected(token, public_handoff_root):
    with _public_handoff_metadata(public_handoff_root) as (execution, plan, cell, row, replace):
        replace("implementation", "workspace_lifetime_id", token)
        with pytest.raises(ValueError):
            epoch.audit_handoff_sidecars(execution, plan, cell, row)


def test_implementation_receipt_cannot_name_another_implementation_manifest(public_handoff_root):
    with _public_handoff_metadata(public_handoff_root) as (execution, plan, cell, row, replace):
        replace("implementation", "implementation_manifest_sha256", "f" * 64)
        with pytest.raises(ValueError):
            epoch.audit_handoff_sidecars(execution, plan, cell, row)
