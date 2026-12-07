from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator import pandas_accumulation_followup as study


def test_materialized_baseline_allows_permission_change_but_detects_code_change(tmp_path):
    original, materialized = tmp_path / 'a', tmp_path / 'b'
    original.mkdir()
    materialized.mkdir()
    for root in (original, materialized):
        (root / 'helper.py').write_text('x = 1\n')
    (materialized / 'helper.py').chmod(0o444)
    (materialized / '.agents').mkdir()
    (materialized / '.codex').mkdir()
    assert study.baseline_contents(original) == study.baseline_contents(materialized)
    (materialized / 'helper.py').chmod(0o644)
    (materialized / 'helper.py').write_text('x = 2\n')
    assert study.baseline_contents(original) != study.baseline_contents(materialized)


def test_failed_retained_target_cannot_be_admitted(monkeypatch):
    values = {
        study.SOURCE / 'result.json': {'cleanup_proven': True, 'source_gate_passed': False},
        study.POSTHOC / 'result.json': {'target_passed': False, 'regression_passed': True},
        study.POSTHOC / 'manifest.json': {},
        study.SOURCE / 'work/telemetry.json': {},
    }
    monkeypatch.setattr(study.base, 'read', lambda p: values[p])
    with pytest.raises(AssertionError):
        study.admitted_info_evidence(study.SOURCE, 'large-test-info')


def test_cutoff_metric_requires_proven_cleanup_before_evaluation(tmp_path, monkeypatch):
    monkeypatch.setattr(study, 'OUT', tmp_path)
    monkeypatch.setattr(study, 'evaluate', lambda *a, **k: pytest.fail('must not evaluate an active workspace'))
    with pytest.raises(AssertionError):
        study.score_at_stop('r1-none', {'cleanup_proven': False})


def test_budget_prompt_exposes_real_solver_deadline():
    control = study.BudgetAwareGoalControl(object(), max_seconds=1800, max_requests=300, max_turns=1)
    prompt = control.prompt(1)
    assert '1315 seconds' in prompt and '1200 seconds' in prompt and '480 seconds' in prompt


def test_source_symbol_allowlist_excludes_untouched_methods():
    before = 'class C:\n    def changed(self):\n        return 1\n\n    def unchanged(self):\n        return 9\n'
    after = before.replace('return 1', 'return 2')
    symbols = study.changed_symbols(before, after, 'pandas/core/example.py')
    assert 'pandas.core.example.C.changed' in symbols
    assert 'unchanged' not in symbols and 'C.unchanged' not in symbols
