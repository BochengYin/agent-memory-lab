"""Run a paired 2 × 4 memory study through the existing host-only benchmark evaluator."""

from __future__ import annotations

import hashlib
import shutil
import time
from dataclasses import replace
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    render_lessons_prompt,
    write_transferable_memory_card,
)
from tools.memory_rule_search.capture_admission import SourceCaptureEvidence
from tools.memory_rule_search.loop import digest
from tools.memory_rule_search.native_eval import _role_prompt, _write
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_eval import REVIEW_RESERVE_SECONDS, SOLVER_SECONDS
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS, run_role

from . import (
    semantic_memory_selection as semantic,
    semantic_memory_writeback as writeback,
    sequence_roles,
)
from .external_codex_roles import _issue_evidence, _public_code
from .nine_repo_sequence import CANDIDATE_LIMIT, POLICY
from .ranking import recall_ranked
from .retrieval import TaskContext, retrieve
from .semantic_memory_plan import DELIVERY_TOKENS, GROUPS, REPETITIONS, arm_order
from .v2 import from_card

ROLES = ("implementation", "review")
_EMPTY = Selection((), "")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _metadata(selection: Selection) -> list[dict]:
    return [
        {"id": card.memory_id, "sha256": card.content_sha256, "source": card.source_task_id}
        for card in selection.cards
    ]


def _terminal_failure(terminal: dict | None) -> None:
    if terminal is None:
        return
    cause = terminal.get("stop_cause")
    if (
        cause not in (None, "deadline")
        or terminal.get("owned_process_group_absent") is False
        or (cause is None and terminal.get("completed") is not True)
    ):
        raise RuntimeError(f"native role stopped: {cause or 'unverified completion'}")


def select_groups(
    context,
    question,
    bank,
    position,
    encode,
    *,
    legacy_judge=sequence_roles.judge,
    semantic_judge=None,
) -> tuple[dict[str, Selection], dict]:
    """One legacy judgment and one ordered semantic judgment per arm row and block."""
    chosen, audit = {}, {}
    for index, history in enumerate(
        (
            tuple(cards[0] for cards in bank if cards),
            tuple(card for cards in bank for card in cards),
        ),
        1,
    ):
        originals_by_id, records = {}, []
        for item in history:
            record = from_card(item.card, item.repository, "repository")
            issue = item.card.source_task_id.rsplit("-", 1)[1]
            record = replace(record, source=replace(record.source, task_id=f"seq-{issue}"))
            records.append(record)
            originals_by_id[record.memory_id] = item.card
        legacy_request = recall_ranked(records, context, policy=POLICY, limit=CANDIDATE_LIMIT)
        legacy_packet, legacy_audit, legacy_terminal = _EMPTY, [], None
        with TemporaryDirectory(prefix="semantic-matrix-legacy-") as temporary:
            if legacy_request.candidates:
                batch, legacy_terminal = legacy_judge(legacy_request, Path(temporary))
                _terminal_failure(legacy_terminal)
                if legacy_terminal is None or legacy_terminal.get("completed") is True:
                    try:
                        legacy_result = retrieve(legacy_request, batch, limit=1)
                    except ValueError:
                        legacy_audit = [{"status": "invalid_assessment"}]
                    else:
                        legacy_audit = legacy_result["audit"]
                        originals = tuple(
                            originals_by_id[item["memory_id"]] for item in legacy_result["selected"]
                        )
                        try:
                            body = render_lessons_prompt(originals, question)
                        except MemoryCardError:
                            legacy_audit.append({"status": "render_budget_exceeded"})
                        else:
                            if len(encode(body)) <= DELIVERY_TOKENS:
                                legacy_packet = Selection(originals, body)
                            else:
                                legacy_audit.append({"status": "render_budget_exceeded"})
        request = semantic.prepare(context, history, position)
        with TemporaryDirectory(prefix="semantic-matrix-semantic-") as temporary:
            selected = semantic.select(
                request,
                Path(temporary),
                encode,
                token_budget=DELIVERY_TOKENS,
                assess=semantic_judge,
                task_text=question,
            )
        _terminal_failure(selected.terminal)
        chosen.update(
            {
                f"A{index}": _EMPTY,
                f"B{index}": legacy_packet,
                f"C{index}": selected.one,
                f"D{index}": selected.many,
            }
        )
        audit[str(index)] = {
            "bank": [item.card.memory_id for item in history],
            "legacy_request_sha256": legacy_request.request_sha256,
            "legacy_audit": legacy_audit,
            "legacy_terminal": legacy_terminal,
            "semantic_request_sha256": selected.request_sha256,
            "semantic_status": selected.status,
            "semantic_decisions": selected.decisions,
            "semantic_terminal": selected.terminal,
        }
    return chosen, audit


