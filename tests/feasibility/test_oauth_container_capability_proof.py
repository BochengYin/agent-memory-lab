from __future__ import annotations

import json
import subprocess

import pytest

from tools.feasibility_checks.oauth_container_capability_proof.check import (
    OAuthContainerCapabilityProofFailed,
    build_capability_proof_container_arguments,
    run_oauth_container_capability_proof,
)

IMAGE_CONTENT_ID = "sha256:" + "a" * 64


def _option_values(arguments: tuple[str, ...], name: str) -> tuple[str, ...]:
    return tuple(
        arguments[index + 1] for index, value in enumerate(arguments[:-1]) if value == name
    )


def test_capability_proof_container_has_the_exact_approved_security_surface() -> None:
    arguments = build_capability_proof_container_arguments(
        container_name="aml-oauth-capability-proof-contract",
        image_content_id=IMAGE_CONTENT_ID,
    )

    assert arguments[:6] == (
        "create",
        "--name",
        "aml-oauth-capability-proof-contract",
        "--label",
        ("agent-memory-lab.feasibility-oauth-capability-proof=aml-oauth-capability-proof-contract"),
        "--pull",
    )
    assert arguments[6] == "never"
    assert _option_values(arguments, "--network") == ("none",)
    assert _option_values(arguments, "--user") == ("10001:10001",)
    assert _option_values(arguments, "--cap-drop") == ("ALL",)
    assert _option_values(arguments, "--cap-add") == (
        "CHOWN",
        "DAC_READ_SEARCH",
        "KILL",
        "SETGID",
        "SETUID",
    )
    assert _option_values(arguments, "--security-opt") == ("no-new-privileges",)
    assert "--read-only" in arguments
    assert "--privileged" not in arguments
    assert "--mount" not in arguments
    assert not any("type=bind" in value for value in arguments)
    assert IMAGE_CONTENT_ID in arguments


