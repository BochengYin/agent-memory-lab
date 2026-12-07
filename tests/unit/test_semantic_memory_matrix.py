"""Provider-free cross-check of the actual eight-arm runner and its packet evidence."""

import hashlib
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import CAPTURE_SCHEMA_V2
from tools.memory_rule_search.loop import canonical
from tools.memory_rule_search.native_eval import _role_prompt
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS
from tools.personal_memory import (
    semantic_memory_experiment as experiment,
    semantic_memory_matrix as matrix,
    semantic_memory_writeback as writeback,
)
from tools.personal_memory.external_history_run import Checkout, Environment, FormalEvaluation
from tools.personal_memory.semantic_memory_plan import (
    GROUPS,
    REPETITIONS,
    Cohort,
    Target,
    Task,
    arm_order,
)


def _sha(data):
    return hashlib.sha256(data.encode()).hexdigest()


COHORT = Path("experiment_plans/rsi-memory-v1/semantic-memory-factorial-v1/cohort.json")


def test_arm_schedule_balances_run_position():
    orders = [arm_order(i, r) for i in range(8) for r in range(REPETITIONS)]
    assert all(
        Counter(column) == dict.fromkeys(GROUPS, REPETITIONS)
        for column in zip(*orders, strict=True)
    )
    assert all(len(set(order)) == 8 for order in orders)


def test_run_refuses_partial_preflight_before_opening_the_backend(tmp_path, monkeypatch):
    record = tmp_path / "receipt.json"
    raw = canonical({"schema": experiment.RECEIPT_SCHEMA, "status": "controls_incomplete"})
    record.write_text(raw)

    def unexpected_backend(*args):
        pytest.fail("the live path opened before the exact preflight passed")

    monkeypatch.setattr(experiment, "_backend", unexpected_backend)
    monkeypatch.setattr(experiment, "load_cohort", lambda path: None)
    args = SimpleNamespace(cohort=COHORT, preflight_receipt=record, preflight_sha256=_sha(raw))
    with pytest.raises(ValueError, match="exact complete provider-free preflight"):
        experiment.run(args)


class FixtureBackend:
    @staticmethod
    def tree_sha256(workspace):
        return _sha((workspace / "converter.py").read_text())

    def checkout(self, environment, workspace, journal):
        workspace.mkdir()
        (workspace / "converter.py").write_text("rows = []\nfields = []\n")
        return Checkout(
            environment.image_id, environment.base_commit, self.tree_sha256(workspace), True, True
        )

    def evaluate_candidate(self, environment, workspace, journal):
        tree = self.tree_sha256(workspace)
        return FormalEvaluation(
            environment.instance_id,
            environment.image_id,
            environment.evaluator_spec_sha256,
            tree,
            True,
            True,
            _sha(environment.instance_id),
            False,
            True,
            "candidate",
        )

    def materialize_evaluated_source(self, environment, candidate, baseline, journal, result):
        (baseline / "converter.py").write_text((candidate / "converter.py").read_text())
        return "+rows = keep_order(rows)\n+fields = keep_empty(fields)\n"


def test_pipeline_uses_one_source_capture_and_shared_prefixes(tmp_path):
    source = Task(
        "fixture__converter-1", "fixture/converter", "a" * 40, 1, "Preserve converter output."
    )
    target = Task(
        "fixture__converter-2",
        source.repository,
        "b" * 40,
        2,
        "Preserve converter.py row order and empty fields.",
    )
    cohort = Cohort(
        {source.instance_id: source},
        (Target(target, (source.instance_id,), "fixture"),),
        {},
        _sha("plan"),
    )
    environments = {
        task.instance_id: Environment(
            task.instance_id,
            task.base_commit,
            _sha("image"),
            _sha(task.instance_id),
            _sha("rows = []\nfields = []\n"),
            _sha("controls"),
            False,
            True,
            True,
            True,
        )
        for task in cohort.tasks
    }
    calls = Counter()

    def solve(provider, workspace, question, role, memory, seconds):
        calls["solver"] += 1
        assert provider == "codex" and seconds > 0
        if question == source.question and role == "implementation":
            (workspace / "converter.py").write_text(
                "rows = keep_order(rows)\nfields = keep_empty(fields)\n"
            )
            (workspace / "test_discarded.py").write_text("# Ignored by fixture evaluator\n")
        return {
            **MODEL_SETTINGS["codex"],
            "role": role,
            "stdin_submitted": True,
            "completed": True,
            "owned_process_group_absent": True,
            "stdin_sha256": _sha(_role_prompt(question, role, memory)),
            "memory_sha256": _sha(memory),
        }

    def capture(question, source_diff, workspace):
        calls["capture"] += 1
        assert question == source.question and "+rows = keep_order(rows)" in source_diff
        assert not (workspace / "test_discarded.py").exists()
        lessons = [
            {
                "lesson": {
                    "schema": CAPTURE_SCHEMA_V2,
                    "invariant": f"Preserve {subject}.",
                    "concepts": [subject.replace(" ", "_")],
                    "affected_surfaces": ["converter.py"],
                    "trigger": "Converting input",
                    "verification_contexts": ["Round trip", "Empty row"],
                    "change_summary": f"Kept {subject}.",
                    "preserve": "Preserve options",
                    "do_not_apply_when": "Caller requests normalization",
                },
                "evidence": [{"source": "diff", "quote": quote}],
            }
            for subject, quote in (
                ("row order", "+rows = keep_order(rows)"),
                ("empty fields", "+fields = keep_empty(fields)"),
            )
        ]
        raw = canonical({"schema": writeback.SCHEMA, "lessons": lessons}).encode()
        return raw, {"completed": True, "owned_process_group_absent": True}

    def legacy(request, cwd):
        calls["legacy"] += 1
        return {"request_sha256": request.request_sha256, "decisions": []}, {"completed": True}

    def semantic(request, cwd):
        calls["semantic"] += 1
        assert any(item.kind == "code" for item in request.context.evidence)
        assert len(request.bank) in (1, 2)
        decisions = [
            {
                "memory_id": item.card.memory_id,
                "reason": "Relevant converter invariant",
                "action": "Check the behavior with an empty row",
                "rule_quote": item.card.invariant,
                "evidence": [{"evidence_id": "task", "quote": request.context.objective}],
            }
            for item in request.bank
        ]
        return canonical(
            {"request_sha256": request.request_sha256, "decisions": decisions}
        ).encode(), {"completed": True}

    output = tmp_path / "matrix"
    receipt = matrix.run_matrix(
        cohort,
        FixtureBackend(),
        environments,
        str.split,
        output,
        role_runner=solve,
        capture=capture,
        legacy_judge=legacy,
        semantic_judge=semantic,
    )
    assert receipt["status"] == "completed"
    assert calls == {"solver": 50, "capture": 1, "legacy": 6, "semantic": 6}
    assert len(json.loads((output / "frozen-banks.json").read_text())[source.instance_id]) == 2
    assert receipt["summary"]["contrasts"]["D2-C2"]["changed_input_known"] == 3
    assert receipt["summary"]["writeback_by_delivery_count"] == {"complete_blocks": 3, "mean": 0}
    results = {r["arm"]: r["roles"] for r in receipt["results"] if r["repeat"] == 1}
    for role in matrix.ROLES:
        assert results["A1"][role] == results["A2"][role]
        assert len(results["C1"][role]["cards"]) == 1
        assert results["D1"][role]["cards"] == results["C1"][role]["cards"]
        assert len(results["D2"][role]["cards"]) == 2
        assert results["D2"][role]["cards"][:1] == results["C2"][role]["cards"]