def _probe_context(task, base: Path) -> TaskContext:
    objective, issue = _issue_evidence(task.question, task.instance_id)
    # Code excerpts depend only on the current task, never on a particular arm's bank.
    return TaskContext(
        task.repository,
        f"seq-{task.instance_id.rsplit('-', 1)[1]}",
        task.base_commit,
        objective,
        issue + _public_code(base.resolve(), task.question, ()),
    )


def _workspace_checkout(backend, environment, workspace, journal) -> None:
    receipt = backend.checkout(environment, workspace, journal)
    if (
        receipt.image_id != environment.image_id
        or receipt.base_commit != environment.base_commit
        or receipt.public_tree_sha256 != environment.base_tree_sha256
        or not receipt.base_only
        or not receipt.owned_absence
        or backend.tree_sha256(workspace) != environment.base_tree_sha256
    ):
        raise ValueError("solver checkout differs from isolated controls")


def solve(task, environment, backend, workspace, packet, journal, *, role_runner=run_role) -> dict:
    body_sha = _sha(packet.body)
    metadata = _metadata(packet)
    expected = {role: _sha(_role_prompt(task.question, role, packet.body)) for role in ROLES}
    _write(
        journal / "input.json",
        {
            "base_tree_sha256": environment.base_tree_sha256,
            "memory_sha256": body_sha,
            "stdin_sha256": expected,
            "cards": metadata,
        },
    )
    start = time.monotonic()
    terminals = {}
    for role in ROLES:
        available = SOLVER_SECONDS - (time.monotonic() - start)
        seconds = (
            min(available, SOLVER_SECONDS - REVIEW_RESERVE_SECONDS)
            if role == "implementation"
            else available
        )
        if seconds <= 0:
            return {
                "target": None,
                "regression": None,
                "status": "solver_deadline",
                "roles": terminals,
            }
        terminal = role_runner("codex", workspace, task.question, role, packet.body, seconds)
        _write(journal / f"{role}.json", terminal)
        _terminal_failure(terminal)
        if (
            terminal.get("stdin_sha256") != expected[role]
            or terminal.get("memory_sha256") != body_sha
            or terminal.get("stdin_submitted") is not True
            or terminal.get("role") != role
            or terminal.get("owned_process_group_absent") is not True
            or any(terminal.get(key) != value for key, value in MODEL_SETTINGS["codex"].items())
        ):
            raise ValueError("solver terminal does not prove exact input and cleanup")
        terminals[role] = {
            "stdin_sha256": expected[role],
            "cards": metadata,
            "tokens": terminal.get("tokens"),
            "elapsed_seconds": terminal.get("elapsed_seconds"),
            "thread_sha256s": terminal.get("thread_sha256s"),
        }
        if terminal.get("completed") is not True:
            return {
                "target": None,
                "regression": None,
                "status": "solver_deadline",
                "roles": terminals,
            }
    tree = backend.tree_sha256(workspace)
    evaluation = backend.evaluate_candidate(environment, workspace, journal / "evaluation")
    if (
        evaluation.instance_id != task.instance_id
        or evaluation.image_id != environment.image_id
        or evaluation.evaluator_spec_sha256 != environment.evaluator_spec_sha256
        or evaluation.candidate_tree_sha256 != tree
        or backend.tree_sha256(workspace) != tree
        or evaluation.provider_called is not False
        or evaluation.owned_absence is not True
        or evaluation.mode != "candidate"
    ):
        raise ValueError("candidate evaluation is not bound to the same workspace and evaluator")
    return {
        "status": "evaluated",
        "target": evaluation.target,
        "regression": evaluation.regression,
        "evaluation_sha256": evaluation.receipt_sha256,
        "candidate_tree_sha256": tree,
        "roles": terminals,
    }


