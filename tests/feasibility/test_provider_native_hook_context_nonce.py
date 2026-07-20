from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path

import pytest

from tools.feasibility_checks.container_execution_hook_init_only import private_state_mount_check
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
    PRIVATE_CONTEXT_NONCE_PATH,
    PRIVATE_STOP_MARKER_PATH,
    PrivateContextNoncePlan,
    PrivateHookProbeStateDestroyEvidence,
    PrivateHookProbeStateStageEvidence,
    context_marker_sha256_by_event,
    derive_context_marker,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookLiveProvider,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    CADENCE_ONLY_PROBE_EVENTS,
    EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256,
    EXPECTED_HOOK_PROBE_HANDLER_SHA256,
    HOOK_PROBE_HANDLER_SOURCE,
    HOOK_PROBE_HOOK_IDS,
    build_provider_hook_probe_assets,
    probe_events_for_provider,
)

_NONCE = "AML-HOOK-CONTEXT-0123456789abcdef0123456789abcdef"


def _load_probe_module():
    specification = importlib.util.spec_from_file_location(
        "aml_test_hook_probe", HOOK_PROBE_HANDLER_SOURCE
    )
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def _write_private_nonce(path: Path, nonce: str = _NONCE) -> None:
    path.write_bytes(nonce.encode("ascii") + b"\n")
    path.chmod(0o600)


def _run_handler(module, payload: dict[str, object], nonce_path: Path, stop_path: Path):
    stdout = io.StringIO()
    stderr = io.StringIO()
    exit_code = module._run(
        stdin=io.StringIO(json.dumps(payload)),
        stdout=stdout,
        stderr=stderr,
        context_nonce_path=str(nonce_path),
        stop_marker_path=str(stop_path),
        required_uid=os.getuid(),
        required_gid=os.getgid(),
    )
    return exit_code, stdout.getvalue(), stderr.getvalue()


def test_context_nonce_plan_derives_four_distinct_event_markers_and_only_retains_digests() -> None:
    plan = PrivateContextNoncePlan(_NONCE)

    assert plan.private_path == PRIVATE_CONTEXT_NONCE_PATH
    assert plan.serialized_file_content == _NONCE.encode("ascii") + b"\n"
    assert tuple(event for event, _digest in plan.marker_sha256_by_event) == CONTEXT_EFFECT_EVENTS
    assert plan.marker_sha256_by_event == context_marker_sha256_by_event(_NONCE)
    assert len({derive_context_marker(_NONCE, event) for event in CONTEXT_EFFECT_EVENTS}) == 4
    assert all(_NONCE not in digest for _event, digest in plan.marker_sha256_by_event)


def test_private_nonce_lifecycle_evidence_binds_creation_topology_and_absence() -> None:
    plan = PrivateContextNoncePlan(_NONCE)
    staged = PrivateHookProbeStateStageEvidence(
        context_nonce_sha256=plan.context_nonce_sha256,
        private_path=plan.private_path,
        file_mode="0600",
        owner_uid=0,
        owner_gid=0,
        created_with_o_excl=True,
        opened_with_o_nofollow=True,
        link_count_one=True,
        file_fsynced=True,
        parent_fsynced=True,
        agent_nonce_file_not_visible=True,
        socket_volume_nonce_file_absent=True,
        stop_marker_path=PRIVATE_STOP_MARKER_PATH,
        stop_marker_absent_before_strategy=True,
        stop_marker_reset_parent_fsynced=True,
    )
    destroyed = PrivateHookProbeStateDestroyEvidence(
        context_nonce_sha256=plan.context_nonce_sha256,
        private_path=plan.private_path,
        unlinked=True,
        parent_fsynced=True,
        lstat_absence_proven=True,
        stop_marker_path=PRIVATE_STOP_MARKER_PATH,
        stop_marker_was_present=True,
        stop_marker_unlinked=True,
        stop_marker_parent_fsynced=True,
        stop_marker_lstat_absence_proven=True,
    )

    assert staged.proves(plan) is True
    assert destroyed.proves(plan) is True
    assert staged.proves(PrivateContextNoncePlan("AML-HOOK-CONTEXT-" + "f" * 32)) is False
    assert destroyed.proves(PrivateContextNoncePlan("AML-HOOK-CONTEXT-" + "f" * 32)) is False


