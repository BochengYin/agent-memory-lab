"""Writer accounting remains independent from coding and target admission."""

import json
import pytest

from tests.unit.test_rsi_memory_writer_run import _fake_runtime, config  # noqa: F401
from tests.unit.test_rsi_source_evidence import source  # noqa: F401
from tools.rsi_memory_study import run_writer, writer_report


@pytest.fixture
def campaign(config, monkeypatch, tmp_path):
    config["proxy_token_budget"] = 256
    normalized = run_writer.validate_config(config)
    _fake_runtime(monkeypatch, tmp_path, normalized, run_writer.verified_source(normalized)[-1])
    execute = run_writer.run_writer_variants

    def bounded(backend, card, output, **kwargs):
        original_encode = kwargs["encode"]
        kwargs["encode"] = lambda text: list(range(261)) if text.endswith("writer-scoped") else original_encode(text)
        return execute(backend, card, output, **kwargs)

    observed = run_writer.observed_writer_runs

    def finish_runtime_evidence(output, variants):
        for variant in variants:
            path = output / "writers/work" / variant / "telemetry.json"
            value = json.loads(path.read_bytes())
            value.update(cleanup_proven=True, session_id="fresh-" + variant)
            path.write_text(json.dumps(value))
            path.with_name("probe-binding.json").write_text(json.dumps(
                {"run": {"run_id": "physical-writer-" + variant}}))
        return observed(output, variants)

    monkeypatch.setattr(run_writer, "run_writer_variants", bounded)
    monkeypatch.setattr(run_writer, "observed_writer_runs", finish_runtime_evidence)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    relative = "artifacts/rsi-memory-v1/writers/unit-compact"
    terminal = run_writer.run_writer(path, relative)
    assert terminal["status"] == "finished" and terminal["all_outputs_format_valid"] is False
    root = run_writer.ROOT / "artifacts/rsi-memory-v1"
    directory = root / "writers/unit-compact"
    diagnostic = {"schema": "rsi-memory-v1.writer-output-diagnostic/v1", "variant": "scoped",
        "source_snapshot_path": relative + "/writers/work/scoped/private-candidate-snapshots/position-1/attempt-1/memory.txt",
        "body_sha256": "a" * 64, "bytes": 1313, "proxy_tokens": 261,
        "configured_proxy_ceiling": 256, "exceeds_proxy_ceiling": True,
        "original_result_unchanged": True, "target_admission": False}
    (root / "diagnostics").mkdir()
    (root / "diagnostics/writer-scoped-unit.json").write_text(json.dumps(diagnostic))
    return root, directory


def test_finished_campaign_retains_rejected_variant_and_actual_wire_without_coding_success(campaign):
    root, _ = campaign
    report = writer_report.build_writer_report(root)
    result, = report["campaigns"]
    assert report["assigned_writers"] == 3
    assert (report["format_passed"], report["format_rejected"], report["format_unknown"]) == (2, 1, 0)
    assert result["terminal_status"] == "finished" and result["sealed_inputs_verified"] is True
    assert result["reported_all_outputs_format_valid"] is False
    assert result["distinct_observed_sessions"] == 3 and result["session_reuse_observed"] is False
    assert result["source"]["source_episode_count"] == 1
    assert result["source"]["recorded_source_submission_count"] == 2
    assert all(row["actual_model"] == "observed-model" and row["actual_effort"] == "high"
               for row in result["records"])
    assert {row["runtime_run_id"] for row in result["records"]} == {
        "physical-writer-summary", "physical-writer-contrast", "physical-writer-scoped"}
    assert all(row["phase_usage"][0]["role"] == "independent_writer_solver"
               for row in result["records"])
    assert all(row["coding_metrics"] is False and row["memory_efficacy"] == "not_evaluated"
               and row["target_memory_admission"] == "not_performed_by_writer" for row in result["records"])
    scoped = result["records"][-1]
    assert scoped["published_output_raw_sha256"] is None
    assert scoped["posthoc_diagnostics"][0]["proxy_tokens"] == 261
    assert scoped["posthoc_diagnostics"][0]["candidate_body_raw_sha256"] == "a" * 64
    assert result["source"]["source_memory_canonical_sha256"] != result["records"][0]["published_output_raw_sha256"]
    assert report["usage"]["cost_usd"]["total"] is None
    assert report["usage"]["model_request_count"]["total"] == 6  # includes rejected scoped's two requests


def test_missing_runtime_evidence_stays_unknown_without_dropping_assignment(campaign):
    root, directory = campaign
    (directory / "writers/work/contrast/telemetry.json").unlink()
    report = writer_report.build_writer_report(root)
    row = report["campaigns"][0]["records"][1]
    assert report["assigned_writers"] == 3
    assert row["format_status"] == "unknown"
    assert row["actual_model"] == "unknown" and row["actual_effort"] is None
    assert row["usage"]["model_request_count"] is None
    assert report["format_unknown"] == 1


def test_seal_change_invalidates_acceptance_but_preserves_all_reported_results(campaign):
    root, directory = campaign
    path = directory / "original-card.json"
    path.write_text(path.read_text() + "\n")
    report = writer_report.build_writer_report(root)
    result, = report["campaigns"]
    assert result["sealed_inputs_verified"] is False
    assert report["assigned_writers"] == report["format_unknown"] == 3
    assert [row["reported_status"] for row in result["records"]] == ["completed", "completed", "failed"]


def test_cli_writes_separate_writer_artifacts(campaign, tmp_path):
    root, _ = campaign
    output = tmp_path / "writer-output"
    assert writer_report.main(["--root", str(root), "--output", str(output)]) == 0
    report = json.loads((output / "writer-ledger.json").read_bytes())
    markdown = (output / "writer-ledger.zh.md").read_text()
    assert report["assigned_writers"] == 3
    assert "261 / 256" in markdown and "格式通过不代表代码任务成功" in markdown
    assert "scoped" in markdown and "拒绝" in markdown
