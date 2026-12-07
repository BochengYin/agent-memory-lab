"""A closed cell inventory does not claim audited experiment completion."""

import json

import pytest

from tools.rsi_memory_study.multirepo_inventory import qualification_spec
from tools.rsi_memory_study.run_multirepo import build_report, configuration


def write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.mark.parametrize(
    "closure,audit,expected",
    [
        (None, None, False),
        ({"status": "COMPLETED"}, None, False),
        ({"status": "COMPLETED"}, {}, False),
        ({"status": "COMPLETED"}, {"proof_valid": False}, False),
        ({"status": "COMPLETED"}, {"proof_valid": 1}, False),
        (None, {"proof_valid": True}, False),
        ({"status": "AUDITING_CLOSED_SEQUENCE"}, {"proof_valid": True}, False),
        ({"status": "AUDIT_FAILED", "independent_audit_valid": False}, {"proof_valid": True}, False),
        ({"status": "COMPLETED"}, {"proof_valid": True}, True),
    ],
    ids=["pending", "missing-audit", "missing-verdict", "failed-audit", "nonboolean-verdict",
         "missing-closure", "pending-closure", "failed-closure", "audited-completion"],
)
def test_report_completion_requires_both_completed_closure_and_true_audit(
    tmp_path, closure, audit, expected
):
    spec = qualification_spec()
    config = configuration(spec)
    write(tmp_path / "sequence-seal.json", {"config": config})
    if closure is not None:
        write(tmp_path / "sequence-closed.json", closure)
    if audit is not None:
        write(tmp_path / "sequence-independent-audit.json", audit)

    report = build_report(tmp_path, spec)
    persisted = json.loads((tmp_path / "sequence-report.json").read_text())

    assert report["closed"] is persisted["closed"] is expected
    assert len(report["rows"]) == len(config["assignments"])
    assert all(row["status"] == "not_started" for row in report["rows"])
    for summary in report["summaries"].values():
        assert summary["planned"] == summary["target_unknown"] == summary["regression_unknown"]
        assert summary["formal_evaluations"] == summary["target_pass"] == 0