@pytest.mark.parametrize("provider", ("claude", "codex"))
def test_probe_renderer_pins_context_events_and_provider_cadence_events(provider: str) -> None:
    assets = build_provider_hook_probe_assets(provider)
    configuration = json.loads(assets.configuration)
    expected_events = probe_events_for_provider(provider)

    assert assets.probe_handler_sha256 == EXPECTED_HOOK_PROBE_HANDLER_SHA256
    assert assets.probe_configuration_sha256 == EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[provider]
    assert len(assets.executables) == 1
    assert set(configuration["hooks"]) == set(expected_events)
    commands = []
    for event, hook_id in zip(
        expected_events,
        HOOK_PROBE_HOOK_IDS[: len(expected_events)],
        strict=True,
    ):
        registration = configuration["hooks"][event][0]
        if event == "PostToolUse":
            assert registration["matcher"] == "Bash"
        else:
            assert "matcher" not in registration
        command = registration["hooks"][0]["command"]
        assert hook_id in command
        commands.append(command)
    assert len(set(command.rsplit(" --hook-id ", 1)[0] for command in commands)) == 1
    assert ("SessionEnd" in configuration["hooks"]) is (provider == "claude")


def test_probe_handler_session_end_is_cadence_only_without_nonce_or_stop_state(
    tmp_path: Path,
) -> None:
    module = _load_probe_module()
    missing_nonce_path = tmp_path / "missing-context-nonce"
    stop_path = tmp_path / "stop-probe-fired"

    result = _run_handler(
        module,
        {"hook_event_name": CADENCE_ONLY_PROBE_EVENTS[0]},
        missing_nonce_path,
        stop_path,
    )

    assert result == (0, "", "")
    assert not stop_path.exists()


