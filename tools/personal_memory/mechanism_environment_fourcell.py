"""Four fresh cells in a verified Python environment with full public check journals."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    read_transferable_memory_card, render_lessons_prompt,
)
from tools.memory_rule_search import repo_matrix, repo_pair
from tools.memory_rule_search.loop import digest
from tools.memory_rule_search.native_eval import _sha, _write
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_eval import ROOT, _case

from . import mechanism_native as base
from .external_history_run import _lock
from .mechanism_protocol_bindings import PROTOCOL_SHA256
from .mechanism_environment_bindings import EnvironmentBindings as ProtocolBindings

SCHEMA = "personal-memory/four-cell-environment/v1"
ENVIRONMENT = Path("artifacts/memory-rule-search/mechanism-boundary-env-fourcell-20261127-001/environment/manifest.json")
PREVIOUS_CLOSED = Path("artifacts/memory-rule-search/mechanism-boundary-fourcell-20261127-001/execution-001/closed.json")
PREVIOUS_CLOSED_SHA = "d159b3d6941c2af6f85cc637220000434b0f9196892f5ab1c536e64b10c22f7f"
CELLS = (
    ("incumbent_none", "incumbent", "none"),
    ("candidate_memory", "candidate", "memory"),
    ("candidate_none", "candidate", "none"),
    ("incumbent_memory", "incumbent", "memory"),
)
BASE_PLAN = Path("artifacts/memory-rule-search/mechanism-native-rsi-20261126-001/prepare-003/plan.json")
BASE_SHA = "97cdbcce69af24897eb445731eeefb62ada5cf7c75c8c9af35704c67ffbbe7a4"
PROPOSAL = Path("artifacts/memory-rule-search/failure-driven-rsi-proposal-20261127-001/proposal.json")
PROPOSAL_SHA = "9fb0b5ea48d3a904abc9b072cb8bb049ff43cdd9593565ca78d9b47626b28c75"
CASE_ID = "xarray/codex/rel-7220"


def _ref(path):
    path = Path(path).absolute()
    return {"path": str(path.relative_to(ROOT)), "sha256": _sha(path.read_bytes())}


def _pinned(ref):
    return base.repo_pair_absence._metadata(ROOT / ref["path"], digest=ref["sha256"])


def _sources():
    paths = (Path(__file__), Path(__file__).with_name("mechanism_environment_bindings.py"),
             Path(__file__).with_name("mechanism_protocol_bindings.py"),
             Path(__file__).with_name("validation_evidence_v2.py"),
             Path(__file__).with_name("full_validation_projection.py"),
             ROOT / "tools/memory_rule_search/repo_failure_diagnostics.py",
             ROOT / "tools/memory_rule_search/repo_failure_diagnostics_full.py",
             ROOT / ENVIRONMENT)
    return {str(path.relative_to(ROOT)): _sha(path.read_bytes()) for path in paths}


def _protocol(proposal):
    path = ROOT / proposal["prompt"]["path"]
    raw = path.read_bytes()
    if _sha(raw) != proposal["prompt"]["sha256"] or _sha(raw) != PROTOCOL_SHA256:
        raise ValueError("approved protocol bytes differ")
    return raw.decode("utf-8")


def _selection(proposal, question, arm):
    pin = proposal["original_card"]
    path = ROOT / pin["card_path"]
    if _sha(path.read_bytes()) != pin["card_raw_sha256"]:
        raise ValueError("original source card bytes changed")
    card = read_transferable_memory_card(path.parent, path.name)
    if (card.memory_id != pin["memory_id"] or card.content_sha256 != pin["card_content_sha256"]
            or card.source_task_id != "exp-6461" or not card.source_target_passed
            or not card.source_regression_passed):
        raise ValueError("original admitted card identity differs")
    return Selection((card,), render_lessons_prompt((card,), question)) if arm == "memory" else Selection((), "")


def _case_material(frozen):
    spec, question, public = _case("xarray", "rel-7220")
    row = next(row for row in frozen["cases"] if row["case_id"] == CASE_ID)
    if any(row[key] != value for key, value in public.items()):
        raise ValueError("public task identity differs from the frozen source inventory")
    return spec, question, row


def prepare(authorization_path, output):
    authorization_path = Path(authorization_path).absolute()
    authority = base._read(authorization_path)
    if (authority.get("schema") != "personal-memory/four-cell-env-authorization/v1"
            or authority.get("provider") != "codex" or authority.get("approved") is not True
            or authority.get("cells") != [cell[0] for cell in CELLS]):
        raise ValueError("the actual approved four-cell authorization is required")
    proposal = _pinned({"path": str(PROPOSAL), "sha256": PROPOSAL_SHA})
    frozen = _pinned({"path": str(BASE_PLAN), "sha256": BASE_SHA})
    base._assert_pins(frozen)
    protocol = _protocol(proposal)
    _, question, row = _case_material(frozen)
    control = frozen["controls"][CASE_ID]
    output = repo_pair._new_output(Path(output))
    previews = output / "prompts"
    previews.mkdir()
    cells = []
    for cell_id, variant, arm in CELLS:
        body = protocol if variant == "candidate" else ""
        selection = _selection(proposal, question, arm)
        binding = ProtocolBindings(body, output / "unused-preview" / cell_id / "validation",
                                   environment_manifest=ROOT / ENVIRONMENT)
        exposure = binding.packet_evidence(base.PACKET_POLICY, selection, question)
        prompts = {}
        for role in repo_pair.ROLES:
            path = previews / f"{cell_id}-{role}.txt"
            from tools.memory_rule_search.repo_failure_diagnostics import _write_local

            # JSON holds the exact public input text, without evaluator data.
            _write_local(path, {"role": role, "input": binding.role_prompt(question, role, selection.body)})
            prompts[role] = _ref(path)
        condition_sha = digest({"packet_policy": base.PACKET_POLICY, "protocol_sha256": _sha(body.encode())})
        native = {"model": frozen["model"], "evaluation_seconds": 180,
                  "policies": {arm: base.PACKET_POLICY}, "policy_sha256s": {arm: condition_sha},
                  "source_runner_pins": frozen["source_runner_pins"]}
        case = {**row, "base_tree_sha256": control["base_tree_sha256"],
                "baseline_commitments": control["checks"]["commitments"], "exposure": {arm: exposure}}
        cells.append({"cell_id": cell_id, "protocol": variant, "arm": arm,
                      "protocol_sha256": _sha(body.encode()), "native_plan": native, "case": case,
                      "role_prompt_refs": prompts})
    plan = {"schema": SCHEMA, "authorization": _ref(authorization_path),
            "proposal": {"path": str(PROPOSAL), "sha256": PROPOSAL_SHA},
            "base_plan": {"path": str(BASE_PLAN), "sha256": BASE_SHA}, "source_pins": _sources(),
            "model": frozen["model"], "solver_seconds": 900, "review_reserve_seconds": 240,
            "evaluation_seconds": 180, "cells": cells,
            "baseline_policy": "sealed untouched evaluator controls reused only for source/evaluator binding; all four coding T/R fresh",
            "original_card": proposal["original_card"], "capture_new_cards": False,
            "regression": "observation_only", "credit_stop": "global_on_confirmed_credit_exhaustion",
            "development_only": True, "environment": _ref(ROOT / ENVIRONMENT),
            "previous_completed": {"path": str(PREVIOUS_CLOSED), "sha256": PREVIOUS_CLOSED_SHA},
            "common_equipment": "same verified Python, read-only public runtime and complete trusted public verification journaling in all cells"}
    validate(plan)
    _write(output / "plan.json", plan)
    _write(output / "closed.json", {"schema": SCHEMA, "status": "metadata_prepared", "provider_calls": 0,
                                    "plan_sha256": _sha((output / "plan.json").read_bytes())})
    return plan


def validate(plan):
    if (plan["schema"] != SCHEMA or plan["source_pins"] != _sources()
            or plan["environment"] != _ref(ROOT / ENVIRONMENT)
            or plan["previous_completed"] != {"path": str(PREVIOUS_CLOSED), "sha256": PREVIOUS_CLOSED_SHA}
            or plan["base_plan"] != {"path": str(BASE_PLAN), "sha256": BASE_SHA}
            or plan["proposal"] != {"path": str(PROPOSAL), "sha256": PROPOSAL_SHA}
            or plan["capture_new_cards"] is not False
            or (plan["solver_seconds"], plan["review_reserve_seconds"], plan["evaluation_seconds"]) != (900, 240, 180)):
        raise ValueError("four-cell source or experimental settings changed")
    authority = _pinned(plan["authorization"])
    if authority.get("approved") is not True or authority.get("cells") != [row[0] for row in CELLS]:
        raise ValueError("four-cell authorization differs")
    frozen, proposal = _pinned(plan["base_plan"]), _pinned(plan["proposal"])
    previous = _pinned(plan["previous_completed"])
    if previous["status"] != "completed":
        raise ValueError("previous epoch must be completed, never resumed")
    from .mechanism_environment_bindings import verify_environment
    verify_environment(_pinned(plan["environment"]))
    base._assert_pins(frozen)
    if plan["model"] != frozen["model"]:
        raise ValueError("native model differs from the approved baseline")
    spec, question, row = _case_material(frozen)
    protocol = _protocol(proposal)
    control = frozen["controls"][CASE_ID]
    if [(c["cell_id"], c["protocol"], c["arm"]) for c in plan["cells"]] != list(CELLS):
        raise ValueError("four-cell identity/order differs")
    for cell in plan["cells"]:
        arm = cell["arm"]
        body = protocol if cell["protocol"] == "candidate" else ""
        binding = ProtocolBindings(body, ROOT / "artifacts/memory-rule-search/unused/validation",
                                   environment_manifest=ROOT / ENVIRONMENT)
        selection = _selection(proposal, question, arm)
        expected_case = {**row, "base_tree_sha256": control["base_tree_sha256"],
                         "baseline_commitments": control["checks"]["commitments"],
                         "exposure": {arm: binding.packet_evidence(base.PACKET_POLICY, selection, question)}}
        expected_native = {"model": frozen["model"], "evaluation_seconds": 180,
                           "policies": {arm: base.PACKET_POLICY},
                           "policy_sha256s": {arm: digest({"packet_policy": base.PACKET_POLICY,
                                                          "protocol_sha256": _sha(body.encode())})},
                           "source_runner_pins": frozen["source_runner_pins"]}
        if (cell["case"] != expected_case or cell["native_plan"] != expected_native
                or cell["protocol_sha256"] != _sha(body.encode())):
            raise ValueError("four-cell public input or protocol condition changed")
        if set(cell["role_prompt_refs"]) != set(repo_pair.ROLES):
            raise ValueError("both exact role prompt previews are required")
        for role, ref in cell["role_prompt_refs"].items():
            prompt = _pinned(ref)
            if prompt != {"role": role, "input": binding.role_prompt(question, role, selection.body)}:
                raise ValueError("stored role preview differs from the actual native input")
    for arm in ("none", "memory"):
        pair = [c for c in plan["cells"] if c["arm"] == arm]
        for role in repo_pair.ROLES:
            before, after = [c["case"]["exposure"][arm][role] for c in pair]
            if before["stdin_sha256"] == after["stdin_sha256"] or before["sha256"] != after["sha256"]:
                raise ValueError("protocol change must alter actual stdin and preserve original memory bytes")
    return frozen, proposal, spec, question


def decide(cells):
    by_id = {cell["cell_id"]: cell for cell in cells}
    if len(by_id) != len(cells) or not set(by_id) <= {c[0] for c in CELLS}:
        raise ValueError("duplicate or unexpected four-cell result")
    targets = {}
    for name, _, _ in CELLS:
        row = by_id.get(name, {})
        valid = (row.get("status") == "scored" and row.get("owned_absence_verified") is True
                 and row.get("credit_stop") is False)
        targets[name] = row.get("target") if valid else None
    known = len(by_id) == 4 and all(type(value) is bool for value in targets.values())
    if known:
        adopt = (targets["candidate_memory"] and not targets["incumbent_memory"]
                 and not (targets["incumbent_none"] and not targets["candidate_none"]))
        adoption = "adopt_development_candidate" if adopt else "retain_incumbent"
    else:
        adoption = "inconclusive"
    m, n = targets["candidate_memory"], targets["candidate_none"]
    memory = ("gain" if m and not n else "reverse" if n and not m else "tie") if (
        type(m) is bool and type(n) is bool) else "unknown"
    return {"protocol_adoption": adoption, "memory_benefit": memory,
            "targets": targets, "all_four_T_known": known, "regression_used_for_adoption": False,
            "production_promoted": False}


def run(plan_path, plan_sha256, output):
    plan = base.repo_pair_absence._metadata(Path(plan_path), digest=plan_sha256)
    frozen, proposal, spec, question = validate(plan)
    cells, status, error, active = [], "completed", None, None
    root = Path(output).absolute()
    with ExitStack() as stack:
        stack.enter_context(_lock(base.GUARD))
        stack.enter_context(_lock(base.GUARD / "campaign"))
        root = repo_pair._new_output(root)
        _write(root / "request.json", {"schema": SCHEMA, "plan_sha256": plan_sha256,
                                      "plan_path": str(Path(plan_path).absolute().relative_to(ROOT)),
                                      "os_pid": os.getpid(), "started_at_utc": base._now()})
        (root / "cells").mkdir()
        prior = _pinned(plan["previous_completed"])
        threads = {thread for cell in prior["cells"] for role in cell["roles"].values()
                   for thread in role["thread_sha256s"]}
        try:
            for cell in plan["cells"]:
                active = cell["cell_id"]
                if (base.GUARD / "credit-stop.json").exists() or (root / "credit-stop.json").exists():
                    raise base.NativeStop("stopped_credit_exhausted")
                for sig in (signal.SIGINT, signal.SIGTERM):
                    signal.signal(sig, base._interrupted)
                validate(plan)
                parent = root / "cells" / active
                parent.mkdir()
                (parent / "xarray").mkdir()
                arm, row = cell["arm"], cell["case"]
                directory = parent / "xarray" / arm
                selection = _selection(proposal, question, arm)
                body = _protocol(proposal) if cell["protocol"] == "candidate" else ""
                binding = ProtocolBindings(body, directory / "validation", credit_root=root,
                                           environment_manifest=ROOT / ENVIRONMENT)
                base._progress(root, phase="cell_starting", cell_id=active, protocol=cell["protocol"], arm=arm,
                               completed_cells=len(cells))
                result = binding.arm(cell["native_plan"], row, spec, question, arm, selection,
                                     frozen["controls"][CASE_ID]["checks"], directory)
                for terminal in result["roles"]:
                    base._credit(root, terminal, raise_stop=False)
                audit = binding.audit_arm(parent, cell["native_plan"], row, arm, result, selection, question)
                audit = base._enrich_audit(audit, directory)
                for role in result["roles"]:
                    for thread in role["thread_sha256s"]:
                        if thread in threads:
                            raise ValueError("native sessions are shared across independently reset cells")
                        threads.add(thread)
                evidence_paths = [directory / "evaluation/diagnostics-receipt.json",
                                  directory / "evaluation/diagnostics.json"]
                evidence_paths += list((directory / "validation").glob("*-validation.json"))
                evidence_paths += [p for p in (directory / "verification").rglob("*") if p.is_file()]
                if any(p.is_symlink() for p in evidence_paths):
                    raise ValueError("verification evidence must not be a symlink")
                audit["evidence_pins"].update({str(path): _sha(path.read_bytes())
                                                for path in evidence_paths if path.is_file()})
                summary = {**audit, "cell_id": active, "protocol": cell["protocol"],
                           "arm": arm, "directory": str(directory.relative_to(ROOT))}
                _write(directory / "independent-audit.json", summary)
                cells.append(summary)
                base._progress(root, phase="cell_closed", cell_id=active, target=summary["target"],
                               regression=summary["regression"], status=summary["status"], completed_cells=len(cells))
                active = None
                if audit["credit_stop"]:
                    raise base.NativeStop("stopped_credit_exhausted")
                validate(plan)
        except base.NativeStop as exc:
            status = str(exc)
        except (Exception, SystemExit) as exc:
            status = "stopped_credit_exhausted" if (root / "credit-stop.json").exists() else "stopped_execution_exception"
            error = type(exc).__name__
        finally:
            for process in tuple(base._ACTIVE_PROCESSES):
                base._kill_owned(process)
        decision = decide(cells)
        if status != "completed":
            decision["protocol_adoption"] = "inconclusive"
        closed = {"schema": SCHEMA, "plan_sha256": plan_sha256, "status": status, "error_type": error,
                  "cells": cells, "active_or_partial_cell": active, "decision": decision,
                  "new_cards_written": 0, "production_promoted": False,
                  "controller_os_wait": "external_observer_required"}
        _write(root / "closed.json", closed)
        base._progress(root, phase="controller_closed", status=status, completed_cells=len(cells),
                       decision=decision, error_type=error)
    return int(status != "completed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("--authorization", type=Path, required=True)
    prepare_parser.add_argument("--output", type=Path, required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--plan", type=Path, required=True)
    run_parser.add_argument("--plan-sha256", required=True)
    run_parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.authorization, args.output)
        return 0
    return run(args.plan, args.plan_sha256, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
