from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from agent_memory_lab.cli import production_runtime, production_runtime_lock
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256,
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT,
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
    DOCKER_28_5_2_DEFAULT_SECCOMP_SOURCE_SHA256,
    CodexWorkspaceWriteSeccompError,
    codex_workspace_write_seccomp_security_opt,
    staged_codex_workspace_write_seccomp_security_opt,
)
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    RuntimeContractPin,
)

EXPECTED_PROFILE_SHA256 = "fd92c7b02d40c3a0d813df4ec69e4142cd411692050377f052ce84192a830b50"


def test_packaged_profile_is_hash_pinned_before_use() -> None:
    security_opt = codex_workspace_write_seccomp_security_opt()

    assert security_opt.startswith("seccomp=/")
    assert security_opt != "seccomp=unconfined"
    profile_path = Path(security_opt.removeprefix("seccomp="))
    assert hashlib.sha256(profile_path.read_bytes()).hexdigest() == EXPECTED_PROFILE_SHA256
    assert CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256 == EXPECTED_PROFILE_SHA256


def test_profile_path_must_name_a_regular_non_symlink_file(tmp_path: Path) -> None:
    packaged_path = Path(codex_workspace_write_seccomp_security_opt().removeprefix("seccomp="))
    symlink_path = tmp_path / "profile.json"
    symlink_path.symlink_to(packaged_path)

    with pytest.raises(
        CodexWorkspaceWriteSeccompError,
        match="regular non-symlink",
    ):
        codex_workspace_write_seccomp_security_opt(symlink_path)


