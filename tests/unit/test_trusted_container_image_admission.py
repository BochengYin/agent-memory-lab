from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
    ContainerDependencyVersion,
    ContainerImageAdmissionError,
    ContainerImageAdmissionRequest,
    ContainerImageRole,
    ContainerToolArtifact,
    TrustedContainerImageAdmission,
    _inspect_and_admit_container_image,
    inspect_and_admit_container_image,
)

IMAGE_REFERENCE = "example.invalid/agent@sha256:" + "a" * 64
IMAGE_CONTENT_ID = "sha256:" + "b" * 64
CONTAINER_ID = "c" * 64
TOOL_REVISION = "d" * 40
TOOL_SHA256 = "e" * 64


def _cli() -> ContainerCliVersion:
    return ContainerCliVersion(
        cli_id="codex",
        executable_path=PurePosixPath("/usr/local/bin/codex"),
        version="codex-cli 0.144.1",
    )


def _dependencies() -> tuple[ContainerDependencyVersion, ...]:
    return (
        ContainerDependencyVersion("agent-memory-lab", "0.1.0"),
        ContainerDependencyVersion("PyYAML", "6.0.2"),
    )


def _tool() -> ContainerToolArtifact:
    return ContainerToolArtifact(
        executable="aiwiki-toolkit",
        container_path=PurePosixPath("/opt/agent-memory-lab/bin/aiwiki-toolkit"),
        content_sha256=TOOL_SHA256,
        version="0.1.40",
        source_revision=TOOL_REVISION,
    )


def _request(*, image_reference: str = IMAGE_REFERENCE) -> ContainerImageAdmissionRequest:
    return ContainerImageAdmissionRequest(
        image_reference=image_reference,
        expected_platform="linux/arm64",
        expected_python_version="3.11.9",
        expected_node_version="v22.17.0",
        expected_cli_versions=(_cli(),),
        expected_dependency_versions=_dependencies(),
        expected_tools=(_tool(),),
    )


def _report() -> dict[str, object]:
    return {
        "schema_version": 1,
        "python_version": "3.11.9",
        "node_version": "v22.17.0",
        "cli_versions": [
            {
                "cli_id": "codex",
                "executable_path": "/usr/local/bin/codex",
                "version": "codex-cli 0.144.1",
            }
        ],
        "dependency_versions": [
            {"name": "agent-memory-lab", "version": "0.1.0"},
            {"name": "PyYAML", "version": "6.0.2"},
        ],
        "tools": [
            {
                "executable": "aiwiki-toolkit",
                "container_path": "/opt/agent-memory-lab/bin/aiwiki-toolkit",
                "content_sha256": TOOL_SHA256,
                "version": "0.1.40",
                "source_revision": TOOL_REVISION,
            }
        ],
    }


class FakeDockerRunner:
    def __init__(
        self,
        *,
        report: dict[str, object] | None = None,
        probe_returncode: int = 0,
    ) -> None:
        self.report = copy.deepcopy(report or _report())
        self.probe_returncode = probe_returncode
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def __call__(
        self,
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(command), dict(kwargs)))
        arguments = command[1:]
        if arguments[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                f"{IMAGE_CONTENT_ID}\tlinux\tarm64\n",
                "",
            )
        if arguments and arguments[0] == "create":
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[:2] == ["start", "--attach"]:
            return subprocess.CompletedProcess(
                command,
                self.probe_returncode,
                json.dumps(self.report, sort_keys=True) + "\n",
                "" if self.probe_returncode == 0 else "probe failed",
            )
        if arguments[:2] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments and arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)


def _admit(
    tmp_path: Path,
    runner: FakeDockerRunner,
    *,
    request: ContainerImageAdmissionRequest | None = None,
) -> TrustedContainerImageAdmission:
    return _inspect_and_admit_container_image(
        request or _request(),
        docker_client_root=tmp_path / "docker-client",
        command_runner=runner,
        container_identity_factory=lambda: ("image-admission-contract", "owner-contract"),
    )


def test_restricted_inspector_returns_one_opaque_image_bound_token(tmp_path: Path) -> None:
    runner = FakeDockerRunner()
    admission = _admit(tmp_path, runner)

    assert isinstance(admission, TrustedContainerImageAdmission)
    assert admission.image_reference == IMAGE_REFERENCE
    assert admission.image_content_id == IMAGE_CONTENT_ID
    assert admission.platform == "linux/arm64"
    assert admission.python_version == "3.11.9"
    assert admission.node_version == "v22.17.0"
    assert admission.cli_versions == (_cli(),)
    assert admission.dependency_versions == _dependencies()
    assert len(admission.verified_tool_artifacts) == 1
    artifact = admission.verified_tool_artifacts[0]
    assert artifact.executable == "aiwiki-toolkit"
    assert artifact.container_path == PurePosixPath("/opt/agent-memory-lab/bin/aiwiki-toolkit")
    assert artifact.content_sha256 == TOOL_SHA256
    assert artifact.version == "0.1.40"
    assert artifact.source_revision == TOOL_REVISION
    create_command = next(command for command, _ in runner.calls if command[1] == "create")
    entrypoint_index = create_command.index("--entrypoint=/usr/local/bin/python")
    assert create_command[entrypoint_index + 1] == IMAGE_REFERENCE


