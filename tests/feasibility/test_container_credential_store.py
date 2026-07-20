from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path, PurePosixPath

import pytest

from tools.feasibility_checks._support.container_credential_store import (
    CODEX_HOME,
    CREDENTIAL_STORE_ROOT_CAPABILITIES,
    CREDENTIAL_STORE_TMPFS_MOUNT,
    CREDENTIAL_STORE_TMPFS_OPTIONS,
    MAXIMUM_CAPTURED_OUTPUT_BYTES,
    OUTSIDE_WRITABLE_ROOTS,
    PRODUCTION_CONTAINER_CREDENTIAL_STORE,
    ContainerCredentialStoreAction,
    build_synthetic_container_credential_store_program,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient

_PINNED_NODE_IMAGE_CONTENT_ID = (
    "sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc"
)


def _split_uid_docker_fixture_available() -> bool:
    try:
        with tempfile.TemporaryDirectory() as directory:
            docker = IsolatedDockerClient(Path(directory))
            daemon = docker.run("version", "--format", "{{.Server.Version}}", check=False)
            image = docker.resolve_local_image(_PINNED_NODE_IMAGE_CONTENT_ID)
    except (FileNotFoundError, RuntimeError, subprocess.TimeoutExpired):
        return False
    return daemon.returncode == 0 and image is not None


def _run(
    program,
    action: ContainerCredentialStoreAction,
    *,
    attempt_id: str | None = None,
    captured: bytes = b"",
) -> subprocess.CompletedProcess[bytes]:
    command = program.command(action, attempt_id=attempt_id)
    return subprocess.run(
        command.arguments,
        input=captured,
        capture_output=True,
        check=False,
        timeout=10,
    )


def _prepare_synthetic_container(tmp_path: Path):
    credential_mount = tmp_path / "credential-store"
    credential_mount.mkdir(mode=0o711)
    for relative in ("home/agent", "workspace", "tmp"):
        path = tmp_path / relative
        path.mkdir(parents=True, mode=0o700)
    program = build_synthetic_container_credential_store_program(
        container_root=tmp_path,
        agent_uid=os.getuid(),
        root_uid=os.getuid(),
    )
    initialized = _run(program, ContainerCredentialStoreAction.INITIALIZE)
    assert initialized.returncode == 0
    assert initialized.stderr == b""
    assert json.loads(initialized.stdout) == {"initialized": True}
    return program


def _write_auth(tmp_path: Path, value: dict[str, object]) -> Path:
    auth = tmp_path / "credential-store/.codex/auth.json"
    auth.write_text(json.dumps(value) + "\n", encoding="utf-8")
    auth.chmod(0o600)
    return auth


def test_initialize_preserves_materializer_owned_codex_home_and_adds_observer(
    tmp_path: Path,
) -> None:
    credential_root = tmp_path / "credential-store"
    credential_root.mkdir(mode=0o711)
    for relative in ("home/agent", "workspace", "tmp"):
        (tmp_path / relative).mkdir(parents=True, mode=0o700)
    codex_home = credential_root / ".codex"
    codex_home.mkdir(mode=0o700)
    auth = codex_home / "auth.json"
    auth.write_text(
        json.dumps(
            {
                "auth_mode": "chatgpt",
                "OPENAI_API_KEY": None,
                "tokens": {
                    "access_token": "synthetic-access-token-materialized",
                    "refresh_token": "synthetic-refresh-token-materialized",
                    "id_token": "synthetic-id-token-materialized",
                },
                "last_refresh": "2026-07-19T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    auth.chmod(0o600)
    before = auth.read_bytes()
    program = build_synthetic_container_credential_store_program(
        container_root=tmp_path,
        agent_uid=os.getuid(),
        root_uid=os.getuid(),
    )

    initialized = _run(program, ContainerCredentialStoreAction.INITIALIZE)

    assert initialized.returncode == 0
    assert initialized.stderr == b""
    assert json.loads(initialized.stdout) == {"initialized": True}
    assert auth.read_bytes() == before
    generations = credential_root / ".aml-auth-generations"
    assert stat.S_IMODE(codex_home.stat().st_mode) == 0o700
    assert stat.S_IMODE(generations.stat().st_mode) == 0o700
    assert list(generations.iterdir()) == []


def test_production_program_pins_an_independent_codex_home_and_execution_users() -> None:
    assert PurePosixPath("/credential-store/.codex") == CODEX_HOME
    assert PurePosixPath("/credential-store") == CREDENTIAL_STORE_TMPFS_MOUNT
    assert CREDENTIAL_STORE_TMPFS_OPTIONS == (
        "/credential-store:rw,nosuid,nodev,noexec,uid=0,gid=0,mode=0711"
    )
    assert CREDENTIAL_STORE_ROOT_CAPABILITIES == (
        "CHOWN",
        "DAC_READ_SEARCH",
        "KILL",
        "SETGID",
        "SETUID",
    )
    assert (
        PurePosixPath("/home/agent"),
        PurePosixPath("/workspace"),
        PurePosixPath("/tmp"),
    ) == OUTSIDE_WRITABLE_ROOTS
    assert (
        PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
            ContainerCredentialStoreAction.FORCE_EXPIRE
        ).run_as_uid
        == 10001
    )
    assert (
        PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
            ContainerCredentialStoreAction.SNAPSHOT_GENERATION,
            attempt_id="attempt-1",
        ).run_as_uid
        == 0
    )
    assert (
        PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
            ContainerCredentialStoreAction.SCAN_OUTPUT
        ).run_as_uid
        == 0
    )
    assert (
        PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
            ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT
        ).run_as_uid
        == 0
    )