class _PassingDocker:
    executable = "docker"

    def __init__(
        self,
        *,
        inspection_mutation: str | None = None,
        provider_permitted: int = 0,
        security_options: tuple[str, ...] = ("no-new-privileges",),
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.created_arguments: tuple[str, ...] | None = None
        self.inspection_mutation = inspection_mutation
        self.removed = False
        self.provider_permitted = provider_permitted
        self.security_options = security_options

    def create_container(self, *arguments: str) -> str:
        self.created_arguments = tuple(arguments)
        return "1" * 64

    def run(
        self,
        *arguments: str,
        check: bool = True,
        timeout_seconds: float = 15.0,
    ) -> subprocess.CompletedProcess[str]:
        del check, timeout_seconds
        call = tuple(arguments)
        self.calls.append(call)
        if call[:1] == ("start",):
            return subprocess.CompletedProcess(call, 0, "1" * 64 + "\n", "")
        if call[:3] == ("container", "inspect", "--format"):
            inspection = [
                {
                    "HostConfig": {
                        "Binds": None,
                        "CapAdd": [
                            "CAP_CHOWN",
                            "CAP_DAC_READ_SEARCH",
                            "CAP_KILL",
                            "CAP_SETGID",
                            "CAP_SETUID",
                        ],
                        "CapDrop": ["ALL"],
                        "NetworkMode": "none",
                        "Privileged": False,
                        "ReadonlyRootfs": True,
                        "SecurityOpt": list(self.security_options),
                    },
                    "Mounts": [],
                }
            ]
            host = inspection[0]["HostConfig"]
            if self.inspection_mutation == "network":
                host["NetworkMode"] = "bridge"
            elif self.inspection_mutation == "read-write-root":
                host["ReadonlyRootfs"] = False
            elif self.inspection_mutation == "privileged":
                host["Privileged"] = True
            elif self.inspection_mutation == "security-option":
                host["SecurityOpt"].append("seccomp=unconfined")
            elif self.inspection_mutation == "security-option-duplicate":
                host["SecurityOpt"].append(host["SecurityOpt"][0])
            elif self.inspection_mutation == "security-option-false":
                host["SecurityOpt"] = ["no-new-privileges:false"]
            elif self.inspection_mutation == "security-option-other":
                host["SecurityOpt"] = ["seccomp=unconfined"]
            elif self.inspection_mutation == "cap-drop":
                host["CapDrop"] = ["ALL", "NET_RAW"]
            elif self.inspection_mutation == "cap-add-extra":
                host["CapAdd"].append("CAP_FOWNER")
            elif self.inspection_mutation == "cap-add-missing":
                host["CapAdd"].remove("CAP_KILL")
            elif self.inspection_mutation == "cap-add-duplicate":
                host["CapAdd"].append("CAP_CHOWN")
            elif self.inspection_mutation == "cap-add-lowercase":
                host["CapAdd"][0] = "cap_chown"
            elif self.inspection_mutation == "cap-add-reordered":
                host["CapAdd"][0], host["CapAdd"][1] = (
                    host["CapAdd"][1],
                    host["CapAdd"][0],
                )
            elif self.inspection_mutation == "host-bind":
                host["Binds"] = ["/host:/credential-store:rw"]
            elif self.inspection_mutation == "runtime-bind":
                inspection[0]["Mounts"] = [
                    {
                        "Destination": "/credential-store",
                        "Source": "/host",
                        "Type": "bind",
                    }
                ]
            if call[3] == "{{json .HostConfig}}":
                payload = host
            elif call[3] == "{{json .Mounts}}":
                payload = inspection[0]["Mounts"]
            else:
                raise AssertionError(f"unexpected inspect projection: {call!r}")
            return subprocess.CompletedProcess(
                call,
                0,
                json.dumps(payload, separators=(",", ":"), sort_keys=True),
                "",
            )
        if call[:3] == ("exec", "--user", "0:0") and any(
            "/proc/1/status" in argument for argument in call
        ):
            return subprocess.CompletedProcess(
                call,
                0,
                json.dumps(
                    {
                        "agent": {
                            "effective": 0,
                            "gid": 10001,
                            "permitted": 0,
                            "uid": 10001,
                        },
                        "root": {
                            "bounding": 229,
                            "effective": 229,
                            "gid": 0,
                            "permitted": 229,
                            "uid": 0,
                        },
                    },
                    separators=(",", ":"),
                    sort_keys=True,
                ),
                "",
            )
        if call[:3] == ("exec", "--user", "0:0"):
            return subprocess.CompletedProcess(call, 0, "", "")
        if call[:3] == ("exec", "--user", "10001:10001"):
            return subprocess.CompletedProcess(
                call,
                0,
                (
                    '{"effective":0,"gid":10001,'
                    f'"permitted":{self.provider_permitted},"uid":10001}}'
                ),
                "",
            )
        raise AssertionError(f"unexpected Docker call: {call!r}")

    def force_remove_container(self, container_id, *, fallback_identity=None) -> bool:
        assert container_id == "1" * 64
        assert fallback_identity is not None
        self.removed = True
        return True


@pytest.mark.parametrize(
    "security_option",
    ("no-new-privileges", "no-new-privileges:true"),
)
def test_runtime_proof_accepts_only_the_exact_live_capability_observations(
    security_option: str,
) -> None:
    docker = _PassingDocker(security_options=(security_option,))

    evidence = run_oauth_container_capability_proof(
        docker=docker,
        container_name="aml-oauth-capability-proof-contract",
        image_content_id=IMAGE_CONTENT_ID,
    )

    assert evidence.to_payload() == {
        "agent_effective_capabilities_empty": True,
        "agent_permitted_capabilities_empty": True,
        "agent_uid": 10001,
        "container_removed": True,
        "host_config_cap_add_exact": True,
        "host_config_cap_drop_all": True,
        "host_config_no_bind_mounts": True,
        "host_config_no_new_privileges": True,
        "host_config_non_privileged": True,
        "host_config_readonly_rootfs": True,
        "inspect_runtime_no_bind_mounts": True,
        "network_disabled": True,
        "prepare_store_completed": True,
        "provider_effective_capabilities_empty": True,
        "provider_permitted_capabilities_empty": True,
        "provider_uid": 10001,
        "root_bounding_capabilities_exact": True,
        "root_effective_capabilities_exact": True,
        "root_permitted_capabilities_exact": True,
        "root_capabilities": [
            "CHOWN",
            "DAC_READ_SEARCH",
            "KILL",
            "SETGID",
            "SETUID",
        ],
        "root_uid": 0,
        "schema_version": "agent-memory-lab.oauth-container-capability-proof/v2",
        "status": "PASS",
    }
    assert docker.removed is True
    root_exec_calls = tuple(call for call in docker.calls if call[:3] == ("exec", "--user", "0:0"))
    assert len(root_exec_calls) == 1
    assert any("os.chmod(provider_root, 0o700)" in argument for argument in root_exec_calls[0])


def test_runtime_proof_fails_closed_and_cleans_up_when_provider_role_has_capability() -> None:
    docker = _PassingDocker(provider_permitted=1)

    with pytest.raises(
        OAuthContainerCapabilityProofFailed,
        match="provider-role process retained permitted or effective capabilities",
    ):
        run_oauth_container_capability_proof(
            docker=docker,
            container_name="aml-oauth-capability-proof-contract",
            image_content_id=IMAGE_CONTENT_ID,
        )

    assert docker.removed is True


@pytest.mark.parametrize(
    "inspection_mutation",
    (
        "network",
        "read-write-root",
        "privileged",
        "security-option",
        "security-option-duplicate",
        "security-option-false",
        "security-option-other",
        "cap-drop",
        "cap-add-extra",
        "cap-add-missing",
        "cap-add-duplicate",
        "cap-add-lowercase",
        "cap-add-reordered",
        "host-bind",
        "runtime-bind",
    ),
)
def test_runtime_proof_rejects_nonexact_authoritative_container_inspection(
    inspection_mutation: str,
) -> None:
    docker = _PassingDocker(inspection_mutation=inspection_mutation)

    with pytest.raises(
        OAuthContainerCapabilityProofFailed,
        match="authoritative container security inspection was not exact",
    ):
        run_oauth_container_capability_proof(
            docker=docker,
            container_name="aml-oauth-capability-proof-contract",
            image_content_id=IMAGE_CONTENT_ID,
        )

    assert docker.removed is True


class _AmbiguousCreateDocker(_PassingDocker):
    def create_container(self, *arguments: str) -> str:
        self.created_arguments = tuple(arguments)
        raise subprocess.TimeoutExpired(("docker", *arguments), timeout=15)

    def force_remove_container(self, container_id, *, fallback_identity=None) -> bool:
        assert container_id is None
        assert fallback_identity is not None
        self.removed = True
        return True


def test_runtime_proof_reconciles_cleanup_after_an_ambiguous_create() -> None:
    docker = _AmbiguousCreateDocker()

    with pytest.raises(subprocess.TimeoutExpired):
        run_oauth_container_capability_proof(
            docker=docker,
            container_name="aml-oauth-capability-proof-contract",
            image_content_id=IMAGE_CONTENT_ID,
        )

    assert docker.removed is True