def test_image_admission_token_cannot_be_constructed_without_inspection() -> None:
    with pytest.raises(TypeError, match="inspect_and_admit_container_image"):
        TrustedContainerImageAdmission(
            image_reference=IMAGE_REFERENCE,
            image_content_id=IMAGE_CONTENT_ID,
            platform="linux/arm64",
            python_version="3.11.9",
            node_version="v22.17.0",
            cli_versions=(_cli(),),
            dependency_versions=_dependencies(),
            verified_tool_artifacts=(),
        )


def test_image_admission_token_rejects_evidence_changed_after_inspection(
    tmp_path: Path,
) -> None:
    admission = _admit(tmp_path, FakeDockerRunner())

    with pytest.raises(TypeError, match="inspect_and_admit_container_image"):
        replace(admission, image_content_id="sha256:" + "f" * 64)


def test_agent_admission_rejects_a_missing_node_declaration() -> None:
    with pytest.raises(ValueError, match="Agent image admission requires"):
        replace(
            _request(),
            expected_node_version=None,
        )


def test_evaluator_admission_proves_node_is_explicitly_not_installed(
    tmp_path: Path,
) -> None:
    report = _report()
    report["node_version"] = None
    request = replace(
        _request(),
        expected_node_version=None,
        image_role=ContainerImageRole.EVALUATOR,
    )

    admission = _admit(
        tmp_path,
        FakeDockerRunner(report=report),
        request=request,
    )

    assert admission.node_version is None


@pytest.mark.parametrize(
    ("expected_node_version", "observed_node_version"),
    ((None, "v22.17.0"), ("v22.17.0", None)),
)
def test_node_presence_must_match_the_explicit_evaluator_declaration(
    tmp_path: Path,
    expected_node_version: str | None,
    observed_node_version: str | None,
) -> None:
    report = _report()
    report["node_version"] = observed_node_version
    request = replace(
        _request(),
        expected_node_version=expected_node_version,
        image_role=ContainerImageRole.EVALUATOR,
    )

    with pytest.raises(ContainerImageAdmissionError, match="Node version"):
        _admit(
            tmp_path,
            FakeDockerRunner(report=report),
            request=request,
        )


def test_probe_checks_that_declared_node_absence_is_real() -> None:
    from agent_memory_lab.execution import container_image_admission

    assert 'shutil.which("node", path=SAFE_ENV["PATH"])' in (
        container_image_admission._IMAGE_PROBE_SCRIPT
    )


def test_public_admission_entrypoint_does_not_accept_a_forged_evidence_runner(
    tmp_path: Path,
) -> None:
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        inspect_and_admit_container_image(
            _request(),
            docker_client_root=tmp_path / "docker-client",
            command_runner=FakeDockerRunner(),  # type: ignore[call-arg]
        )


def test_inspector_uses_only_local_digest_image_and_credential_free_sandbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", "/host/home-must-not-be-used")
    monkeypatch.setenv("DOCKER_CONFIG", "/host/docker-config-must-not-be-used")
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote-daemon-must-not-be-used:2376")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-secret-must-not-be-forwarded")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-secret-must-not-be-forwarded")
    runner = FakeDockerRunner()

    _admit(tmp_path, runner)

    commands = [call[0] for call in runner.calls]
    assert commands[0] == [
        "docker",
        "image",
        "inspect",
        "--format",
        "{{.Id}}\t{{.Os}}\t{{.Architecture}}",
        IMAGE_REFERENCE,
    ]
    create = commands[1]
    assert create[:2] == ["docker", "create"]
    for required in (
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--platform=linux/arm64",
    ):
        assert required in create
    assert "--mount" not in create
    assert "--volume" not in create
    assert "-v" not in create
    assert IMAGE_REFERENCE in create
    assert commands[2] == ["docker", "start", "--attach", CONTAINER_ID]
    assert commands[3] == ["docker", "rm", "--force", CONTAINER_ID]
    assert commands[4][-1] == f"id={CONTAINER_ID}"

    expected_environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "docker-client/home"),
        "DOCKER_CONFIG": str(tmp_path / "docker-client/docker-config"),
    }
    assert all(call[1]["env"] == expected_environment for call in runner.calls)
    assert stat.S_IMODE((tmp_path / "docker-client/home").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "docker-client/docker-config").stat().st_mode) == 0o700


