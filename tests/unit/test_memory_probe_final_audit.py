"""Offline fixture checks for the final-study metadata audit."""
import json

import pytest

from tests.unit.test_memory_probe_study_report import assignment, completed, seal, telemetry, write
from tools import memory_probe_final_audit as audit


def test_absent_campaign_and_future_stages_are_not_started(tmp_path):
    missing = audit.audit_campaign("future", tmp_path / "future")
    assert missing["state"] == "not_started"
    assert all(stage["assigned"] is None for stage in missing["stages"])
    present = audit.audit_campaign("empty", tmp_path)
    assert present["stage4"]["state"] == present["stage5"]["state"] == "not_started"
    assert present["stage5"]["assigned"] is None


def test_audit_does_not_read_memory_prose_or_invent_patch_verdict(tmp_path, monkeypatch):
    row = completed(assignment("source", "source", stage="stage1-source"), source=True,
                    memory_file="must-not-read-provider-body.json")
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    telemetry(tmp_path, row, capture=True)
    def forbidden(*args, **kwargs):
        raise AssertionError("memory prose was read")
    monkeypatch.setattr(audit.report, "read_memory_card", forbidden)
    result = audit.audit_campaign("fixture", tmp_path)
    group, = result["outcomes"]
    assert group["patch_quality"]["evaluable"] == 1
    assert group["assigned_completion"]["safe_success_count"] == 1
    assert result["integrity_issues"] == []


@pytest.mark.parametrize("arm,events,valid", [
    ("task_start", [("memory_forwarded", 1)], True),
    ("before_public_check", [("public_check_pending", 2), ("memory_forwarded", 2), ("public_check_executed", 3)], True),
    ("before_public_check", [("public_check_pending", 2), ("public_check_executed", 2), ("memory_forwarded", 2)], False),
    ("before_public_check", [("public_check_pending", 2), ("memory_forwarded", 2)], None),
    ("after_public_check_failure", [("public_check_executed", 3), ("public_check_failed", 3), ("memory_forwarded", 3)], True),
    ("after_public_check_failure", [("memory_forwarded", 2), ("public_check_executed", 3), ("public_check_failed", 3)], False),
    ("after_public_check_failure", [("public_check_failed", 2), ("memory_forwarded", 2), ("public_check_executed", 2)], False),
    ("after_public_check_failure", [("public_check_failed", 2), ("public_check_executed", 2), ("memory_forwarded", 2)], True),
    ("after_public_check_failure", [("memory_forwarded", 2), ("public_check_failed", 3)], False),
])
def test_timing_audit_uses_ordered_marker_evidence(arm, events, valid):
    row = {"arm": arm, "delivery_classification": "forwarded"}
    delivery = {"events": [{"event": name, "request_sequence": seq} for name, seq in events]}
    assert audit.timing_order(row, delivery)["ordering_valid"] is valid


def test_writer_audit_three_hashes_fresh_sessions_and_frozen_lengths(tmp_path):
    rows = [completed(assignment(v, v, stage="stage4-model-written", family="numeric"),
                      memory_proxy_tokens=123, memory_content_sha256="d" * 64) for v in sorted(audit.VARIANTS)]
    lengths = {v: {"matched_proxy_tokens": 123, "body_sha256": "d" * 64} for v in audit.VARIANTS}
    seal(tmp_path, rows, notes={"lengths": {"numeric": lengths}, "source_evidence_sha256": {"numeric": "a" * 64}})
    write(tmp_path / "cells.json", rows)
    for row in rows:
        telemetry(tmp_path, row)
    directory = tmp_path / "stage4-writers/numeric"
    variants = []
    for name in sorted(audit.VARIANTS):
        variants.append({"variant": name, "status": "completed", "cleanup_proven": True,
            "observation": {"session_id": "writer-" + name, "source_evidence_sha256": "a" * 64,
                            "source_evidence_unchanged": True}})
        write(directory / "work" / name / "telemetry.json", {"session_id": "writer-" + name})
    write(directory / "writer-report.json", {"complete": True, "source_evidence_sha256": "a" * 64,
        "variants": variants})
    write(directory / "scenarios/writer/writer-input-manifest.json", {"evidence_sha256": "a" * 64})
    result = audit.audit_campaign("fixture", tmp_path)["stage4"]
    group, = result["writer_groups"]
    assert group["same_input_hash_three_writers"] is True
    assert group["three_distinct_sessions"] is True and group["sessions_match_runtime"] is True
    assert group["fresh_against_other_sessions_in_campaign"] is True
    reader, = result["reader_length_groups"]
    assert reader["equal_injected_proxy_lengths"] is True and reader["matches_frozen_plan"] is True
    assert reader["reader_source_matches_writer"] is True
    # An unequal condition must be false, not hidden behind an overall complete report.
    rows[0]["memory_proxy_tokens"] = 122
    write(tmp_path / "cells.json", rows)
    result = audit.audit_campaign("fixture", tmp_path)["stage4"]
    assert result["reader_length_groups"][0]["equal_injected_proxy_lengths"] is False
    seal(tmp_path, rows, notes={"lengths": {"numeric": lengths}, "source_evidence_sha256": {"numeric": "b" * 64}})
    result = audit.audit_campaign("fixture", tmp_path)["stage4"]
    assert result["reader_length_groups"][0]["reader_source_matches_writer"] is False


