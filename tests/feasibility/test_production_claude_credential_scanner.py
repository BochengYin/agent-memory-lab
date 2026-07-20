from __future__ import annotations

import base64
import json
import struct
import subprocess
import uuid
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
)
from agent_memory_lab.authentication.official_oauth import (
    DockerOfficialOAuthRequest,
    OfficialOAuthBootstrapOperation,
)
from agent_memory_lab.cli.production_runtime import (
    build_production_official_oauth_materialization_contract,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    _CREDENTIAL_SCANNER_SCRIPT,
    build_credential_scan_docker_arguments,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.production_runtime_image.constants import DEFAULT_IMAGE_TAG

_OFFICIAL_SCANNER_ENVIRONMENT = (
    ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
    ("CLAUDE_CONFIG_DIR", "/credential-store/.claude"),
    ("CLAUDE_SECURESTORAGE_CONFIG_DIR", "/credential-store/.claude"),
    ("DISABLE_AUTOUPDATER", "1"),
    ("HTTPS_PROXY", "http://oauth:8082"),
    ("HTTP_PROXY", "http://oauth:8082"),
)
_REUSABLE_SCANNER_ENVIRONMENT = (
    ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
    ("CLAUDE_CONFIG_DIR", "/home/agent/.claude"),
    ("CLAUDE_SECURESTORAGE_CONFIG_DIR", "/credential-store/.claude"),
    ("DISABLE_AUTOUPDATER", "1"),
    ("HTTPS_PROXY", "http://oauth:8082"),
    ("HTTP_PROXY", "http://oauth:8082"),
)
_SCOPES = (
    "org:create_api_key",
    "user:file_upload",
    "user:inference",
    "user:mcp_servers",
    "user:profile",
    "user:sessions:claude_code",
)
_CONTAINER_WRAPPER = r"""
import base64
import json
import os
import sys

credential = base64.b64decode(sys.argv[1], validate=True)
scanner = base64.b64decode(sys.argv[2], validate=True).decode("ascii")
os.mkdir("/credential-store/.claude", 0o700)
descriptor = os.open(
    "/credential-store/.claude/.credentials.json",
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
    0o600,
)
try:
    os.fchmod(descriptor, 0o600)
    os.fchown(descriptor, 10001, 10001)
    os.write(descriptor, credential)
    os.fsync(descriptor)
finally:
    os.close(descriptor)
directory = os.open(
    "/credential-store/.claude",
    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
)
try:
    os.fsync(directory)
finally:
    os.close(directory)
os.chown("/credential-store/.claude", 10001, 10001)
os.setgroups([])
os.setgid(10001)
os.setuid(10001)
sys.argv = [
    "credential-scanner",
    "claude_code",
    "/credential-store/.claude/.credentials.json",
    sys.argv[3],
    sys.argv[4],
]
exec(compile(scanner, "<production-credential-scanner>", "exec"))
""".strip()


def _credential_document() -> dict[str, object]:
    return {
        "claudeAiOauth": {
            "accessToken": "synthetic-access-token-required",
            "expiresAt": 4_102_444_800_000,
            "refreshToken": "synthetic-refresh-token-required",
            "scopes": list(_SCOPES),
        }
    }


def _run_scanner(
    tmp_path: Path,
    document: dict[str, object],
    *,
    environment: tuple[tuple[str, str], ...] = _REUSABLE_SCANNER_ENVIRONMENT,
) -> tuple[int, bytes, bytes]:
    docker = IsolatedDockerClient(tmp_path / "docker")
    try:
        image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (OSError, RuntimeError):
        pytest.skip("local production image fixture is unavailable")
    if image is None:
        pytest.skip("local production image fixture is unavailable")
    name = f"aml-production-claude-scanner-{uuid.uuid4().hex[:16]}"
    try:
        completed = subprocess.run(
            [
                docker.executable,
                "run",
                "--rm",
                "--name",
                name,
                "--pull",
                "never",
                "--read-only",
                "--network",
                "none",
                "--user",
                "0:0",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CHOWN",
                "--cap-add",
                "SETGID",
                "--cap-add",
                "SETUID",
                "--security-opt",
                "no-new-privileges",
                "--tmpfs",
                "/credential-store:rw,nosuid,nodev,noexec,mode=0711,size=8m",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=8m",
                "--log-driver",
                "none",
                image.content_id,
                "python3",
                "-I",
                "-c",
                _CONTAINER_WRAPPER,
                base64.b64encode(
                    json.dumps(
                        document,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).decode("ascii"),
                base64.b64encode(_CREDENTIAL_SCANNER_SCRIPT.encode("ascii")).decode("ascii"),
                json.dumps(environment, separators=(",", ":")),
                json.dumps(_SCOPES, separators=(",", ":")),
            ],
            check=False,
            capture_output=True,
            env=docker.subprocess_environment(),
            timeout=20.0,
        )
        return (
            completed.returncode,
            completed.stdout,
            completed.stderr,
        )
    finally:
        docker.run("container", "rm", "--force", name, check=False)


def _secret_wire_values(serialized: bytes) -> tuple[bytes, ...]:
    header = b"AML-OAUTH-SECRETS-V1\x00"
    assert serialized.startswith(header)
    offset = len(header)
    count = struct.unpack_from(">H", serialized, offset)[0]
    offset += 2
    values: list[bytes] = []
    for _index in range(count):
        length = struct.unpack_from(">I", serialized, offset)[0]
        offset += 4
        values.append(serialized[offset : offset + length])
        offset += length
    assert offset == len(serialized)
    return tuple(values)


@pytest.mark.parametrize(
    "environment",
    (_OFFICIAL_SCANNER_ENVIRONMENT, _REUSABLE_SCANNER_ENVIRONMENT),
)
def test_production_claude_scanner_accepts_each_exact_source_profile(
    tmp_path: Path,
    environment: tuple[tuple[str, str], ...],
) -> None:
    returncode, stdout, stderr = _run_scanner(
        tmp_path,
        _credential_document(),
        environment=environment,
    )

    assert returncode == 0
    assert stderr == b""
    assert _secret_wire_values(stdout) == (
        b"synthetic-access-token-required",
        b"synthetic-refresh-token-required",
    )


def test_production_claude_scanner_accepts_real_official_request_builder_environment(
    tmp_path: Path,
) -> None:
    identity = CodingTaskGatewayIdentity(
        identity_id="claude-scanner-composed-gateway",
        coding_task_id="claude-scanner-composed-task",
        provider=AgentProvider.CLAUDE_CODE,
    )
    request = DockerOfficialOAuthRequest.for_contract(
        contract=build_production_official_oauth_materialization_contract(
            AgentProvider.CLAUDE_CODE
        ),
        target=ContainerCredentialStoreTarget(
            agent_container_id="a" * 64,
            gateway_identity=identity,
        ),
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=300.0,
    )
    arguments = build_credential_scan_docker_arguments(
        docker_executable=PurePosixPath("/usr/local/bin/docker"),
        request=request,
    )
    environment = tuple(tuple(pair) for pair in json.loads(arguments[-2]))

    assert environment == _OFFICIAL_SCANNER_ENVIRONMENT
    returncode, stdout, stderr = _run_scanner(
        tmp_path,
        _credential_document(),
        environment=environment,
    )

    assert returncode == 0
    assert stderr == b""
    assert _secret_wire_values(stdout) == (
        b"synthetic-access-token-required",
        b"synthetic-refresh-token-required",
    )


def test_production_claude_scanner_rejects_mixed_source_profile(
    tmp_path: Path,
) -> None:
    mixed_environment = tuple(
        (
            name,
            "/home/agent/.claude" if name == "CLAUDE_SECURESTORAGE_CONFIG_DIR" else value,
        )
        for name, value in _REUSABLE_SCANNER_ENVIRONMENT
    )

    returncode, stdout, stderr = _run_scanner(
        tmp_path,
        _credential_document(),
        environment=mixed_environment,
    )

    assert returncode == 70
    assert stdout == b""
    assert stderr == b""


def test_production_claude_scanner_accepts_absent_optional_and_opaque_unknown_fields(
    tmp_path: Path,
) -> None:
    document = _credential_document()
    document["opaqueTopLevel"] = {"nested": ["synthetic-unknown-leaf", 7, True, None]}
    oauth = document["claudeAiOauth"]
    assert isinstance(oauth, dict)
    oauth["opaqueProviderField"] = {"leaf": "synthetic-provider-leaf"}

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 0
    assert stderr == b""
    assert set(_secret_wire_values(stdout)) == {
        b"synthetic-access-token-required",
        b"synthetic-refresh-token-required",
        b"synthetic-unknown-leaf",
        b"synthetic-provider-leaf",
    }


def test_production_claude_scanner_accepts_provider_observed_nonempty_scopes(
    tmp_path: Path,
) -> None:
    document = _credential_document()
    oauth = document["claudeAiOauth"]
    assert isinstance(oauth, dict)
    oauth["scopes"] = ["user:inference"]

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 0
    assert stderr == b""
    assert set(_secret_wire_values(stdout)) == {
        b"synthetic-access-token-required",
        b"synthetic-refresh-token-required",
    }


def test_production_claude_scanner_validates_optional_metadata_without_classifying_it_as_secret(
    tmp_path: Path,
) -> None:
    document = _credential_document()
    oauth = document["claudeAiOauth"]
    assert isinstance(oauth, dict)
    oauth.update(
        {
            "clientId": "synthetic-client-id",
            "rateLimitTier": "synthetic-rate-tier",
            "subscriptionType": "synthetic-subscription-type",
        }
    )

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 0
    assert stderr == b""
    assert set(_secret_wire_values(stdout)) == {
        b"synthetic-access-token-required",
        b"synthetic-refresh-token-required",
    }
    assert b"accessToken" not in stdout
    assert b"refreshToken" not in stdout
    assert b"subscriptionType" not in stdout
    assert b"clientId" not in stdout


def test_production_claude_scanner_accepts_null_optional_metadata_as_absent(
    tmp_path: Path,
) -> None:
    document = _credential_document()
    oauth = document["claudeAiOauth"]
    assert isinstance(oauth, dict)
    oauth.update(
        {
            "clientId": None,
            "rateLimitTier": None,
            "subscriptionType": None,
        }
    )

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 0
    assert stderr == b""
    assert set(_secret_wire_values(stdout)) == {
        b"synthetic-access-token-required",
        b"synthetic-refresh-token-required",
    }


@pytest.mark.parametrize(
    "optional_value",
    (
        "",
        False,
        7,
        [],
        {},
        "non-ascii-元数据",
        "nul-\x00-metadata",
        "x" * (16 * 1024 + 1),
    ),
)
def test_production_claude_scanner_rejects_invalid_optional_metadata(
    tmp_path: Path,
    optional_value: object,
) -> None:
    document = _credential_document()
    oauth = document["claudeAiOauth"]
    assert isinstance(oauth, dict)
    oauth["subscriptionType"] = optional_value

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 74
    assert stdout == b""
    assert stderr == b""


def test_production_claude_scanner_registers_unicode_unknown_leaf_as_utf8_secret(
    tmp_path: Path,
) -> None:
    document = _credential_document()
    document["opaqueTopLevel"] = {"label": "合成未知元数据"}

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 0
    assert stderr == b""
    assert set(_secret_wire_values(stdout)) == {
        b"synthetic-access-token-required",
        b"synthetic-refresh-token-required",
        "合成未知元数据".encode(),
    }
    assert b"opaqueTopLevel" not in stdout
    assert b"label" not in stdout


@pytest.mark.parametrize(
    "field,value",
    (
        ("accessToken", ""),
        ("accessToken", 7),
        ("refreshToken", ""),
        ("expiresAt", 0),
        ("expiresAt", True),
        ("scopes", []),
        ("scopes", ["user:inference", 7]),
    ),
)
def test_production_claude_scanner_rejects_invalid_required_fields_without_output(
    tmp_path: Path,
    field: str,
    value: object,
) -> None:
    document = _credential_document()
    oauth = document["claudeAiOauth"]
    assert isinstance(oauth, dict)
    oauth[field] = value

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 74
    assert stdout == b""
    assert stderr == b""


@pytest.mark.parametrize(
    "field",
    ("accessToken", "refreshToken", "expiresAt", "scopes"),
)
def test_production_claude_scanner_rejects_missing_required_fields_without_output(
    tmp_path: Path,
    field: str,
) -> None:
    document = _credential_document()
    oauth = document["claudeAiOauth"]
    assert isinstance(oauth, dict)
    del oauth[field]

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 74
    assert stdout == b""
    assert stderr == b""


def test_production_claude_scanner_accepts_exact_secret_value_bound(
    tmp_path: Path,
) -> None:
    document = _credential_document()
    document["opaqueTopLevel"] = [f"synthetic-unknown-{index}" for index in range(6)]

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 0
    assert stderr == b""
    assert len(_secret_wire_values(stdout)) == 8


def test_production_claude_scanner_fails_closed_when_unknown_strings_exceed_wire_bound(
    tmp_path: Path,
) -> None:
    document = _credential_document()
    document["opaqueTopLevel"] = [f"synthetic-unknown-{index}" for index in range(7)]

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == 74
    assert stdout == b""
    assert stderr == b""


@pytest.mark.parametrize(
    ("unknown_value", "expected_returncode"),
    (
        (255 * [1], 0),
        (256 * [1], 74),
    ),
)
def test_production_claude_scanner_enforces_unknown_value_count_bound(
    tmp_path: Path,
    unknown_value: list[int],
    expected_returncode: int,
) -> None:
    document = _credential_document()
    document["opaqueTopLevel"] = unknown_value

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == expected_returncode
    assert stderr == b""
    if expected_returncode == 0:
        assert len(_secret_wire_values(stdout)) == 2
    else:
        assert stdout == b""


@pytest.mark.parametrize(
    ("nesting_depth", "expected_returncode"),
    (
        (8, 0),
        (9, 74),
    ),
)
def test_production_claude_scanner_enforces_unknown_depth_bound(
    tmp_path: Path,
    nesting_depth: int,
    expected_returncode: int,
) -> None:
    unknown_value: object = 1
    for _index in range(nesting_depth):
        unknown_value = [unknown_value]
    document = _credential_document()
    document["opaqueTopLevel"] = unknown_value

    returncode, stdout, stderr = _run_scanner(tmp_path, document)

    assert returncode == expected_returncode
    assert stderr == b""
    if expected_returncode == 0:
        assert len(_secret_wire_values(stdout)) == 2
    else:
        assert stdout == b""


def test_scanner_fixture_uses_only_claude_and_no_host_credential_source() -> None:
    assert AgentProvider.CLAUDE_CODE.value == "claude_code"
    assert "/Users/" not in _CONTAINER_WRAPPER
    assert "docker.sock" not in _CONTAINER_WRAPPER