@pytest.mark.parametrize(
    "image_reference",
    (
        "example.invalid/agent:mutable",
        "example.invalid/agent\x00@sha256:" + "a" * 64,
    ),
)
def test_unsafe_or_mutable_image_reference_is_rejected_without_calling_docker(
    tmp_path: Path,
    image_reference: str,
) -> None:
    runner = FakeDockerRunner()

    with pytest.raises(ContainerImageAdmissionError, match="digest-pinned"):
        _admit(
            tmp_path,
            runner,
            request=_request(image_reference=image_reference),
        )

    assert runner.calls == []


def test_initial_docker_timeout_is_a_typed_admission_failure(tmp_path: Path) -> None:
    def timed_out_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        del kwargs
        raise subprocess.TimeoutExpired(command, 30)

    with pytest.raises(ContainerImageAdmissionError, match="deadline"):
        _inspect_and_admit_container_image(
            _request(),
            docker_client_root=tmp_path / "docker-client",
            command_runner=timed_out_runner,
            container_identity_factory=lambda: (
                "image-admission-contract",
                "owner-contract",
            ),
        )


def test_ambiguous_create_waits_for_late_container_then_removes_owned_probe(
    tmp_path: Path,
) -> None:
    now = 0.0
    inspect_attempts = 0
    calls: list[list[str]] = []

    def runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal inspect_attempts
        del kwargs
        calls.append(list(command))
        arguments = command[1:]
        if arguments[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                f"{IMAGE_CONTENT_ID}\tlinux\tarm64\n",
                "",
            )
        if arguments and arguments[0] == "create":
            raise subprocess.TimeoutExpired(command, 30)
        if arguments[:2] == ["container", "inspect"]:
            inspect_attempts += 1
            if inspect_attempts == 1:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    "",
                    "Error: No such container",
                )
            inspected = [
                {
                    "Id": CONTAINER_ID,
                    "Name": "/image-admission-contract",
                    "Image": IMAGE_CONTENT_ID,
                    "Config": {
                        "Labels": {"agent-memory-lab.image-admission-owner": "owner-contract"}
                    },
                }
            ]
            return subprocess.CompletedProcess(command, 0, json.dumps(inspected), "")
        if arguments[:2] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID, "")
        if arguments and arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    def clock() -> float:
        return now

    def advance_past_reconciliation_window(seconds: float) -> None:
        nonlocal now
        del seconds
        now = 31.0

    with pytest.raises(ContainerImageAdmissionError, match="deadline"):
        _inspect_and_admit_container_image(
            _request(),
            docker_client_root=tmp_path / "docker-client",
            command_runner=runner,
            container_identity_factory=lambda: (
                "image-admission-contract",
                "owner-contract",
            ),
            monotonic_clock=clock,
            sleeper=advance_past_reconciliation_window,
            ambiguous_create_reconciliation_seconds=30.0,
        )

    assert inspect_attempts == 2
    assert ["docker", "rm", "--force", CONTAINER_ID] in calls
    assert calls[-1][-1] == f"id={CONTAINER_ID}"


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda report: report.__setitem__("python_version", "3.12.0"), "Python"),
        (lambda report: report.__setitem__("node_version", "v23.0.0"), "Node"),
        (
            lambda report: report["cli_versions"][0].__setitem__("version", "wrong"),
            "CLI",
        ),
        (
            lambda report: report["dependency_versions"][0].__setitem__("version", "wrong"),
            "dependency",
        ),
        (
            lambda report: report["tools"][0].__setitem__("container_path", "/wrong/path"),
            "tool",
        ),
        (
            lambda report: report["tools"][0].__setitem__("content_sha256", "f" * 64),
            "tool",
        ),
        (
            lambda report: report["tools"][0].__setitem__("version", "wrong"),
            "tool",
        ),
        (
            lambda report: report["tools"][0].__setitem__("source_revision", "f" * 40),
            "tool",
        ),
    ],
)
def test_any_runtime_or_tool_mismatch_rejects_token_and_still_cleans_container(
    tmp_path: Path,
    mutation,
    message: str,
) -> None:
    report = _report()
    mutation(report)
    runner = FakeDockerRunner(report=report)

    with pytest.raises(ContainerImageAdmissionError, match=message):
        _admit(tmp_path, runner)

    commands = [call[0] for call in runner.calls]
    assert ["docker", "rm", "--force", CONTAINER_ID] in commands
    assert any(command[1] == "ps" for command in commands)


def test_probe_failure_is_typed_and_container_absence_is_still_proven(tmp_path: Path) -> None:
    runner = FakeDockerRunner(probe_returncode=17)

    with pytest.raises(ContainerImageAdmissionError, match="probe failed"):
        _admit(tmp_path, runner)

    assert ["docker", "rm", "--force", CONTAINER_ID] in [call[0] for call in runner.calls]
    assert runner.calls[-1][0][1] == "ps"