def test_staged_profile_uses_verified_private_bytes_until_context_exit(
    tmp_path: Path,
) -> None:
    packaged_path = Path(codex_workspace_write_seccomp_security_opt().removeprefix("seccomp="))
    mutable_source = tmp_path / "profile.json"
    mutable_source.write_bytes(packaged_path.read_bytes())

    with staged_codex_workspace_write_seccomp_security_opt(mutable_source) as security_opt:
        staged_path = Path(security_opt.removeprefix("seccomp="))
        replacement = tmp_path / "replacement.json"
        replacement.write_text("{}", encoding="utf-8")
        os.replace(replacement, mutable_source)

        assert staged_path != mutable_source
        assert staged_path.read_bytes() == packaged_path.read_bytes()
        assert stat.S_IMODE(staged_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(staged_path.stat().st_mode) == 0o400
        assert not staged_path.is_symlink()

    assert not staged_path.exists()
    assert not staged_path.parent.exists()


def test_staged_profile_cleans_up_when_the_caller_fails() -> None:
    staged_path: Path | None = None

    with (
        pytest.raises(RuntimeError, match="create failed"),
        staged_codex_workspace_write_seccomp_security_opt() as security_opt,
    ):
        staged_path = Path(security_opt.removeprefix("seccomp="))
        assert staged_path.exists()
        raise RuntimeError("create failed")

    assert staged_path is not None
    assert not staged_path.exists()
    assert not staged_path.parent.exists()


def test_staged_profile_does_not_reclassify_a_docker_os_error() -> None:
    docker_error = OSError("docker create failed")

    with pytest.raises(OSError) as raised, staged_codex_workspace_write_seccomp_security_opt():
        raise docker_error

    assert raised.value is docker_error


def test_profile_contains_only_the_approved_rules_after_the_docker_default() -> None:
    profile_path = Path(codex_workspace_write_seccomp_security_opt().removeprefix("seccomp="))
    profile = json.loads(profile_path.read_bytes())

    assert CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT == (
        "codex-workspace-write-minimal-seccomp-v1",
        EXPECTED_PROFILE_SHA256,
    )
    assert CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID == ("codex-workspace-write-minimal-seccomp-v1")
    assert DOCKER_28_5_2_DEFAULT_SECCOMP_SOURCE_SHA256 == (
        "01536f1d1df938ae611eba20d6349e0de7a99b6ecdee1549427a0b01b8301e28"
    )
    docker_default = dict(profile)
    docker_default["syscalls"] = profile["syscalls"][:-2]
    assert (
        hashlib.sha256(
            json.dumps(
                docker_default,
                allow_nan=False,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        == "7ce699efbba58df5691185a87189ecc0a47ff01c48ec8fc5708465954b672979"
    )
    assert profile["syscalls"][-2:] == [
        {
            "names": ["clone", "unshare"],
            "action": "SCMP_ACT_ALLOW",
            "args": [
                {
                    "index": 0,
                    "value": 268435456,
                    "valueTwo": 268435456,
                    "op": "SCMP_CMP_MASKED_EQ",
                }
            ],
        },
        {
            "names": ["mount", "pivot_root", "umount2"],
            "action": "SCMP_ACT_ALLOW",
        },
    ]


def test_missing_tampered_oversized_and_nonregular_profiles_fail_closed(
    tmp_path: Path,
) -> None:
    packaged_path = Path(codex_workspace_write_seccomp_security_opt().removeprefix("seccomp="))
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_bytes(packaged_path.read_bytes() + b"\n")
    oversized_path = tmp_path / "oversized.json"
    oversized_path.write_bytes(b"x" * (1024 * 1024))
    directory_path = tmp_path / "directory"
    directory_path.mkdir()

    with pytest.raises(CodexWorkspaceWriteSeccompError, match="unavailable"):
        codex_workspace_write_seccomp_security_opt(tmp_path / "missing.json")
    with pytest.raises(CodexWorkspaceWriteSeccompError, match="hash differs"):
        codex_workspace_write_seccomp_security_opt(tampered_path)
    with pytest.raises(CodexWorkspaceWriteSeccompError, match="size limit"):
        codex_workspace_write_seccomp_security_opt(oversized_path)
    with pytest.raises(
        CodexWorkspaceWriteSeccompError,
        match="regular non-symlink",
    ):
        codex_workspace_write_seccomp_security_opt(directory_path)


def test_runtime_lock_environment_hash_binds_exact_seccomp_contract() -> None:
    pin = RuntimeContractPin

    observed = production_runtime_lock._environment_pin(
        model_contracts=(pin("model-a", "1" * 64),),
        oauth_contracts=(pin("oauth-a", "2" * 64),),
        gateway_profile_contracts=(pin("gateway-a", "3" * 64),),
        attempt_policy_contracts=(pin("attempt-a", "4" * 64),),
        bootstrap_policy_contracts=(pin("bootstrap-a", "5" * 64),),
        credential_contracts=(pin("credential-a", "6" * 64),),
        project_oauth_source_profile=pin("project-source-a", "c" * 64),
        mount_profile=pin("mount-a", "7" * 64),
        hook_profile=pin("hook-a", "8" * 64),
        tool_profile=pin("tool-a", "9" * 64),
        cleanup_profile=pin("cleanup-a", "a" * 64),
        feasibility_pins=(("gate-a", "b" * 64),),
    )

    assert observed == "15b69d9328916586583f23cdcc45a2f9b7d718472e7a6ce63f298739eccd429d"


def test_runtime_loader_rejects_a_different_seccomp_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = RuntimeContractPin
    model_contracts = (
        pin("claude-model", "1" * 64),
        pin("codex-model", "2" * 64),
    )
    oauth_contracts = (
        pin("claude-oauth", "3" * 64),
        pin("codex-oauth", "4" * 64),
    )
    credential_contracts = (
        pin("claude-credential", "5" * 64),
        pin("codex-credential", "6" * 64),
    )
    project_oauth_source_profile = pin("project-source", "b" * 64)
    mount_profile = pin("mount-profile", "7" * 64)
    hook_profile = pin(
        production_runtime_lock.HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
        production_runtime_lock.HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
    )
    tool_profile = pin(
        production_runtime_lock.HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
        production_runtime_lock.HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
    )
    cleanup_profile = pin("cleanup-profile", "8" * 64)
    feasibility_pins = (
        ("claude-declared-gateways-oauth-refresh", "9" * 64),
        ("codex-declared-gateways-oauth-refresh", "a" * 64),
    )
    configuration_sha256 = production_runtime_lock._environment_pin(
        model_contracts=model_contracts,
        oauth_contracts=oauth_contracts,
        gateway_profile_contracts=(),
        attempt_policy_contracts=(),
        bootstrap_policy_contracts=(),
        credential_contracts=credential_contracts,
        project_oauth_source_profile=project_oauth_source_profile,
        mount_profile=mount_profile,
        hook_profile=hook_profile,
        tool_profile=tool_profile,
        cleanup_profile=cleanup_profile,
        feasibility_pins=feasibility_pins,
    )
    declaration = ExecutionEnvironmentRuntimeDeclaration(
        implementation_id=production_runtime_lock.PRODUCTION_DOCKER_IMPLEMENTATION_ID,
        implementation_version=(production_runtime_lock.PRODUCTION_DOCKER_IMPLEMENTATION_VERSION),
        configuration_sha256=configuration_sha256,
        agent_network_mode=ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY,
        evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=model_contracts,
        oauth_gateway_contracts=oauth_contracts,
        credential_materialization_profiles=credential_contracts,
        project_oauth_source_profile=project_oauth_source_profile,
        mount_profile=mount_profile,
        hook_relay_profile=hook_profile,
        tool_mediator_profile=tool_profile,
        cleanup_profile=cleanup_profile,
    )
    raw = production_runtime_lock._environment_payload(
        declaration,
        feasibility_pin_ids=[pin_id for pin_id, _ in feasibility_pins],
    )
    pins = {
        "production-execution-environment": configuration_sha256,
        **dict(feasibility_pins),
    }
    assert production_runtime._parse_execution_environment(raw, pins) == declaration

    monkeypatch.setattr(
        production_runtime,
        "CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT",
        (
            CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
            "0" * 64,
        ),
    )
    with pytest.raises(ValueError, match="does not bind"):
        production_runtime._parse_execution_environment(raw, pins)
