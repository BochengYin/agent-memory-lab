import json
from pathlib import Path

import pytest

from tools.rsi_memory_study import five_repo_admission_replay as replay
from tools.rsi_memory_study import five_repo_qualification as policy


def test_archived_observer_executes_actual_bytes_and_only_reconfigures_paths(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    source = root / "observer.py"
    raw = b"from pathlib import Path\n_PRODUCER_SOURCE_BYTES=Path(__file__).read_bytes()\nROOT=Path('archive-root')\nTOOL=ROOT/'tools'\n"
    source.write_bytes(raw)
    monkeypatch.setattr(replay, "ROOT", root)
    monkeypatch.setattr(replay, "_pin_raw", lambda pin: source.read_bytes())
    module = replay.load_archived_producer({"path": "observer.py", "sha256": replay.sha(raw)})
    assert module._PRODUCER_SOURCE_BYTES == raw == source.read_bytes()
    assert module.ROOT == root and module.TOOL == root / "tools/five_repo_solver_images"


def test_known_observation_policy_binding_is_exact_and_restored_even_on_error():
    before = policy.qualification_admission_policy()
    with pytest.raises(RuntimeError):
        with replay.exact_observation_policy(policy.qualification_admission_policy_v2()):
            assert policy.qualification_admission_policy() == policy.qualification_admission_policy_v2()
            raise RuntimeError("synthetic interrupted replay")
    assert policy.qualification_admission_policy() == before
    malformed = policy.qualification_admission_policy_v2()
    malformed["formal_seconds"] = 300
    with pytest.raises(ValueError):
        with replay.exact_observation_policy(malformed):
            pass


def test_observer_and_loaded_qualifier_are_verified_before_archive_execution():
    qualifier = Path("tools/rsi_memory_study/qualify.py").read_bytes()
    observer = b"# actual synthetic archived observer\n"
    digest = replay.sha(observer)
    observed = {"instrumenter_source": {"path": "observer.py", "sha256": digest}, "instrumenter_source_sha256": digest}
    replay.check_source_bindings(observed, qualifier, qualifier, observer)
    with pytest.raises(ValueError, match="observer"):
        replay.check_source_bindings({**observed, "instrumenter_source_sha256": "0" * 64}, qualifier, qualifier, observer)
    with pytest.raises(ValueError, match="observer"):
        replay.check_source_bindings(observed, qualifier, qualifier, observer + b"changed")
    with pytest.raises(ValueError, match="loaded and current qualifier"):
        replay.check_source_bindings(observed, qualifier + b"changed", qualifier, observer)


def test_current_admission_keeps_natural_reference_R_context_and_exact_request_snapshot():
    request = {"evaluation_timeout_seconds": 180, "context": "identical synthetic context", "qualification_kind": "reference",
        "scenario_id": "swe-context-pylint-online10-v1", "task_id": "public-task", "reference_content_exported": False}
    identity = {"schema": "rsi-memory-v1.baseline-result/v1", "scenario_id": request["scenario_id"],
        "task_id": request["task_id"], "qualification_kind": "reference"}
    original = {**identity, "partition_statuses": {"target": "pass", "regression": "fail"}, "snapshot_sha256": "snapshot"}
    actual = {"status": "completed", "provider_called": False, "exception_type": None,
        **identity, "hidden_test_content_exported": False, "reference_content_exported": False,
        "infrastructure_failure_reason": None, "partition_statuses": dict(original["partition_statuses"]),
        "snapshot_sha256": "snapshot", **{key: True for key in ("owned_cleanup_proven", "guard_assets_verified",
            "evaluator_containers_removed", "evaluator_quiescent", "snapshot_unchanged",
            "all_evaluators_network_none", "reference_candidate_removed")}}
    validate = lambda: replay.natural_result_valid(actual, original, request, request,
        "swe-context-pylint-online10-v1")
    assert validate()
    actual["partition_statuses"]["regression"] = "pass"
    assert not validate()
    actual["partition_statuses"]["regression"] = "fail"
    actual["snapshot_sha256"] = "different"
    assert not validate()
    actual["snapshot_sha256"] = "snapshot"
    for key, value in (("schema", "different"), ("task_id", "different"), ("reference_content_exported", True)):
        original_value = actual[key]
        actual[key] = value
        assert not validate()
        actual[key] = original_value
    assert not replay.natural_result_valid(actual, original, {**request, "evaluation_timeout_seconds": 300}, request,
        "swe-context-pylint-online10-v1")
