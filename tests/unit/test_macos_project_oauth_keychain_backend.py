from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_memory_lab.authentication.models import AgentProvider
from agent_memory_lab.authentication.official_oauth import CLAUDE_SUBSCRIPTION_SCOPES
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_CANONICAL_JSON,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
    ClaudeProjectOAuthEnrollment,
    ProjectOAuthKeychainBackendFailed,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainStore,
)
from agent_memory_lab.execution.bounded_secret_subprocess import (
    BoundedSecretSubprocessResult,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_CANONICAL_JSON,
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256,
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_SHA256,
    MacOSProjectOAuthKeychainBackend,
)


@dataclass(frozen=True)
class _SanitizedHelperCall:
    arguments: tuple[str, ...]
    timeout_seconds: float
    absolute_deadline_monotonic: float | None
    termination_timeout_seconds: float
    environment: dict[str, str]
    input_was_mutable: bool
    input_bytes: int
    input_limit_bytes: int | None
    output_limit_bytes: int


class _FakeKeychainHelperRunner:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], bytearray] = {}
        self.calls: list[_SanitizedHelperCall] = []

    def __call__(
        self,
        arguments: tuple[str, ...],
        **options: object,
    ) -> BoundedSecretSubprocessResult:
        operation, service, account = arguments[1:]
        secret_stdin = options["secret_stdin"]
        assert secret_stdin is None or type(secret_stdin) is bytearray
        self.calls.append(
            _SanitizedHelperCall(
                arguments=arguments,
                timeout_seconds=options["timeout_seconds"],  # type: ignore[arg-type]
                absolute_deadline_monotonic=options[
                    "absolute_deadline_monotonic"
                ],  # type: ignore[arg-type]
                termination_timeout_seconds=options[
                    "termination_timeout_seconds"
                ],  # type: ignore[arg-type]
                environment=options["environment"],  # type: ignore[arg-type]
                input_was_mutable=type(secret_stdin) is bytearray,
                input_bytes=len(secret_stdin) if type(secret_stdin) is bytearray else 0,
                input_limit_bytes=options["input_limit_bytes"],  # type: ignore[arg-type]
                output_limit_bytes=options["output_limit_bytes"],  # type: ignore[arg-type]
            )
        )
        key = (service, account)
        if operation == "read":
            value = self.items.get(key)
            return _result(
                returncode=44 if value is None else 0,
                stdout=bytearray() if value is None else bytearray(value),
            )
        if operation == "create":
            assert type(secret_stdin) is bytearray
            if key in self.items:
                return _result(returncode=45)
            self.items[key] = bytearray(secret_stdin)
            return _result()
        if operation == "replace":
            assert type(secret_stdin) is bytearray
            if key not in self.items:
                return _result(returncode=44)
            self.items[key] = bytearray(secret_stdin)
            return _result()
        raise AssertionError("unexpected helper operation")


def _result(
    *,
    returncode: int = 0,
    stdout: bytearray | None = None,
) -> BoundedSecretSubprocessResult:
    return BoundedSecretSubprocessResult(
        returncode=returncode,
        stdout=bytearray() if stdout is None else stdout,
        stderr=bytearray(),
        process_reaped=True,
        streams_drained=True,
        process_group_quiescent=True,
    )


def _synthetic_admitted_helper(tmp_path: Path) -> tuple[Path, str]:
    binary_root = tmp_path / "bin"
    binary_root.mkdir(mode=0o700)
    helper = binary_root / "agent-memory-lab-oauth-keychain"
    content = b"synthetic-hash-pinned-keychain-helper"
    helper.write_bytes(content)
    os.chmod(helper, 0o500)
    return helper, hashlib.sha256(content).hexdigest()


def test_provider_locks_are_independent_while_same_provider_remains_exclusive(
    tmp_path: Path,
) -> None:
    os.chmod(tmp_path, 0o700)
    runner = _FakeKeychainHelperRunner()
    helper, helper_sha256 = _synthetic_admitted_helper(tmp_path)
    lock_root = tmp_path / "oauth-locks"
    claude_backend = MacOSProjectOAuthKeychainBackend(
        helper_executable=helper,
        helper_content_sha256=helper_sha256,
        lock_root=lock_root,
        platform="darwin",
        command_runner=runner,
    )
    competing_backend = MacOSProjectOAuthKeychainBackend(
        helper_executable=helper,
        helper_content_sha256=helper_sha256,
        lock_root=lock_root,
        platform="darwin",
        command_runner=runner,
    )

    claude_transaction = claude_backend.open_exclusive(
        location=CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION
    )
    try:
        codex_transaction = competing_backend.open_exclusive(
            location=CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION
        )
        try:
            with pytest.raises(
                ProjectOAuthKeychainLeaseBusy,
                match=r"\Aproject_oauth_keychain_lease_busy\Z",
            ):
                competing_backend.open_exclusive(location=CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION)

            assert runner.calls == []
        finally:
            codex_transaction.close()
    finally:
        claude_transaction.close()