def capture_source(
    task, environment, backend, journal, *, role_runner=run_role, capture=writeback.capture
) -> tuple[semantic.HistoricalLesson, ...]:
    """Solve each source once and admit one common bundle before any target is run."""
    with TemporaryDirectory(prefix="external-history-candidate-") as temporary:
        base, workspace = Path(temporary) / "base", Path(temporary) / "repository"
        _workspace_checkout(backend, environment, workspace, journal)
        shutil.copytree(workspace, base, symlinks=True)
        result = solve(
            task, environment, backend, workspace, _EMPTY, journal, role_runner=role_runner
        )
        _write(journal / "result.json", result)
        if result["target"] is not True or result["regression"] is not True:
            _write(journal / "writeback.json", {"status": "source_not_dual_pass"})
            return ()
        diff = backend.materialize_evaluated_source(environment, workspace, base, journal, result)
        if diff is None:
            _write(journal / "writeback.json", {"status": "public_diff_empty_or_out_of_budget"})
            return ()
        evaluated_tree = backend.tree_sha256(base)
        raw, terminal = capture(task.question, diff, base)
        _write(journal / "capture.json", terminal)
        _terminal_failure(terminal)
        unchanged = (
            backend.tree_sha256(workspace) == result["candidate_tree_sha256"]
            and backend.tree_sha256(base) == evaluated_tree
        )
        if not unchanged:
            raise ValueError("read-only capture modified the source candidate")
        source_run = digest({"evaluation": result["evaluation_sha256"], "capture": terminal})
        evidence = SourceCaptureEvidence(
            task.instance_id,
            f"semantic-source:{source_run}",
            task.base_commit,
            "first_try_success",
            True,
            True,
            terminal.get("owned_process_group_absent") is True,
            unchanged,
            terminal.get("completed") is True,
            digest(
                {
                    "evaluation": result["evaluation_sha256"],
                    "tree": result["candidate_tree_sha256"],
                    "evaluated_tree": evaluated_tree,
                    "diff_sha256": _sha(diff),
                    "capture": terminal,
                }
            ),
        )
        admitted = writeback.admit_lessons(raw, evidence, issue=task.question, public_diff=diff)
        for index, card in enumerate(admitted.cards, 1):
            write_transferable_memory_card(journal.resolve(), f"card-{index:03d}.json", card)
        _write(journal / "writeback.json", admitted.metadata())
        return tuple(
            semantic.HistoricalLesson(task.repository, task.position, card)
            for card in admitted.cards
        )