def test_accumulation_keeps_unknown_checkpoint_and_detects_write(tmp_path):
    first = completed(assignment("checkpoint", "append", stage="stage5-accumulation", position=0,
                                 checkpoint=True), bank_before_sha256="a" * 64, bank_after_sha256="a" * 64,
                      bank={"stored_entries": 2, "selected_entries": 1, "proxy_tokens": 120})
    future = assignment("future", "append", stage="stage5-accumulation", position=4, checkpoint=True)
    seal(tmp_path, [first, future])
    write(tmp_path / "cells.json", [first])
    telemetry(tmp_path, first)
    write(tmp_path / "stage5-accumulation/banks.json", {"append": [{"memory_id": "seed1"}, {"memory_id": "seed2"}]})
    result = audit.audit_campaign("fixture", tmp_path)["stage5"]
    assert result["checkpoint_checks"] == {"unchanged": 1, "unknown": 1}
    assert result["all_checkpoint_banks_unchanged"] is None
    assert result["bank_growth"][0]["persisted_bank_entries"] == 2
    assert result["positions"][1]["status"] == "not_started"
    first["memory_file"] = "must-not-read.json"
    write(tmp_path / "cells.json", [first])
    result = audit.audit_campaign("fixture", tmp_path)["stage5"]
    assert result["all_checkpoint_banks_unchanged"] is False


def test_cli_prints_json_without_writing_report_files(tmp_path, capsys):
    audit.main(["--campaign", "future=" + str(tmp_path / "future"), "--compact"])
    document = json.loads(capsys.readouterr().out)
    assert document["campaigns"][0]["state"] == "not_started"
    assert not list(tmp_path.iterdir())


def test_known_conflicts_dominate_incomplete_coverage(tmp_path):
    assert audit.same_known([100, 120, None]) is False
    assert audit.same_known([100, None]) is None
    directory = tmp_path / "stage4-writers/numeric"
    variants = [{"variant": name, "cleanup_proven": False, "observation": {
        "session_id": "reused", "source_evidence_sha256": "b" * 64, "source_evidence_unchanged": False}}
        for name in ("summary", "contrast")]
    write(directory / "writer-report.json", {"complete": False, "variants": variants,
                                              "source_evidence_sha256": "a" * 64})
    result = audit.audit_campaign("fixture", tmp_path)
    writer, = result["stage4"]["writer_groups"]
    for field in ("same_input_hash_three_writers", "all_inputs_unchanged", "three_distinct_sessions",
                  "all_cleanup_proven", "fresh_against_other_sessions_in_campaign"):
        assert writer[field] is False
    assert result["stages"][3]["state"] == "observed"
    assert result["stages"][3]["coding_state"] == "not_started"


def test_telemetry_symlink_is_rejected_before_report_reader(tmp_path, monkeypatch):
    row = completed(assignment("reader", stage="stage2-fixture"))
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    target = tmp_path / "unrelated-content"
    write(target / "telemetry.json", {"must_not_be_read": "unrelated content"})
    workspace = tmp_path / "stage2-fixture/work"
    workspace.mkdir()
    (workspace / "reader").symlink_to(target, target_is_directory=True)
    def forbidden(*args, **kwargs):
        raise AssertionError("report reader invoked before symlink rejection")
    monkeypatch.setattr(audit.report, "_record", forbidden)
    with pytest.raises(ValueError, match="symlink"):
        audit.audit_campaign("fixture", tmp_path)