def test_macos_backend_uses_only_fixed_project_items_and_bounded_secret_pipes(
    tmp_path: Path,
) -> None:
    os.chmod(tmp_path, 0o700)
    runner = _FakeKeychainHelperRunner()
    helper, helper_sha256 = _synthetic_admitted_helper(tmp_path)
    lock_root = tmp_path / "oauth-locks"
    backend = MacOSProjectOAuthKeychainBackend(
        helper_executable=helper,
        helper_content_sha256=helper_sha256,
        lock_root=lock_root,
        platform="darwin",
        command_runner=runner,
    )
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "e" * 64,
    )
    initial = bytearray(b"synthetic-claude-refresh-token-macos-initial")

    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=initial,
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    materialization = lease.take_materialization_payload()
    assert materialization == b"synthetic-claude-refresh-token-macos-initial"
    materialization.clear()
    lease.commit_rotation(
        bytearray(b"synthetic-claude-refresh-token-macos-rotated"),
        claude_granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
    )
    lease.release_after_materialization_destroyed(destruction_proven=True)

    assert lock_root.is_dir()
    assert stat_mode(lock_root) == 0o700
    expected_prefix = (str(helper),)
    secret_spellings = (
        b"synthetic-claude-refresh-token-macos-initial",
        b"synthetic-claude-refresh-token-macos-rotated",
    )
    assert runner.calls
    for call in runner.calls:
        assert call.arguments[:1] == expected_prefix
        assert call.arguments[1] in {"read", "create", "replace"}
        assert call.arguments[2:] == (
            CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION.service,
            CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION.account,
        )
        assert call.environment == {
            "LANG": "C",
            "LC_ALL": "C",
            "PATH": "/usr/bin:/bin",
        }
        assert call.output_limit_bytes == 72 * 1024
        assert all(
            secret not in "\x00".join(call.arguments).encode() for secret in secret_spellings
        )
        assert all(
            secret not in value.encode()
            for secret in secret_spellings
            for value in call.environment.values()
        )
        if call.arguments[1] == "read":
            assert call.input_was_mutable is False
            assert call.input_limit_bytes is None
        else:
            assert call.input_was_mutable is True
            assert 1 <= call.input_bytes <= 72 * 1024
            assert call.input_limit_bytes == 72 * 1024


def test_rotation_writeback_reserves_helper_termination_inside_parent_deadline(
    tmp_path: Path,
) -> None:
    os.chmod(tmp_path, 0o700)
    runner = _FakeKeychainHelperRunner()
    helper, helper_sha256 = _synthetic_admitted_helper(tmp_path)
    backend = MacOSProjectOAuthKeychainBackend(
        helper_executable=helper,
        helper_content_sha256=helper_sha256,
        lock_root=tmp_path / "oauth-locks",
        platform="darwin",
        command_runner=runner,
        monotonic_clock=lambda: 150.0,
    )
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "e" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-deadline-initial"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    runner.calls.clear()

    lease.commit_rotation(
        bytearray(b"synthetic-claude-refresh-token-deadline-rotated"),
        claude_granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        absolute_deadline_monotonic=160.0,
    )

    assert len(runner.calls) == 1
    call = runner.calls[0]
    assert call.arguments[1] == "replace"
    assert call.timeout_seconds == 8.0
    assert call.absolute_deadline_monotonic == 158.0
    assert call.termination_timeout_seconds == 2.0
    lease.abandon()


def test_macos_backend_rejects_non_project_locations_before_helper_start(
    tmp_path: Path,
) -> None:
    os.chmod(tmp_path, 0o700)
    runner = _FakeKeychainHelperRunner()
    helper, helper_sha256 = _synthetic_admitted_helper(tmp_path)
    backend = MacOSProjectOAuthKeychainBackend(
        helper_executable=helper,
        helper_content_sha256=helper_sha256,
        lock_root=tmp_path / "oauth-locks",
        platform="darwin",
        command_runner=runner,
    )
    forged = type(CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION)(
        provider=AgentProvider.CLAUDE_CODE,
        service="com.vendor.claude",
        account="ambient-host-entry",
    )

    with pytest.raises(
        ProjectOAuthKeychainBackendFailed,
        match=r"\Aproject_oauth_keychain_backend_failed\Z",
    ):
        backend.open_exclusive(location=forged)

    assert runner.calls == []


@pytest.mark.parametrize(
    "violation",
    ("wrong_hash", "wrong_mode", "symlink", "replaceable_parent"),
)
def test_helper_admission_rejects_unpinned_or_replaceable_binaries_before_start(
    tmp_path: Path,
    violation: str,
) -> None:
    os.chmod(tmp_path, 0o700)
    runner = _FakeKeychainHelperRunner()
    helper, helper_sha256 = _synthetic_admitted_helper(tmp_path)
    if violation == "wrong_hash":
        helper_sha256 = "0" * 64
    elif violation == "wrong_mode":
        os.chmod(helper, 0o700)
    elif violation == "symlink":
        target = helper.with_name("real-helper")
        helper.rename(target)
        helper.symlink_to(target)
    else:
        os.chmod(helper.parent, 0o755)
    backend = MacOSProjectOAuthKeychainBackend(
        helper_executable=helper,
        helper_content_sha256=helper_sha256,
        lock_root=tmp_path / "oauth-locks",
        platform="darwin",
        command_runner=runner,
    )

    with pytest.raises(
        ProjectOAuthKeychainBackendFailed,
        match=r"\Aproject_oauth_keychain_backend_failed\Z",
    ):
        backend.open_exclusive(location=CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION)

    assert runner.calls == []


