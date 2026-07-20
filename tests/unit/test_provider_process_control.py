from __future__ import annotations

import agent_memory_lab.execution.provider_process_control as process_control
from agent_memory_lab.execution.provider_process_control import (
    PROVIDER_PROCESS_CONTROL_INTERPRETER,
    PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID,
    PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256,
    PROVIDER_PROCESS_CONTROL_ISOLATION_FLAGS,
    PROVIDER_PROCESS_CONTROL_SCRIPT,
    PROVIDER_PROCESS_CONTROL_SCRIPT_SHA256,
    PROVIDER_PROCESS_OBSERVE_COUNT_MODE,
    PROVIDER_PROCESS_STOP_COUNT_MODE,
    PROVIDER_PROCESS_STOP_SILENT_MODE,
    build_provider_process_control_python_arguments,
    provider_process_control_invocation_descriptor,
    provider_process_control_invocation_sha256,
)


def test_provider_process_control_invocation_descriptor_is_exact() -> None:
    assert provider_process_control_invocation_descriptor() == {
        "contract_id": "agent-memory-lab-linux-provider-process-control-invocation-v1",
        "interpreter": "/usr/local/bin/python",
        "interpreter_flags": ["-I", "-c"],
        "modes": {
            "observe_count": "observe-count",
            "stop_count": "stop-count",
            "stop_silent": "stop-silent",
        },
        "script_sha256": PROVIDER_PROCESS_CONTROL_SCRIPT_SHA256,
    }
    assert PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID == (
        "agent-memory-lab-linux-provider-process-control-invocation-v1"
    )
    assert PROVIDER_PROCESS_CONTROL_INTERPRETER == "/usr/local/bin/python"
    assert PROVIDER_PROCESS_CONTROL_ISOLATION_FLAGS == ("-I", "-c")
    assert PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256 == (
        "c873ac29b734d8f4d76e1e799b2779981886ce9ef4f0eb4167bed5f7f6d96afb"
    )
    assert (
        provider_process_control_invocation_sha256() == PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256
    )


def test_provider_process_control_invocation_hash_binds_isolation_and_modes(
    monkeypatch,
) -> None:
    original = PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256

    monkeypatch.setattr(
        process_control,
        "PROVIDER_PROCESS_CONTROL_ISOLATION_FLAGS",
        ("-c",),
    )
    assert provider_process_control_invocation_sha256() != original

    monkeypatch.undo()
    monkeypatch.setattr(
        process_control,
        "PROVIDER_PROCESS_STOP_COUNT_MODE",
        PROVIDER_PROCESS_OBSERVE_COUNT_MODE,
    )
    assert provider_process_control_invocation_sha256() != original


def test_provider_process_control_arguments_use_the_pinned_isolated_interpreter() -> None:
    assert build_provider_process_control_python_arguments(
        mode=PROVIDER_PROCESS_STOP_SILENT_MODE
    ) == (
        "/usr/local/bin/python",
        "-I",
        "-c",
        PROVIDER_PROCESS_CONTROL_SCRIPT,
        "stop-silent",
    )
    assert (
        build_provider_process_control_python_arguments(mode=PROVIDER_PROCESS_STOP_COUNT_MODE)[-1]
        == "stop-count"
    )
    assert (
        build_provider_process_control_python_arguments(mode=PROVIDER_PROCESS_OBSERVE_COUNT_MODE)[
            -1
        ]
        == "observe-count"
    )