def summarize(results: list[dict]) -> dict:
    blocks = {}
    for entry in results:
        blocks.setdefault((entry["task"], entry["repeat"]), {})[entry["arm"]] = entry

    def per_arm(arm):
        rows = [row for row in results if row["arm"] == arm]
        return {
            metric: {
                "pass": sum(row[metric] is True for row in rows),
                "fail": sum(row[metric] is False for row in rows),
                "unknown": sum(row[metric] is None for row in rows),
            }
            for metric in ("target", "regression")
        }

    def comparison(reference, candidate):
        counts = {
            "wins": 0,
            "losses": 0,
            "ties": 0,
            "unknown": 0,
            "changed_input_known": 0,
            "changed_input_wins": 0,
            "changed_input_losses": 0,
        }
        for block in blocks.values():
            left, right = block[reference], block[candidate]
            if left["target"] is None or right["target"] is None:
                counts["unknown"] += 1
                continue
            direction = (
                "ties"
                if left["target"] == right["target"]
                else "wins"
                if right["target"]
                else "losses"
            )
            counts[direction] += 1
            if any(
                left["roles"][role]["stdin_sha256"] != right["roles"][role]["stdin_sha256"]
                for role in ROLES
            ):
                counts["changed_input_known"] += 1
                if direction != "ties":
                    counts[f"changed_input_{direction}"] += 1
        return counts

    def interaction(groups):
        estimates = []
        for block in blocks.values():
            one_left, one_right, multi_left, multi_right = [
                block[group]["target"] for group in groups
            ]
            if all(type(value) is bool for value in (one_left, one_right, multi_left, multi_right)):
                estimates.append((multi_right - multi_left) - (one_right - one_left))
        return {"complete_blocks": len(estimates), "mean": fmean(estimates) if estimates else None}

    contrasts = (
        ("A1", "A2"),
        ("A1", "B1"),
        ("A1", "C1"),
        ("A1", "D1"),
        ("A2", "B2"),
        ("A2", "C2"),
        ("A2", "D2"),
        ("B1", "C1"),
        ("B2", "C2"),
        ("C1", "D1"),
        ("C2", "D2"),
        ("B1", "B2"),
        ("C1", "C2"),
        ("D1", "D2"),
        ("B1", "D2"),
    )
    return {
        "arms": {arm: per_arm(arm) for arm in GROUPS},
        "contrasts": {f"{right}-{left}": comparison(left, right) for left, right in contrasts},
        "writeback_by_semantic_selection": interaction(("B1", "C1", "B2", "C2")),
        "writeback_by_delivery_count": interaction(("C1", "D1", "C2", "D2")),
    }


def run_matrix(
    cohort,
    backend,
    environments,
    encode,
    output,
    *,
    role_runner=run_role,
    capture=writeback.capture,
    semantic_judge=None,
    legacy_judge=sequence_roles.judge,
):
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    results = []
    try:
        bank = {}
        for task in cohort.sources.values():
            source_output = output / "sources" / task.instance_id
            source_output.mkdir(parents=True, exist_ok=False)
            bank[task.instance_id] = capture_source(
                task,
                environments[task.instance_id],
                backend,
                source_output,
                role_runner=role_runner,
                capture=capture,
            )
        _write(
            output / "frozen-banks.json",
            {
                source: [item.card.content_sha256 for item in cards]
                for source, cards in bank.items()
            },
        )
        for index, target in enumerate(cohort.targets):
            task, history = target.task, tuple(bank[source] for source in target.sources)
            environment = environments[task.instance_id]
            target_output = output / "targets" / task.instance_id
            target_output.mkdir(parents=True, exist_ok=False)
            with TemporaryDirectory(prefix="external-history-candidate-") as temporary:
                base = Path(temporary) / "repository"
                _workspace_checkout(backend, environment, base, target_output)
                context = _probe_context(task, base)
                for repeat in range(REPETITIONS):
                    block = target_output / f"repeat-{repeat + 1:02d}"
                    block.mkdir(exist_ok=False)
                    selections, audit = select_groups(
                        context,
                        task.question,
                        history,
                        task.position,
                        encode,
                        legacy_judge=legacy_judge,
                        semantic_judge=semantic_judge,
                    )
                    _write(
                        block / "selections.json",
                        {
                            "audit": audit,
                            "arms": {arm: _metadata(packet) for arm, packet in selections.items()},
                        },
                    )
                    for arm in arm_order(index, repeat):
                        journal = block / arm
                        journal.mkdir(exist_ok=False)
                        with TemporaryDirectory(prefix="external-history-candidate-") as attempt:
                            workspace = Path(attempt) / "repository"
                            _workspace_checkout(backend, environment, workspace, journal)
                            result = solve(
                                task,
                                environment,
                                backend,
                                workspace,
                                selections[arm],
                                journal,
                                role_runner=role_runner,
                            )
                        entry = {
                            "task": task.instance_id,
                            "repeat": repeat + 1,
                            "arm": arm,
                            **result,
                        }
                        _write(journal / "result.json", entry)
                        results.append(entry)
    except (Exception, KeyboardInterrupt) as error:
        _write(
            output / "receipt.json",
            {"status": "interrupted", "error_type": type(error).__name__, "results": results},
        )
        raise
    receipt = {"status": "completed", "results": results, "summary": summarize(results)}
    _write(output / "receipt.json", receipt)
    return receipt
