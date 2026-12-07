"""Exercise the real public validation clients with toy source and no provider."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools.personal_memory.validation_handoff_v1 import (
    HandoffCoordinator,
    HandoffScope,
    HandoffValidationSession,
)


def _client(session, filename, *arguments, exit_code=0):
    result = subprocess.run(
        [sys.executable, str(session.queue_root / filename), *arguments],
        cwd=session.workspace,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == exit_code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def _role(handoff, root, role):
    return HandoffValidationSession(
        handoff.workspace, root / role, sys.executable, [], role, handoff=handoff,
    ).start()


def _close(session):
    receipt = session.finalize()
    session.cleanup_workspace()
    assert not session.queue_root.exists()
    return json.loads(Path(receipt["manifest_path"]).read_bytes())


def test_review_imports_exact_definition_into_a_fresh_registry(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    value = workspace / "value.py"
    value.write_text("VALUE = 1\n", encoding="utf-8")
    script = (
        "from pathlib import Path\nfrom value import VALUE\n"
        "print(Path(__file__).name, VALUE)\nassert VALUE == 2\n"
    )
    expected = "Value equals 2 — 公共约束"

    with HandoffCoordinator(
        HandoffScope("toy", 1, "value", "candidate_none", "candidate_none"),
        workspace,
        allows=lambda check: check.source_path == ".lab_validation/checks/public_check.py",
    ) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            (producer.queue_root / "checks" / "public_check.py").write_text(script, encoding="utf-8")
            _client(producer, "client.py", "register", "producer", ".lab_validation/checks/public_check.py",
                    "--expected", expected, "--mode", "python", exit_code=1)
        finally:
            original = _close(producer)
        review = _role(handoff, tmp_path, "review")
        try:
            offers = _client(review, "handoff.py", "list")["offers"]
            assert len(offers) == 1
            handle = offers[0]["handle"]
            received = _client(review, "handoff.py", "get", handle)["definition"]
            assert (received["script"], received["expected"], received["mode"]) == (script, expected, "python")
            assert received["source_path"] == ".lab_validation/checks/public_check.py"
            assert "stdout" not in received and "check_id" not in received

            classification = json.dumps({"new_contexts": 1, "case_attempts": 1, "basis": "public value contract"})
            before = _client(review, "handoff.py", "import", handle, "--as", "review_copy", "--qualified",
                             "--ledger", classification, exit_code=1)
            assert before["role_entry_match"] is True
            assert before["stdout"] == "public_check.py 1\n"
            value.write_text("VALUE = 2\n", encoding="utf-8")
            after = _client(review, "client.py", "run", "review_copy")
            assert after["stdout"] == "public_check.py 2\n"
        finally:
            manifest = _close(review)

    assert set(x.name for x in workspace.iterdir()) == {"value.py"}
    assert original["session_id"] != manifest["session_id"]
    assert [x["check_id"] for x in manifest["checks"]] == ["review_copy"]
    only_check = manifest["checks"][0]
    assert only_check["script_sha256"] == hashlib.sha256(script.encode()).hexdigest()
    assert only_check["expected_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
    assert only_check["source_path"] == received["source_path"]
    assert manifest["pairs"] == [{"check_id": "review_copy", "status": "proven", "before_run": 1,
                                  "after_run": 2, "source_changed": True}]


def _register(session, name, script=None):
    relative_path = f".lab_validation/checks/{name}.py"
    (session.workspace / relative_path).write_text(script or f"print({name!r})\n", encoding="utf-8")
    return _client(session, "client.py", "register", name, relative_path, "--expected", f"prints {name}")


def _import(session, handle, name, contexts, attempts, *, exit_code=0):
    ledger = json.dumps({"new_contexts": contexts, "case_attempts": attempts, "basis": "bounded public check"})
    return _client(session, "handoff.py", "import", handle, "--as", name, "--qualified", "--ledger", ledger,
                   exit_code=exit_code)


def test_review_classification_cannot_reset_cumulative_claims(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            _register(producer, "one")
            _register(producer, "two")
        finally:
            _close(producer)
        review = _role(handoff, tmp_path, "review")
        try:
            first, second = _client(review, "handoff.py", "list")["offers"]
            accepted = _import(review, first["handle"], "copy_one", 2, 2)
            rejected = _import(review, second["handle"], "copy_two", 1, 1, exit_code=1)
            assert rejected["status"] == "handoff_unavailable"
            over = _import(review, second["handle"], "copy_two", 3, 3, exit_code=1)
            assert over["status"] == "handoff_unavailable"
            _client(review, "client.py", "run", "copy_one")
        finally:
            manifest = _close(review)

    assert [x["check_id"] for x in manifest["checks"]] == ["copy_one"]
    assert manifest["complete"] is True
    receipt = json.loads((tmp_path / "review" / "handoff-receipt.json").read_bytes())
    assert receipt["semantic_classification_verified"] is False
    assert receipt["provider_delivery_verified"] is False
    writes = [event for event in receipt["events"] if event.get("request_id") == accepted["request_id"]
              and event.get("response_written") is True]
    assert len(writes) == 1 and len(writes[0]["response_sha256"]) == 64


def test_only_eligible_same_cell_offers_are_visible_and_executable(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    scopes = [HandoffScope("toy", 1, "value", cell, arm)
              for cell, arm in (("first", "memory"), ("second", "none"))]
    old_handle = None
    for scope in scopes:
        with HandoffCoordinator(scope, workspace, allows=lambda item: item.source_path.endswith("eligible.py")) as handoff:
            producer = _role(handoff, tmp_path / scope.cell_id, "implementation")
            try:
                empty = _client(producer, "handoff.py", "list", exit_code=1)
                assert set(empty) == {"ok", "status", "request_id"}
                _register(producer, "eligible")
                _register(producer, "rejected")
                (workspace / "ordinary.py").write_text("print('ordinary')\n", encoding="utf-8")
                _client(producer, "client.py", "register", "outside_helper", "ordinary.py",
                        "--expected", "ordinary file allowed for local-only definition")
            finally:
                assert _close(producer)["complete"] is True

            review = _role(handoff, tmp_path / scope.cell_id, "review")
            try:
                offers = _client(review, "handoff.py", "list")["offers"]
                assert [x["source_path"] for x in offers] == [".lab_validation/checks/eligible.py"]
                handle = offers[0]["handle"]
                if old_handle is not None:
                    unavailable = _client(review, "handoff.py", "get", old_handle, exit_code=1)
                    assert set(unavailable) == {"ok", "status", "request_id"}
                assert _import(review, handle, "review_local", 1, 1)["stdout"] == "eligible\n"
                _client(review, "client.py", "run", "review_local")
            finally:
                assert _close(review)["complete"] is True
            old_handle = handle


def test_changed_workspace_lifetime_cannot_receive_own_prior_offers(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            _register(producer, "original_workspace")
        finally:
            _close(producer)
        workspace.rename(tmp_path / "old-public")
        workspace.mkdir()
        with pytest.raises(ValueError, match="workspace identity changed"):
            _role(handoff, tmp_path, "review")
    assert not (workspace / ".lab_validation").exists()


def test_local_only_replay_has_no_access_to_producer_id(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            _register(producer, "producer_only")
        finally:
            _close(producer)
        review = _role(handoff, tmp_path, "review")
        try:
            offer = _client(review, "handoff.py", "list")["offers"][0]
            rejected = _import(review, offer["handle"], "producer_only", 1, 1, exit_code=1)
            assert rejected["status"] == "handoff_unavailable"
            response = _client(review, "client.py", "run", "producer_only", exit_code=1)
            assert set(response) == {"ok", "status", "request_id"}
            assert response["status"] == "request_rejected"
        finally:
            manifest = _close(review)
    assert manifest["checks"] == [] and manifest["runs"] == []


def test_import_keeps_pytest_mode_and_logical_relative_file_behavior(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    script = (
        "from pathlib import Path\n"
        "def test_public_value():\n"
        "    path = Path(__file__)\n"
        "    assert path.name == 'checker.py'\n"
        "    assert path.read_text().startswith('from pathlib import Path')\n"
    )
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            (producer.queue_root / "checks" / "checker.py").write_text(script, encoding="utf-8")
            _client(producer, "client.py", "register", "p", ".lab_validation/checks/checker.py",
                    "--expected", "one truthful public test passes", "--mode", "pytest")
        finally:
            _close(producer)
        review = _role(handoff, tmp_path, "review")
        try:
            offers = _client(review, "handoff.py", "list")["offers"]
            assert [offer["mode"] for offer in offers] == ["pytest"]
            imported = _import(review, offers[0]["handle"], "pytest_copy", 1, 1)
            assert "1 passed" in imported["stdout"]
        finally:
            manifest = _close(review)
    assert manifest["checks"][0]["mode"] == "pytest"
    assert list(workspace.iterdir()) == []


def test_real_import_spawn_failure_remains_incomplete_after_a_later_normal_run(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    launcher = tmp_path / "owned-launcher"
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            _register(producer, "original")
        finally:
            _close(producer)
        review = HandoffValidationSession(workspace, tmp_path / "review", sys.executable,
                                          [str(launcher)], "review", handoff=handoff).start()
        try:
            offer = _client(review, "handoff.py", "list")["offers"][0]
            rejected = _import(review, offer["handle"], "imported", 1, 1, exit_code=1)
            assert rejected["status"] == "handoff_unavailable"
            launcher.write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
            launcher.chmod(0o700)
            assert _register(review, "ordinary")["stdout"] == "ordinary\n"
        finally:
            manifest = _close(review)

    assert [run["check_id"] for run in manifest["runs"]] == ["ordinary"]
    assert manifest["complete"] is False
    assert "handoff_execution_failure:FileNotFoundError" in manifest["issues"]


@pytest.mark.parametrize("tamper_kind", ["same_size", "larger"])
def test_observed_active_helper_tampering_survives_restoration_and_normal_run(tmp_path, tamper_kind):
    workspace = tmp_path / "public"
    workspace.mkdir()
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            _register(producer, "original")
        finally:
            _close(producer)
        review = _role(handoff, tmp_path, "review")
        try:
            helper = review.queue_root / "handoff.py"
            original = helper.read_bytes()
            altered = (original.replace(b"Read or import", b"Peek or import", 1)
                       if tamper_kind == "same_size" else original + b"\n# altered while the service is active\n")
            assert altered != original
            try:
                helper.chmod(0o600)
                helper.write_bytes(altered)
                response = _client(review, "handoff.py", "list", exit_code=1)
                assert set(response) == {"ok", "status", "request_id"}
            finally:
                helper.write_bytes(original)
                helper.chmod(0o444)
            assert _register(review, "ordinary")["stdout"] == "ordinary\n"
        finally:
            manifest = _close(review)

    assert [run["check_id"] for run in manifest["runs"]] == ["ordinary"]
    assert manifest["complete"] is False
    assert "handoff_helper_integrity_failure:ValueError" in manifest["issues"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write the read-only directory used to cause EACCES")
def test_real_stage_permission_failure_remains_incomplete_after_normal_run(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            _register(producer, "original")
        finally:
            _close(producer)
        review = _role(handoff, tmp_path, "review")
        try:
            offer = _client(review, "handoff.py", "list")["offers"][0]
            checks = review.queue_root / "checks"
            try:
                checks.chmod(0o500)
                response = _import(review, offer["handle"], "no_stage", 1, 1, exit_code=1)
                assert response["status"] == "handoff_unavailable"
            finally:
                checks.chmod(0o700)
            assert _register(review, "ordinary")["stdout"] == "ordinary\n"
        finally:
            manifest = _close(review)

    assert [check["check_id"] for check in manifest["checks"]] == ["ordinary"]
    assert manifest["complete"] is False
    assert "handoff_staging_failure:PermissionError" in manifest["issues"]


def test_existing_stage_filename_is_an_optional_refusal(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            _register(producer, "original")
        finally:
            _close(producer)
        review = _role(handoff, tmp_path, "review")
        try:
            offer = _client(review, "handoff.py", "list")["offers"][0]
            collision = review.queue_root / "checks" / "original.py"
            collision.write_text("print('local file')\n", encoding="utf-8")
            response = _import(review, offer["handle"], "no_overwrite", 1, 1, exit_code=1)
            assert response["status"] == "handoff_unavailable"
            assert collision.read_text(encoding="utf-8") == "print('local file')\n"
            assert _register(review, "ordinary")["stdout"] == "ordinary\n"
        finally:
            manifest = _close(review)

    assert [check["check_id"] for check in manifest["checks"]] == ["ordinary"]
    assert manifest["complete"] is True
    assert manifest["issues"] == []


def test_active_review_workspace_replacement_remains_observed_after_restore(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    moved = tmp_path / "owned-original-public"
    with HandoffCoordinator(HandoffScope("toy", 1, "value", "c", "memory"), workspace,
                            allows=lambda _: True) as handoff:
        producer = _role(handoff, tmp_path, "implementation")
        try:
            _register(producer, "original")
        finally:
            _close(producer)
        review = _role(handoff, tmp_path, "review")
        try:
            workspace.rename(moved)
            workspace.mkdir()
            try:
                response = _client(review, moved / ".lab_validation" / "handoff.py", "list", exit_code=1)
                assert set(response) == {"ok", "status", "request_id"}
            finally:
                workspace.rmdir()
                moved.rename(workspace)
            assert _register(review, "ordinary")["stdout"] == "ordinary\n"
        finally:
            manifest = _close(review)

    assert [run["check_id"] for run in manifest["runs"]] == ["ordinary"]
    assert manifest["complete"] is False
    assert "handoff_workspace_integrity_failure:ValueError" in manifest["issues"]