def test_transaction_close_does_not_raise_after_the_lock_was_released(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.implementations.authentication import (
        macos_project_oauth_keychain,
    )

    os.chmod(tmp_path, 0o700)
    runner = _FakeKeychainHelperRunner()
    helper, helper_sha256 = _synthetic_admitted_helper(tmp_path)
    backend = MacOSProjectOAuthKeychainBackend(
        helper_executable=helper,
        helper_content_sha256=helper_sha256,
        lock_root=tmp_path / "oauth-locks",
        platform="darwin",
        command_runner=runner,
    )
    transaction = backend.open_exclusive(location=CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION)
    real_close = macos_project_oauth_keychain.os.close
    failures_remaining = 1

    def fail_once(descriptor: int) -> None:
        nonlocal failures_remaining
        if failures_remaining:
            failures_remaining -= 1
            raise OSError
        real_close(descriptor)

    monkeypatch.setattr(macos_project_oauth_keychain.os, "close", fail_once)

    transaction.close()

    with pytest.raises(ProjectOAuthKeychainBackendFailed):
        transaction.read(maximum_bytes=72 * 1024)
    replacement = backend.open_exclusive(location=CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION)
    replacement.close()


def test_transaction_unlock_failure_raises_while_the_transaction_remains_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.implementations.authentication import (
        macos_project_oauth_keychain,
    )

    os.chmod(tmp_path, 0o700)
    runner = _FakeKeychainHelperRunner()
    helper, helper_sha256 = _synthetic_admitted_helper(tmp_path)
    backend = MacOSProjectOAuthKeychainBackend(
        helper_executable=helper,
        helper_content_sha256=helper_sha256,
        lock_root=tmp_path / "oauth-locks",
        platform="darwin",
        command_runner=runner,
    )
    transaction = backend.open_exclusive(location=CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION)
    real_flock = macos_project_oauth_keychain.fcntl.flock
    failures_remaining = 1

    def fail_unlock_once(descriptor: int, operation: int) -> None:
        nonlocal failures_remaining
        if operation == macos_project_oauth_keychain.fcntl.LOCK_UN and failures_remaining:
            failures_remaining -= 1
            raise OSError
        real_flock(descriptor, operation)

    monkeypatch.setattr(
        macos_project_oauth_keychain.fcntl,
        "flock",
        fail_unlock_once,
    )

    with pytest.raises(ProjectOAuthKeychainBackendFailed):
        transaction.close()

    assert transaction.read(maximum_bytes=72 * 1024) is None
    transaction.close()


def test_state_and_helper_source_contracts_have_stable_change_sensitive_hashes() -> None:
    assert (
        PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID
        == "agent-memory-lab.project-oauth-keychain-state/v1"
    )
    assert (
        PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256
        == "885b07fc31cedb3c77979fec3ca301ee1da37308d1459c282a9eee8476660f66"
    )
    state_contract = json.loads(PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_CANONICAL_JSON)
    assert state_contract["providers"]["claude_code"]["service"] == (
        CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION.service
    )
    state_contract["envelope"]["maximum_item_bytes"] += 1
    changed_state = json.dumps(
        state_contract,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    assert hashlib.sha256(changed_state).hexdigest() != (
        PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256
    )

    assert (
        PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID
        == "agent-memory-lab.project-oauth-keychain-helper-source/v1"
    )
    assert (
        PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256
        == "894fdc106a4ea0bcf41dd29225fcf879fc18bf1a435b918467e6a77a35a6cdb8"
    )
    helper_source = (
        Path(__file__).parents[2] / "tools/project_oauth_keychain_helper/main.swift"
    ).read_bytes()
    assert hashlib.sha256(helper_source).hexdigest() == (
        PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_SHA256
    )
    helper_contract = json.loads(PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_CANONICAL_JSON)
    assert helper_contract["security_framework"] == {
        "authentication_ui": "fail",
        "item_class": "generic_password",
    }
    assert helper_contract["source_sha256"] == (
        "c84383f4779d0902621d332cd49d969d26736aedf26e1b54a2eadf641f107840"
    )
    assert helper_source.count(b"kSecUseAuthenticationUI: kSecUseAuthenticationUIFail") == 1
    assert helper_contract["state_contract_sha256"] == (
        PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256
    )
    helper_contract["process_contract"]["secret_in_argv"] = True
    changed_helper = json.dumps(
        helper_contract,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    assert hashlib.sha256(changed_helper).hexdigest() != (
        PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256
    )


def stat_mode(path: Path) -> int:
    return os.stat(path, follow_symlinks=False).st_mode & 0o777
