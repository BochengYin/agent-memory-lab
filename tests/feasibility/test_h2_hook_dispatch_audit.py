from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from agent_memory_lab.execution import hook_dispatch_relay, provider_hook_live_evidence
from tools.production_runtime_image.runtime import hook_dispatch_mediator_server


def _stage_test_descriptor(root: Path) -> None:
    hook_dispatch_mediator_server.DESCRIPTOR_PATH.write_text(
        json.dumps(
            {
                "coding_task_id": "h2-claude-hook-probe",
                "handlers": [
                    {
                        "provider_id": "claude-code",
                        "dispatch_policy": {
                            "native_hook_contract_version": ("claude-code-2.1.185-hooks")
                        },
                    }
                ],
                "schema_version": 1,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )


def test_sidecar_private_root_preparation_can_stage_handler_and_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private_root = tmp_path / "private"
    private_root.mkdir()
    source = tmp_path / "handler.py"
    source.write_bytes(b"#!/usr/bin/python3\n")
    descriptor = private_root / "descriptor.json"
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "PRIVATE_ROOT",
        private_root,
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "DESCRIPTOR_PATH",
        descriptor,
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server.os,
        "chown",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server.os,
        "fchown",
        lambda *_args: None,
    )
    raw_handler = {
        "allowed_exit_codes": [0],
        "contribution_id": "startup-regression",
        "dispatch_policy": {
            "cadence_effect_evidence": None,
            "deduplication_policy": ("same_dispatch_id_transport_retry_only"),
            "effect_policy": "context_only_read_only",
            "identity_source": "harness_dispatch_id",
            "native_hook_contract_version": "claude-code-2.1.185-hooks",
            "provider_exactly_once_claimed": False,
            "provider_id": "claude-code",
        },
        "effect_policy": "context_only_read_only",
        "handler_content_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "hook_id": "startup-regression",
        "input_limit_bytes": 4096,
        "native_event": "SessionStart",
        "output_limit_bytes": 4096,
        "private_handler_path": str(private_root / "handlers" / "startup.py"),
        "provider_id": "claude-code",
        "source_path": str(source),
        "termination_timeout_seconds": 1.0,
        "timeout_seconds": 5.0,
    }
    manifest = {
        "coding_task_id": "h2-claude-hook-probe",
        "handlers": [raw_handler],
        "schema_version": 1,
    }

    hook_dispatch_mediator_server._prepare_private_root()
    handlers = hook_dispatch_mediator_server._stage_handlers([raw_handler])
    hook_dispatch_mediator_server._persist_descriptor(manifest)

    assert len(handlers) == 1
    assert handlers[0].handler_path.read_bytes() == source.read_bytes()
    assert json.loads(descriptor.read_text(encoding="utf-8")) == manifest


def test_dispatch_audit_uses_separate_append_only_ledgers_and_real_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private_root = tmp_path / "private"
    workspace = tmp_path / "workspace"
    private_root.mkdir()
    workspace.mkdir()
    descriptor_path = private_root / "descriptor.json"
    audit_root = private_root / "dispatch-audit"
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "PRIVATE_ROOT",
        private_root,
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "DESCRIPTOR_PATH",
        descriptor_path,
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "DISPATCH_AUDIT_ROOT",
        audit_root,
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "WORKSPACE_ROOT",
        workspace,
    )
    monkeypatch.setattr(hook_dispatch_mediator_server.os, "fchown", lambda *_args: None)
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "_prepare_dispatch_audit_root",
        lambda: audit_root.mkdir(mode=0o700, exist_ok=True),
    )
    test_python = tmp_path / "python3"
    test_python.symlink_to(sys.executable)
    test_handler = hook_dispatch_mediator_server._AUDIT_HANDLER_CONTENT.replace(
        b"#!/usr/bin/python3",
        f"#!{test_python}".encode(),
    ).replace(
        b"os.fchown(descriptor, 0, 0)",
        (f"os.fchown(descriptor, {os.getuid()}, {os.getgid()})").encode("ascii"),
    )
    test_handler_sha256 = hashlib.sha256(test_handler).hexdigest()
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "_AUDIT_HANDLER_CONTENT",
        test_handler,
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "DISPATCH_AUDIT_HANDLER_SHA256",
        test_handler_sha256,
    )
    monkeypatch.setattr(
        provider_hook_live_evidence,
        "PROVIDER_HOOK_DISPATCH_AUDIT_HANDLER_SHA256",
        test_handler_sha256,
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "AUDIT_OWNER_UID",
        os.getuid(),
    )
    monkeypatch.setattr(
        hook_dispatch_mediator_server,
        "AUDIT_OWNER_GID",
        os.getgid(),
    )
    original_run_bounded_subprocess = hook_dispatch_relay.run_bounded_subprocess

    def run_with_test_tmpdir(*arguments, environment, **keywords):
        return original_run_bounded_subprocess(
            *arguments,
            environment={**environment, "TMPDIR": str(tmp_path)},
            **keywords,
        )

    monkeypatch.setattr(
        hook_dispatch_relay,
        "run_bounded_subprocess",
        run_with_test_tmpdir,
    )
    _stage_test_descriptor(private_root)

    cli = hook_dispatch_mediator_server._run_dispatch_audit("cli_resume")
    long_lived = hook_dispatch_mediator_server._run_dispatch_audit("long_lived_process")

    for strategy, evidence in (
        ("cli_resume", cli),
        ("long_lived_process", long_lived),
    ):
        assert evidence == {
            "schema_version": (hook_dispatch_mediator_server.DISPATCH_AUDIT_SCHEMA_VERSION),
            "provider": "claude",
            "provider_id": "claude-code",
            "native_hook_contract_version": ("claude-code-2.1.185-hooks"),
            "implementation_strategy": strategy,
            "coding_task_identity_sha256": hashlib.sha256(b"h2-claude-hook-probe").hexdigest(),
            "relay_profile_sha256": (
                "3f55cf987d62106bf157a16c111aaec14dd308c4b42adfb0047eaf7a3b657d5b"
            ),
            "audit_handler_sha256": test_handler_sha256,
            "distinct_dispatch_count": 2,
            "unique_hook_dispatch_id_count": 2,
            "handler_execution_count": 2,
            "audit_ledger_sha256": evidence["audit_ledger_sha256"],
            "execution_counter_sha256": evidence["execution_counter_sha256"],
            "same_dispatch_transport_retry_replayed": True,
            "identical_payload_dispatches_not_merged": True,
            "retry_left_append_only_ledger_unchanged": True,
            "provider_exactly_once_claimed": False,
            "raw_provider_payload_persisted": False,
            "provider_payload_base64_persisted": False,
            "private_audit_transient_state_destroyed": True,
            "sealed_audit_record_persisted": True,
            "canonical_dispatch_audit_sha256": evidence["canonical_dispatch_audit_sha256"],
        }
        assert len(evidence["audit_ledger_sha256"]) == 64
        assert len(evidence["execution_counter_sha256"]) == 64
        canonical = dict(evidence)
        reported_sha256 = canonical.pop("canonical_dispatch_audit_sha256")
        assert (
            reported_sha256
            == hashlib.sha256(
                json.dumps(
                    canonical,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
        )
        parsed = provider_hook_live_evidence.parse_provider_hook_dispatch_audit_evidence(
            evidence,
            expected_provider="claude",
            expected_strategy=strategy,
            expected_coding_task_identity_sha256=hashlib.sha256(
                b"h2-claude-hook-probe"
            ).hexdigest(),
        )
        assert parsed.sanitized() == evidence
        assert not (audit_root / f"{strategy}.jsonl").exists()
        assert not (audit_root / f"{strategy}.executions").exists()
        assert not (audit_root / f"{strategy}.py").exists()
        sealed_path = audit_root / f"{strategy}.sealed.json"
        assert sealed_path.exists()
        sealed = json.loads(sealed_path.read_text(encoding="utf-8"))
        assert sealed == evidence

    with pytest.raises(
        hook_dispatch_mediator_server._ServerError,
        match="single-use",
    ):
        hook_dispatch_mediator_server._run_dispatch_audit("cli_resume")