@pytest.mark.skipif(
    not _split_uid_docker_fixture_available(),
    reason="requires a running Docker daemon and the pinned Node provider image",
)
def test_linux_split_uid_keeps_generations_root_only_while_agent_can_force_expiry(
    tmp_path: Path,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "docker-client")
    container_name = f"aml-credential-store-{uuid.uuid4().hex[:12]}"
    container_id: str | None = None
    old_token = "synthetic-linux-old-token-1234567890"
    capability_arguments = tuple(
        argument
        for capability in CREDENTIAL_STORE_ROOT_CAPABILITIES
        for argument in ("--cap-add", capability)
    )
    try:
        container_id = docker.create_container(
            "create",
            "--name",
            container_name,
            "--pull",
            "never",
            "--read-only",
            "--tmpfs",
            CREDENTIAL_STORE_TMPFS_OPTIONS,
            "--tmpfs",
            "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
            "--tmpfs",
            "/workspace:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
            "--cap-drop",
            "ALL",
            *capability_arguments,
            "--security-opt",
            "no-new-privileges",
            "--network",
            "none",
            "--user",
            "10001:10001",
            "--log-driver",
            "none",
            _PINNED_NODE_IMAGE_CONTENT_ID,
            "sleep",
            "120",
        )
        docker.run("start", container_id)

        def execute(action: ContainerCredentialStoreAction, *, attempt_id: str | None = None):
            command = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
                action,
                attempt_id=attempt_id,
            )
            return docker.run(
                "exec",
                "--user",
                f"{command.run_as_uid}:{command.run_as_uid}",
                container_id,
                *command.arguments,
                check=False,
            )

        initialized = execute(ContainerCredentialStoreAction.INITIALIZE)
        assert initialized.returncode == 0, initialized.stderr
        create_auth_script = f"""
const fs = require('fs');
const target = '/credential-store/.codex/auth.json';
fs.writeFileSync(target, JSON.stringify({{
  tokens: {{access_token: {old_token!r}, refresh_token: 'synthetic-linux-refresh-0987654321'}}
}}) + '\\n', {{mode: 0o600}});
fs.chmodSync(target, 0o600);
"""
        created_auth = docker.run(
            "exec",
            "--user",
            "10001:10001",
            container_id,
            "node",
            "-e",
            create_auth_script,
            check=False,
        )
        assert created_auth.returncode == 0, created_auth.stderr

        snapshot = execute(
            ContainerCredentialStoreAction.SNAPSHOT_GENERATION,
            attempt_id="attempt-1",
        )
        forced = execute(ContainerCredentialStoreAction.FORCE_EXPIRE)
        forced_marker = execute(ContainerCredentialStoreAction.FORCED_EXPIRY_MARKER_STATE)
        capability_probe = docker.run(
            "exec",
            "--user",
            "10001:10001",
            container_id,
            "node",
            "-e",
            (
                "const text=require('fs').readFileSync('/proc/self/status','utf8');"
                "const match=/^CapEff:\\s*([0-9a-f]+)$/mi.exec(text);"
                "process.stdout.write(JSON.stringify({capless:!!match&&!/[^0]/.test(match[1])}));"
            ),
            check=False,
        )
        mutation_probe = docker.run(
            "exec",
            "--user",
            "10001:10001",
            container_id,
            "node",
            "-e",
            (
                "try { require('fs').unlinkSync("
                "'/credential-store/.aml-auth-generations/attempt-1.auth.json'"
                "); process.stdout.write('mutable'); } "
                "catch (_error) { process.stdout.write('blocked'); }"
            ),
            check=False,
        )
        scanner = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
            ContainerCredentialStoreAction.SCAN_OUTPUT
        )
        scan_result = subprocess.run(
            [
                docker.executable,
                "exec",
                "--interactive",
                "--user",
                "0:0",
                container_id,
                *scanner.arguments,
            ],
            input=f"provider leaked {old_token}".encode(),
            capture_output=True,
            check=False,
            timeout=10,
            env=docker.subprocess_environment(),
        )

        assert snapshot.returncode == 0, snapshot.stderr
        assert forced.returncode == 0, forced.stderr
        assert json.loads(forced_marker.stdout) == {"forced_expiry_marker_present": True}
        assert forced.stdout == forced.stderr == ""
        assert capability_probe.returncode == 0
        assert json.loads(capability_probe.stdout) == {"capless": True}
        assert mutation_probe.returncode == 0
        assert mutation_probe.stdout == "blocked"
        assert scan_result.returncode == 0
        assert json.loads(scan_result.stdout) == {"secret_exposure_detected": True}
        assert old_token.encode() not in scan_result.stdout
        assert scan_result.stderr == b""
    finally:
        if container_id is not None:
            assert docker.force_remove_container(container_id)