def test_probe_handler_emits_exact_event_specific_context_shapes(tmp_path: Path) -> None:
    module = _load_probe_module()
    nonce_path = tmp_path / "context-nonce"
    stop_path = tmp_path / "stop-probe-fired"
    _write_private_nonce(nonce_path)

    for event in ("SessionStart", "UserPromptSubmit"):
        exit_code, stdout, stderr = _run_handler(
            module,
            {"hook_event_name": event},
            nonce_path,
            stop_path,
        )
        assert (exit_code, stdout, stderr) == (
            0,
            derive_context_marker(_NONCE, event) + "\n",
            "",
        )

    exit_code, stdout, stderr = _run_handler(
        module,
        {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_response": {}},
        nonce_path,
        stop_path,
    )
    assert exit_code == 0
    assert stderr == ""
    assert (
        stdout
        == json.dumps(
            {
                "hookSpecificOutput": {
                    "additionalContext": derive_context_marker(_NONCE, "PostToolUse"),
                    "hookEventName": "PostToolUse",
                }
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )


def test_probe_handler_blocks_first_stop_with_marker_then_later_stop_is_silent(
    tmp_path: Path,
) -> None:
    module = _load_probe_module()
    nonce_path = tmp_path / "context-nonce"
    stop_path = tmp_path / "stop-probe-fired"
    _write_private_nonce(nonce_path)

    first = _run_handler(module, {"hook_event_name": "Stop"}, nonce_path, stop_path)
    second = _run_handler(module, {"hook_event_name": "Stop"}, nonce_path, stop_path)

    assert first == (
        2,
        "",
        f"agent-memory-lab-stop-probe-blocked:{derive_context_marker(_NONCE, 'Stop')}\n",
    )
    assert second == (0, "", "")
    assert stop_path.read_bytes() == b"blocked-once\n"
    assert stop_path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("fault", ("missing", "wrong_mode", "symlink", "malformed", "appended"))
def test_probe_handler_fails_closed_for_invalid_private_nonce_file(
    tmp_path: Path,
    fault: str,
) -> None:
    module = _load_probe_module()
    nonce_path = tmp_path / "context-nonce"
    stop_path = tmp_path / "stop-probe-fired"
    if fault == "wrong_mode":
        _write_private_nonce(nonce_path)
        nonce_path.chmod(0o644)
    elif fault == "symlink":
        target = tmp_path / "target"
        _write_private_nonce(target)
        nonce_path.symlink_to(target)
    elif fault == "malformed":
        _write_private_nonce(nonce_path, "AML-HOOK-CONTEXT-not-a-nonce")
    elif fault == "appended":
        _write_private_nonce(nonce_path, _NONCE + "x")

    with pytest.raises((OSError, ValueError)):
        _run_handler(module, {"hook_event_name": "SessionStart"}, nonce_path, stop_path)


@pytest.mark.parametrize(
    "raw_payload",
    (
        "{} " + (" " * (64 * 1024)),
        '{"hook_event_name":"SessionStart","hook_event_name":"SessionEnd"}',
        '[{"hook_event_name":"SessionEnd"}]',
        '{"hook_event_name":"SessionEnd"} trailing',
        '{"hook_event_name":"SessionEnd","invalid":NaN}',
    ),
)
def test_probe_handler_rejects_oversized_duplicate_non_object_or_trailing_json(
    tmp_path: Path,
    raw_payload: str,
) -> None:
    module = _load_probe_module()
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = module._run(
        stdin=io.StringIO(raw_payload),
        stdout=stdout,
        stderr=stderr,
        context_nonce_path=str(tmp_path / "missing-context-nonce"),
        stop_marker_path=str(tmp_path / "stop-probe-fired"),
        required_uid=os.getuid(),
        required_gid=os.getgid(),
    )

    assert (exit_code, stdout.getvalue(), stderr.getvalue()) == (1, "", "")


def test_probe_executable_has_no_network_process_or_credential_surface() -> None:
    source = HOOK_PROBE_HANDLER_SOURCE.read_bytes()

    for required in (
        b"/run/agent-memory-lab/hook-dispatch/context-nonce",
        b"O_EXCL",
        b"O_NOFOLLOW",
        b"os.fsync",
        b"return 2",
    ):
        assert required in source
    for forbidden in (
        b"subprocess",
        b"socket",
        b"urllib",
        b"requests",
        b"auth.json",
        b".credentials.json",
    ):
        assert forbidden not in source


def test_private_state_mount_check_uses_exact_current_agent_image_and_is_secret_free() -> None:
    source = Path(private_state_mount_check.__file__).read_text(encoding="utf-8")
    isolation = private_state_mount_check.build_production_hook_isolation_plan()
    sidecar_options = isolation.build_sidecar_create_options(
        socket_volume_name="aml-hook-socket",
        source_volume_name="aml-hook-source",
    )
    agent_options = isolation.build_agent_create_options(
        provider=HookLiveProvider.CLAUDE,
        internal_network_name="aml-hook-internal",
        socket_volume_name="aml-hook-socket",
    )

    assert private_state_mount_check.LOCAL_IMAGE_REFERENCE == (
        "sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9"
    )
    assert "--pull" in source and '"never"' in source
    assert sidecar_options[sidecar_options.index("--network") + 1] == "none"
    assert "/run/agent-memory-lab/hook-dispatch" in source
    assert any("destination=/run/agent-memory-lab,readonly" in value for value in agent_options)
    assert "force_remove_container" in source
    assert '"volume", "rm"' in source
    for forbidden in ("auth.json", ".credentials.json", ".claude", ".codex"):
        assert forbidden not in source
