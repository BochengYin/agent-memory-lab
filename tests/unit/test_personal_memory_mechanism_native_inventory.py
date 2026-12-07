from hashlib import sha256
from pathlib import Path

import pytest

from tools.personal_memory import mechanism_native_inventory as inventory


def test_native_inventory_binds_complete_original_banks_without_dispatch(monkeypatch):
    def unexpected_process(*args, **kwargs):
        raise AssertionError("a metadata audit must never start a subprocess")

    monkeypatch.setattr("subprocess.Popen", unexpected_process)
    cases = inventory.load_cases()
    commitments = inventory.pins()
    assert [(case["meta"]["case_id"], len(case["bank"])) for case in cases] == [
        ("xarray/codex/rel-7220", 1),
        ("sphinx/codex/rel-9364", 10),
        ("pylint/codex/seq-7080", 4),
        ("astropy/codex/seq-15082", 8),
    ]
    for case in cases:
        meta, provenance = case["meta"], case["provenance"]
        assert sha256(case["question"].encode()).hexdigest() == meta["task_sha256"]
        assert provenance["cohort_public_relation"]["source_task_id"] in {
            card.source_task_id for card in case["bank"]
        }
        assert provenance["historical_target_score_used"] is False
        assert provenance["fresh_scoring_required"] is True
        assert commitments[provenance["public_bundle_path"]] == meta["public_bundle_sha256"]
        for card, source in zip(case["bank"], provenance["original_earlier_bank"], strict=True):
            assert source["source_position"] < meta["position"]
            assert source["source_provider"] == "codex"
            assert source["source_dual_pass"] is source["owned_closure_verified"] is True
            assert source["card_content_sha256"] == card.content_sha256
            assert commitments[source["card_path"]] == source["card_raw_sha256"]
            assert Path(source["card_path"]).name == "memory-card.json"


def test_native_inventory_rejects_a_different_source_receipt(monkeypatch):
    monkeypatch.setattr(inventory, "_SEALED", {**inventory._SEALED, inventory._RECEIPT: "0" * 64})
    with pytest.raises(ValueError, match="native inventory input digest differs"):
        inventory.load_cases()