def test_initialize_creates_only_the_fixed_private_store_layout(tmp_path: Path) -> None:
    _prepare_synthetic_container(tmp_path)

    codex_home = tmp_path / "credential-store/.codex"
    generations = tmp_path / "credential-store/.aml-auth-generations"
    assert stat.S_IMODE(codex_home.stat().st_mode) == 0o700
    assert stat.S_IMODE(generations.stat().st_mode) == 0o700
    assert set((tmp_path / "credential-store").iterdir()) == {
        codex_home,
        generations,
    }


def test_auth_reads_return_only_fixed_state_and_an_opaque_snapshot(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    secret = "synthetic-access-token-1234567890"
    refresh = "synthetic-refresh-token-0987654321"
    auth = _write_auth(
        tmp_path,
        {
            "tokens": {"access_token": secret, "refresh_token": refresh},
            "last_refresh": "2026-07-16T00:00:00Z",
        },
    )

    state_result = _run(program, ContainerCredentialStoreAction.AUTH_STATE)
    private_result = _run(program, ContainerCredentialStoreAction.AUTH_PRIVATE)
    snapshot_result = _run(program, ContainerCredentialStoreAction.AUTH_SNAPSHOT)

    assert state_result.returncode == private_result.returncode == snapshot_result.returncode == 0
    assert json.loads(state_result.stdout) == {"access": True, "refresh": True}
    assert json.loads(private_result.stdout) == {"private": True}
    assert json.loads(snapshot_result.stdout) == {
        "snapshot": hashlib.sha256(auth.read_bytes()).hexdigest()
    }
    all_output = state_result.stdout + private_result.stdout + snapshot_result.stdout
    assert secret.encode() not in all_output
    assert refresh.encode() not in all_output
    assert state_result.stderr == private_result.stderr == snapshot_result.stderr == b""


def test_every_auth_read_revalidates_the_private_store_layout(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    _write_auth(
        tmp_path,
        {"tokens": {"access_token": "synthetic-layout-token-1234567890"}},
    )
    (tmp_path / "credential-store/.codex").chmod(0o755)

    result = _run(program, ContainerCredentialStoreAction.AUTH_SNAPSHOT)

    assert result.returncode != 0
    assert result.stdout == result.stderr == b""


@pytest.mark.parametrize(
    "action",
    (
        ContainerCredentialStoreAction.AUTH_STATE,
        ContainerCredentialStoreAction.AUTH_PRIVATE,
        ContainerCredentialStoreAction.AUTH_SNAPSHOT,
        ContainerCredentialStoreAction.FORCE_EXPIRE,
        ContainerCredentialStoreAction.SNAPSHOT_GENERATION,
        ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
    ),
)
@pytest.mark.parametrize("invalid_kind", ("symlink", "directory", "fifo", "wide", "hardlink"))
def test_auth_reads_reject_unsafe_file_identity_or_shape(
    tmp_path: Path,
    action: ContainerCredentialStoreAction,
    invalid_kind: str,
) -> None:
    program = _prepare_synthetic_container(tmp_path)
    secret = "synthetic-unsafe-auth-token-1234567890"
    auth = _write_auth(tmp_path, {"tokens": {"access_token": secret}})
    if invalid_kind == "symlink":
        target = auth.with_name("real-auth.json")
        auth.rename(target)
        auth.symlink_to(target)
    elif invalid_kind == "directory":
        auth.unlink()
        auth.mkdir(mode=0o600)
    elif invalid_kind == "fifo":
        auth.unlink()
        os.mkfifo(auth, mode=0o600)
    elif invalid_kind == "wide":
        auth.chmod(0o644)
    else:
        os.link(auth, auth.with_name("auth-hardlink.json"))

    result = _run(
        program,
        action,
        attempt_id=(
            "attempt-1" if action is ContainerCredentialStoreAction.SNAPSHOT_GENERATION else None
        ),
    )

    assert result.returncode != 0
    assert result.stdout == b""
    assert result.stderr == b""


def test_force_expiry_atomically_replaces_only_the_validated_auth_file(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    old_access = "synthetic-old-access-token-1234567890"
    refresh = "synthetic-stable-refresh-token-0987654321"
    auth = _write_auth(
        tmp_path,
        {
            "tokens": {"access_token": old_access, "refresh_token": refresh},
            "last_refresh": "2026-07-16T00:00:00Z",
            "preserved": {"account": "synthetic-account"},
        },
    )
    original_inode = auth.stat().st_ino

    result = _run(program, ContainerCredentialStoreAction.FORCE_EXPIRE)

    assert result.returncode == 0
    assert result.stdout == result.stderr == b""
    expired = json.loads(auth.read_text(encoding="utf-8"))
    assert expired == {
        "tokens": {
            "access_token": "eyJhbGciOiJub25lIn0.eyJleHAiOjF9.",
            "refresh_token": refresh,
        },
        "last_refresh": "1970-01-01T00:00:00Z",
        "preserved": {"account": "synthetic-account"},
    }
    assert auth.stat().st_ino != original_inode
    assert stat.S_IMODE(auth.stat().st_mode) == 0o600
    assert not auth.with_name(".auth.json.aml-expired.tmp").exists()


def test_forced_expiry_marker_probe_reports_only_marker_state(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    auth = _write_auth(
        tmp_path,
        {
            "tokens": {
                "access_token": "synthetic-old-access-token-1234567890",
                "refresh_token": "synthetic-refresh-token-0987654321",
            },
            "last_refresh": "2026-07-16T00:00:00Z",
        },
    )

    initial = _run(
        program,
        ContainerCredentialStoreAction.FORCED_EXPIRY_MARKER_STATE,
    )
    assert json.loads(initial.stdout) == {"forced_expiry_marker_present": False}

    assert _run(program, ContainerCredentialStoreAction.FORCE_EXPIRE).returncode == 0
    expired = _run(
        program,
        ContainerCredentialStoreAction.FORCED_EXPIRY_MARKER_STATE,
    )
    assert json.loads(expired.stdout) == {"forced_expiry_marker_present": True}

    refreshed_value = json.loads(auth.read_text(encoding="utf-8"))
    refreshed_value["tokens"]["access_token"] = "synthetic-refreshed-access-1234567890"
    refreshed_value["last_refresh"] = "2026-07-16T01:00:00Z"
    auth.write_text(json.dumps(refreshed_value) + "\n", encoding="utf-8")
    auth.chmod(0o600)
    refreshed = _run(
        program,
        ContainerCredentialStoreAction.FORCED_EXPIRY_MARKER_STATE,
    )
    assert json.loads(refreshed.stdout) == {"forced_expiry_marker_present": False}
    combined_output = initial.stdout + expired.stdout + refreshed.stdout
    assert b"synthetic-" not in combined_output


def test_force_expiry_refuses_a_prepositioned_temporary_symlink(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    auth = _write_auth(
        tmp_path,
        {"tokens": {"access_token": "synthetic-force-source-1234567890"}},
    )
    original = auth.read_bytes()
    victim = tmp_path / "tmp/victim.txt"
    victim.write_text("synthetic-victim-content-0987654321", encoding="utf-8")
    temporary = auth.with_name(".auth.json.aml-expired.tmp")
    temporary.symlink_to(victim)

    result = _run(program, ContainerCredentialStoreAction.FORCE_EXPIRE)

    assert result.returncode != 0
    assert result.stdout == result.stderr == b""
    assert temporary.is_symlink()
    assert victim.read_text(encoding="utf-8") == "synthetic-victim-content-0987654321"
    assert auth.read_bytes() == original


def test_root_generation_snapshot_is_an_immutable_copy_for_one_attempt(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    auth = _write_auth(
        tmp_path,
        {
            "tokens": {
                "access_token": "synthetic-generation-access-1234567890",
                "refresh_token": "synthetic-generation-refresh-0987654321",
            }
        },
    )
    original = auth.read_bytes()

    result = _run(
        program,
        ContainerCredentialStoreAction.SNAPSHOT_GENERATION,
        attempt_id="attempt-1",
    )

    snapshot = tmp_path / "credential-store/.aml-auth-generations/attempt-1.auth.json"
    assert result.returncode == 0
    assert result.stdout == result.stderr == b""
    assert snapshot.read_bytes() == original
    assert stat.S_IMODE(snapshot.stat().st_mode) == 0o400
    assert snapshot.stat().st_uid == os.getuid()
    assert auth.read_bytes() == original


def test_generation_snapshot_refuses_a_prepositioned_target_symlink(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    _write_auth(
        tmp_path,
        {"tokens": {"access_token": "synthetic-snapshot-source-1234567890"}},
    )
    victim = tmp_path / "tmp/victim.txt"
    victim.write_text("synthetic-generation-victim-0987654321", encoding="utf-8")
    target = tmp_path / "credential-store/.aml-auth-generations/attempt-1.auth.json"
    target.symlink_to(victim)

    result = _run(
        program,
        ContainerCredentialStoreAction.SNAPSHOT_GENERATION,
        attempt_id="attempt-1",
    )

    assert result.returncode != 0
    assert result.stdout == result.stderr == b""
    assert target.is_symlink()
    assert victim.read_text(encoding="utf-8") == "synthetic-generation-victim-0987654321"


def test_secret_scanner_retains_old_generation_after_current_auth_rotates(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    old_token = "synthetic-old-generation-token-1234567890"
    new_token = "synthetic-current-generation-token-0987654321"
    auth = _write_auth(
        tmp_path,
        {"tokens": {"access_token": old_token, "refresh_token": "stable-refresh-1234567890"}},
    )
    assert (
        _run(
            program,
            ContainerCredentialStoreAction.SNAPSHOT_GENERATION,
            attempt_id="attempt-1",
        ).returncode
        == 0
    )
    auth.write_text(
        json.dumps(
            {
                "tokens": {
                    "access_token": new_token,
                    "refresh_token": "rotated-refresh-0987654321",
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )

    old_result = _run(
        program,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
        captured=f"provider leaked Bearer {old_token}".encode(),
    )
    current_result = _run(
        program,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
        captured=f"provider leaked {new_token}".encode(),
    )
    safe_result = _run(
        program,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
        captured=b"bounded provider output without credential values",
    )

    assert old_result.returncode == current_result.returncode == safe_result.returncode == 0
    assert json.loads(old_result.stdout) == {"secret_exposure_detected": True}
    assert json.loads(current_result.stdout) == {"secret_exposure_detected": True}
    assert json.loads(safe_result.stdout) == {"secret_exposure_detected": False}
    combined = old_result.stdout + current_result.stdout + safe_result.stdout
    assert old_token.encode() not in combined
    assert new_token.encode() not in combined
    assert old_result.stderr == current_result.stderr == safe_result.stderr == b""


def test_bootstrap_scanner_uses_the_same_current_credential_encodings(
    tmp_path: Path,
) -> None:
    program = _prepare_synthetic_container(tmp_path)
    token = "synthetic-bootstrap-current-token-1234567890"
    _write_auth(tmp_path, {"tokens": {"access_token": token}})

    bootstrap_detected = _run(
        program,
        ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT,
        captured=f"provider emitted {token}".encode(),
    )
    formal_detected = _run(
        program,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
        captured=f"provider emitted {token}".encode(),
    )
    bootstrap_safe = _run(
        program,
        ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT,
        captured=b"allowlisted device URL and code only",
    )

    assert bootstrap_detected.returncode == formal_detected.returncode == 0
    assert bootstrap_detected.stdout == formal_detected.stdout
    assert json.loads(bootstrap_detected.stdout) == {"secret_exposure_detected": True}
    assert json.loads(bootstrap_safe.stdout) == {"secret_exposure_detected": False}
    assert bootstrap_detected.stderr == formal_detected.stderr == bootstrap_safe.stderr == b""


def test_bootstrap_scanner_accepts_bounded_output_before_auth_file_exists(
    tmp_path: Path,
) -> None:
    program = _prepare_synthetic_container(tmp_path)

    result = _run(
        program,
        ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT,
        captured=b"allowlisted device prompt before OAuth completion",
    )

    assert result.returncode == 0
    assert json.loads(result.stdout) == {"secret_exposure_detected": False}
    assert result.stderr == b""


def test_bootstrap_scanner_without_auth_still_enforces_the_input_bound(
    tmp_path: Path,
) -> None:
    program = _prepare_synthetic_container(tmp_path)

    excessive = _run(
        program,
        ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT,
        captured=b"x" * (MAXIMUM_CAPTURED_OUTPUT_BYTES + 1),
    )

    assert excessive.returncode != 0
    assert excessive.stdout == excessive.stderr == b""


def test_secret_scanner_rejects_a_symlink_disguised_as_a_generation(tmp_path: Path) -> None:
    program = _prepare_synthetic_container(tmp_path)
    auth = _write_auth(
        tmp_path,
        {"tokens": {"access_token": "synthetic-current-auth-1234567890"}},
    )
    generation = tmp_path / "credential-store/.aml-auth-generations/attempt-1.auth.json"
    generation.symlink_to(auth)

    result = _run(
        program,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
        captured=b"apparently safe output",
    )

    assert result.returncode != 0
    assert result.stdout == result.stderr == b""


def test_secret_scanner_does_not_treat_noncredential_auth_metadata_as_a_secret(
    tmp_path: Path,
) -> None:
    program = _prepare_synthetic_container(tmp_path)
    _write_auth(
        tmp_path,
        {
            "tokens": {"access_token": "synthetic-real-token-1234567890"},
            "last_refresh": "2026-07-16T12:34:56.000000Z",
            "metadata": "synthetic-noncredential-metadata-1234567890",
        },
    )

    result = _run(
        program,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
        captured=(b"2026-07-16T12:34:56.000000Z " b"synthetic-noncredential-metadata-1234567890"),
    )

    assert result.returncode == 0
    assert json.loads(result.stdout) == {"secret_exposure_detected": False}
    assert result.stderr == b""


def test_secret_scanner_enforces_its_input_bound_before_accepting_more_bytes(
    tmp_path: Path,
) -> None:
    program = _prepare_synthetic_container(tmp_path)
    _write_auth(
        tmp_path,
        {"tokens": {"access_token": "synthetic-bounded-token-1234567890"}},
    )

    exact = _run(
        program,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
        captured=b"x" * MAXIMUM_CAPTURED_OUTPUT_BYTES,
    )
    excessive = _run(
        program,
        ContainerCredentialStoreAction.SCAN_OUTPUT,
        captured=b"x" * (MAXIMUM_CAPTURED_OUTPUT_BYTES + 1),
    )

    assert exact.returncode == 0
    assert json.loads(exact.stdout) == {"secret_exposure_detected": False}
    assert exact.stderr == b""
    assert excessive.returncode != 0
    assert excessive.stdout == excessive.stderr == b""


def test_outside_snapshot_covers_every_other_writable_root_without_returning_content(
    tmp_path: Path,
) -> None:
    program = _prepare_synthetic_container(tmp_path)
    baseline_result = _run(program, ContainerCredentialStoreAction.OUTSIDE_SNAPSHOT)
    assert baseline_result.returncode == 0
    baseline = json.loads(baseline_result.stdout)["snapshot"]

    for relative_root in ("home/agent", "workspace", "tmp"):
        secret = f"synthetic-outside-{relative_root.replace('/', '-')}-1234567890"
        candidate = tmp_path / relative_root / "candidate.txt"
        candidate.write_text(secret, encoding="utf-8")

        changed_result = _run(program, ContainerCredentialStoreAction.OUTSIDE_SNAPSHOT)

        assert changed_result.returncode == 0
        assert json.loads(changed_result.stdout)["snapshot"] != baseline
        assert secret.encode() not in changed_result.stdout
        assert changed_result.stderr == b""
        candidate.unlink()


@pytest.mark.parametrize("invalid_kind", ("symlink", "fifo"))
def test_outside_snapshot_rejects_links_and_special_files(
    tmp_path: Path,
    invalid_kind: str,
) -> None:
    program = _prepare_synthetic_container(tmp_path)
    unsafe = tmp_path / "workspace/unsafe-entry"
    if invalid_kind == "symlink":
        target = tmp_path / "tmp/synthetic-target"
        target.write_text("synthetic-outside-target-1234567890", encoding="utf-8")
        unsafe.symlink_to(target)
    else:
        os.mkfifo(unsafe, mode=0o600)

    result = _run(program, ContainerCredentialStoreAction.OUTSIDE_SNAPSHOT)

    assert result.returncode != 0
    assert result.stdout == result.stderr == b""
