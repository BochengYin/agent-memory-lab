from __future__ import annotations

import json

from tools.feasibility_checks.host_process_hard_deadline import check as check_module


def test_host_process_hard_deadline_check_emits_fixed_pass_evidence(capsys) -> None:
    assert check_module.main() == 0

    assert json.loads(capsys.readouterr().out) == {
        "base_exception_caught": True,
        "deadline_failure": "SupervisedProcessDeadlineExceeded",
        "elapsed_within_override": True,
        "kill_requested": True,
        "process_group_quiescent": True,
        "status": "passed",
        "worker_reaped": True,
    }


def test_host_process_hard_deadline_check_sanitizes_unexpected_failure(
    capsys,
    monkeypatch,
) -> None:
    def expose_sensitive_error() -> tuple[dict[str, object], int]:
        raise RuntimeError("sensitive synthetic provider output")

    monkeypatch.setattr(check_module, "_run_check", expose_sensitive_error)

    assert check_module.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result == check_module._base_result()
    assert "sensitive" not in json.dumps(result)
