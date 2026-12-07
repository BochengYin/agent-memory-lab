"""Real toy check processes and file queues; no models, Docker or credentials."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import pytest

from agent_memory_lab.run_records.secret_filtering import ExactValueRunRecordSecretFilter
from tools.personal_memory.validation_evidence_v2 import (
    ValidationSession, common_instructions, snapshot_workspace,
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*_args, **_kwargs):
        raise AssertionError("toy validation tests do not use network or providers")
    monkeypatch.setattr("socket.socket", denied)


@pytest.fixture
def session(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    (workspace / "public_value.py").write_text("VALUE = 1\n")
    sessions = []

    def create(**kwargs):
        evidence = tmp_path / f"evidence-{len(sessions)}"
        value = ValidationSession(workspace, evidence, sys.executable, [], "implementation", **kwargs)
        value.start()
        sessions.append(value)
        return value

    yield create
    for value in sessions:
        if not value._finalized:
            value.finalize()


def _script(session, text, name="check.py"):
    path = session.queue_root / "checks" / name
    path.write_text(text)
    return path.relative_to(session.workspace).as_posix()


def _client(session, *arguments, expected_exit=0):
    command = [sys.executable, str(session.queue_root / "client.py"), *arguments]
    result = subprocess.run(command, cwd=session.workspace, capture_output=True, text=True,
                            timeout=15, check=False)
    assert result.returncode == expected_exit, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def _manifest(session):
    receipt = session.finalize()
    path = Path(receipt["manifest_path"])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt["manifest_sha256"]
    return receipt, json.loads(path.read_text())


def test_register_executes_baseline_then_rerun_uses_frozen_script_and_expected(session):
    value = session()
    original = "from public_value import VALUE\nprint('observed', VALUE)\nassert VALUE == 2\n"
    path = _script(value, original)
    first = _client(value, "register", "boundary", path, "--expected", "VALUE equals 2", expected_exit=1)
    assert first["complete"] is True and first["exit_code"] == 1
    assert first["role_entry_match"] is True and "AssertionError" in first["stderr"]
    (value.workspace / "public_value.py").write_text("VALUE = 2\n")
    (value.workspace / path).write_text("raise RuntimeError('unregistered replacement')\n")
    second = _client(value, "run", "boundary")
    assert second["complete"] is True and second["stdout"] == "observed 2\n"
    receipt, manifest = _manifest(value)
    assert receipt["complete"] is True
    assert manifest["pairs"][0]["status"] == "proven"
    assert manifest["pairs"][0]["source_changed"] is True
    assert manifest["runs"][0]["end_sequence"] < manifest["runs"][1]["start_sequence"]
    assert manifest["runs"][0]["script_sha256"] == manifest["runs"][1]["script_sha256"]
    assert manifest["runs"][0]["expected_sha256"] == manifest["runs"][1]["expected_sha256"]
    assert (value.evidence_root / "scripts/boundary.py").read_text() == original
    assert (value.evidence_root / "scripts/boundary.expected.txt").read_text() == "VALUE equals 2"
    assert manifest["unmediated_execution_coverage"] == "unknown"
    assert manifest["semantic_use_inferred"] is False


def test_no_pair_or_late_first_run_stays_unknown(session):
    value = session()
    (value.workspace / "public_value.py").write_text("VALUE = 2\n")
    path = _script(value, "print('real execution')\n")
    _client(value, "register", "late", path, "--expected", "prints a message")
    _client(value, "run", "late")
    _, manifest = _manifest(value)
    assert manifest["runs"][0]["first_run_phase"] == "not_before"
    assert manifest["pairs"][0]["status"] == "unknown"


def test_one_execution_cannot_be_promoted_into_before_after_pair(session):
    value = session()
    path = _script(value, "print('only run')\n")
    _client(value, "register", "single", path, "--expected", "prints once")
    _, manifest = _manifest(value)
    assert len(manifest["runs"]) == 1 and manifest["pairs"][0]["status"] == "unknown"


def test_complete_separate_stdout_stderr_are_not_limited_to_old_excerpt_size(session):
    value = session()
    path = _script(value, "import sys\nprint('A' * 6000)\nprint('B' * 5000, file=sys.stderr)\n")
    response = _client(value, "register", "streams", path, "--expected", "two full streams")
    assert len(response["stdout"]) == 6001 and len(response["stderr"]) == 5001
    _, manifest = _manifest(value)
    for stream, count in (("stdout", 6001), ("stderr", 5001)):
        observed = manifest["runs"][0]["outputs"][stream]
        assert observed["complete"] is True
        assert observed["observed_bytes"] == observed["captured_bytes"] == count
        blob = value.evidence_root / observed["path"]
        assert len(blob.read_bytes()) == count
        assert hashlib.sha256(blob.read_bytes()).hexdigest() == observed["saved_sha256"]
        assert blob.stat().st_mode & 0o777 == 0o600


def test_environment_is_explicit_and_does_not_inherit_ambient_credentials(session, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_AMBIENT_CREDENTIAL", "must-not-reach-check")
    value = session(environment_override={"LC_ALL": "C", "PYTHONIOENCODING": "utf-8"})
    path = _script(value, "import os\nassert 'SYNTHETIC_AMBIENT_CREDENTIAL' not in os.environ\n"
                         "assert os.environ['PYTHONNOUSERSITE'] == '1'\nprint('clean environment')\n")
    assert _client(value, "register", "environment", path, "--expected", "no ambient value")["stdout"] == "clean environment\n"


def test_registered_and_common_secrets_are_removed_before_any_output_is_saved(session):
    credential = "SYNTHETIC_SENSITIVE_VALUE"
    value = session(secret_filter=ExactValueRunRecordSecretFilter((credential,)))
    path = _script(value, "import sys\nprint('SYNTHETIC_' + 'SENSITIVE_VALUE')\n"
                         "print('Author' + 'ization: ' + 'Bear' + 'er test-example-' + 'token-12345', file=sys.stderr)\n")
    response = _client(value, "register", "redacted", path, "--expected", "redacted outputs")
    assert credential not in response["stdout"]
    assert "test-example-token-12345" not in response["stderr"]
    assert "[REDACTED_SECRET]" in response["stdout"]
    _manifest(value)
    # Public script contains a deliberately split registered value, never the full value.
    for path in value.evidence_root.rglob("*"):
        if path.is_file():
            assert credential.encode() not in path.read_bytes()


def test_secret_bearing_script_is_rejected_not_executed_or_persisted(session):
    secret = "SYNTHETIC_BLOCKED_PRIVATE_VALUE"
    value = session(secret_filter=ExactValueRunRecordSecretFilter((secret,)))
    path = _script(value, f"print({secret!r})\n")
    response = _client(value, "register", "rejected", path, "--expected", "no execution", expected_exit=1)
    assert response["ok"] is False
    receipt, manifest = _manifest(value)
    assert receipt["complete"] is False and manifest["runs"] == []
    assert not (value.evidence_root / "scripts/rejected.py").exists()
    assert secret not in json.dumps(manifest)


def test_paths_cannot_escape_workspace_or_follow_a_script_symlink(session, tmp_path):
    value = session()
    outside = tmp_path / "outside.py"
    outside.write_text("print('not an eligible workspace script')\n")
    _client(value, "register", "escape", "../outside.py", "--expected", "reject", expected_exit=1)
    (value.queue_root / "checks/link.py").symlink_to(outside)
    _client(value, "register", "linked", ".lab_validation/checks/link.py", "--expected", "reject", expected_exit=1)
    _, manifest = _manifest(value)
    assert manifest["runs"] == []


def test_output_quota_stops_check_and_does_not_save_a_partial_stream_as_complete(session):
    value = session(output_limit_bytes=1024)
    path = _script(value, "import sys\nsys.stdout.write('A' * 100000)\nsys.stdout.flush()\n")
    response = _client(value, "register", "quota", path, "--expected", "large output", expected_exit=124)
    assert response["complete"] is False and response["stdout"] is None
    receipt, manifest = _manifest(value)
    run = manifest["runs"][0]
    assert receipt["complete"] is False and run["stop_reason"] == "output_limit"
    assert run["process_reaped"] is True and type(run["process_group_absent"]) is bool
    assert all(stream["complete"] is False and stream["path"] is None for stream in run["outputs"].values())


def test_timeout_is_incomplete_with_real_process_group_cleanup(session):
    value = session(check_timeout_seconds=0.2)
    path = _script(value, "import time\nprint('started', flush=True)\ntime.sleep(5)\n")
    response = _client(value, "register", "deadline", path, "--expected", "must finish", expected_exit=124)
    receipt, manifest = _manifest(value)
    run = manifest["runs"][0]
    assert response["complete"] is receipt["complete"] is False
    assert run["stop_reason"] == "timeout" and run["process_group_absent"] is True
    assert run["exit_code"] != 0


def test_pytest_uses_frozen_bytes_without_loading_workspace_conftest(session):
    import pygments
    # The toy child receives this public dependency location explicitly, not
    # the controller's environment or its credentials.
    dependency = str(Path(pygments.__file__).resolve().parent.parent)
    value = session()
    value._environment["PYTHONPATH"] += os.pathsep + dependency
    (value.workspace / "conftest.py").write_text("raise RuntimeError('must not load workspace conftest')\n")
    path = _script(value, "def test_one():\n    assert 1 == 1\n\ndef test_two():\n    assert 2 == 2\n")
    first = _client(value, "register", "pytest_check", path, "--expected", "two public checks", "--mode", "pytest")
    assert "2 passed" in first["stdout"]
    (value.workspace / path).write_text("raise RuntimeError('mutable original must not execute')\n")
    assert "2 passed" in _client(value, "run", "pytest_check")["stdout"]


def test_snapshot_excludes_auxiliary_caches_and_does_not_follow_links(tmp_path):
    workspace = tmp_path / "public"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("outside one")
    (workspace / "link").symlink_to(outside)
    before = snapshot_workspace(workspace)
    outside.write_text("outside two")
    for name in (".lab_validation", ".git", ".pytest_cache", "__pycache__"):
        directory = workspace / name
        directory.mkdir()
        (directory / "transient").write_text("not production state")
    assert snapshot_workspace(workspace) == before
    (workspace / "public.py").write_text("VALUE = 1\n")
    assert snapshot_workspace(workspace) != before


def test_cleanup_only_removes_owned_helper_and_retains_trusted_evidence(session):
    value = session()
    original = (value.workspace / "public_value.py").read_bytes()
    path = _script(value, "print('done')\n")
    _client(value, "register", "cleanup", path, "--expected", "done")
    receipt, _ = _manifest(value)
    value.cleanup_workspace()
    assert not value.queue_root.exists()
    assert (value.workspace / "public_value.py").read_bytes() == original
    assert Path(receipt["manifest_path"]).exists()


def test_helper_tampering_blocks_cleanup_instead_of_deleting_replaced_content(session):
    value = session()
    (value.queue_root / "client.py").unlink()
    (value.queue_root / "client.py").write_text("# modified client\n")
    receipt, manifest = _manifest(value)
    assert receipt["complete"] is False
    assert any("helper_integrity" in issue for issue in manifest["issues"])
    with pytest.raises(ValueError):
        value.cleanup_workspace()
    assert value.queue_root.exists()


def test_queue_rejects_forged_result_fields(session):
    value = session()
    request_id = uuid.uuid4().hex
    request = {"request_id": request_id, "session_id": value.session_id, "operation": "run",
               "check_id": "invented", "exit_code": 0, "stdout": "pretend success"}
    (value.queue_root / "requests" / f"{request_id}.json").write_text(json.dumps(request))
    deadline = time.monotonic() + 3
    response = value.queue_root / "responses" / f"{request_id}.json"
    while not response.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert json.loads(response.read_text())["ok"] is False
    _, manifest = _manifest(value)
    assert manifest["runs"] == []


def test_common_instructions_use_explicit_python_and_immediate_registration():
    text = common_instructions(sys.executable)
    assert str(Path(sys.executable)) in text
    assert "client.py register CHECK_ID" in text and "client.py run CHECK_ID" in text
    assert "immediately runs" in text and "outside" in text


def test_finalize_closes_an_active_check_and_keeps_its_incomplete_evidence(session):
    value = session(check_timeout_seconds=10)
    path = _script(value, "import time\nprint('active', flush=True)\ntime.sleep(8)\n")
    client = subprocess.Popen([sys.executable, str(value.queue_root / "client.py"),
                               "register", "active", path, "--expected", "bounded completion"],
                              cwd=value.workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 3
    while value._active is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert value._active is not None
    receipt, manifest = _manifest(value)
    stdout, stderr = client.communicate(timeout=5)
    assert client.returncode == 124, (stdout, stderr)
    assert receipt["complete"] is False
    assert manifest["runs"][0]["stop_reason"] == "session_finalized"
    assert manifest["runs"][0]["process_reaped"] is True


def test_untrusted_queue_directory_cannot_redirect_host_writes_outside_helper(session, tmp_path):
    value = session()
    original = value.queue_root / "responses"
    original.rename(value.queue_root / "responses-original")
    outside = tmp_path / "outside-responses"
    outside.mkdir()
    original.symlink_to(outside, target_is_directory=True)
    request_id = uuid.uuid4().hex
    request = {"request_id": request_id, "session_id": value.session_id, "operation": "run", "check_id": "none"}
    (value.queue_root / "requests" / f"{request_id}.json").write_text(json.dumps(request))
    deadline = time.monotonic() + 3
    response = value.queue_root / "responses-original" / f"{request_id}.json"
    while not response.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert list(outside.iterdir()) == []
    assert json.loads(response.read_text())["ok"] is False
    receipt, _ = _manifest(value)
    assert receipt["complete"] is False
