"""Additional closed-loop Xarray prompt RSI, stopping at verified formal-T benefit."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import os
from pathlib import Path
import re
import signal
from types import FunctionType

from . import mechanism_prompt_round as prior

ROOT = prior.ROOT
SCHEMA = prior.SCHEMA
CELLS = prior.CELLS
ROUND_LIMIT = 100
ARTIFACTS = Path("artifacts/memory-rule-search")
CAMPAIGN = ARTIFACTS / "mechanism-rsi-until-tgain-or-100-20261128-001"
AUTHORIZATION = CAMPAIGN / "authorization.json"
AUTHORIZATION_SHA = "c206a0445b167de34da4f3f4d5e70019d380be270711260e5c067d1b909ec670"
AUTHORIZATION_SCHEMA = "personal-memory/prompt-rsi-extended-authorization/v1"
PREVIOUS = prior.CAMPAIGN
PREVIOUS_SEAL = PREVIOUS / "delivery-seal-001.json"
PREVIOUS_SEAL_SHA = "ceebf3d9051551ec7876c587aeba496996a6065828568d1cc9a71a63d2598107"
PREVIOUS_REPORT = PREVIOUS / "final-reporting-002/receipt.json"
PREVIOUS_REPORT_SHA = "7c6c2b5c5193de0d6e41c72a72d0c20ca193329cab86e33e0be5d4e9a6ff34ff"
PREVIOUS_AUDIT = PREVIOUS / "final-audit-001/evidence.json"
PREVIOUS_AUDIT_SHA = "128cbaab7e35109c6f86de87f705dcf85e29cb2cb64d9dec887e91bca348d70d"
ORIGIN_CLOSED_SHA = "b0852ba848b640fa73e0dcf03acbbac4443dad3535431fcdd7d7e4c5a27e11a6"
ORIGIN_PROOF_SHA = "dae9b1d022207a902608dcfd516ea7f6ae6dfc12142e4ad55d64363fc8371987"
EMPTY = prior._sha(b"")
HASH = re.compile(r"[0-9a-f]{64}\Z")
PREPARATION = re.compile(r"prepare-[0-9]{3}\Z")
PROPOSAL_ROUND = re.compile(r"round-[0-9]{3}\Z")
REVISION = re.compile(r"revision-[0-9]{3}\Z")
BENEFIT = "adopt_development_candidate"
STOP_POLICY = {"all_four_formal_T_known": True, "candidate_memory_T": True, "incumbent_memory_T": False,
               "independent_closed_round_required": True, "no_NONE_regression": True}


@dataclass(frozen=True)
class VerifiedRound:
    closed_ref: dict
    closure_ref: dict
    closed: dict
    plan: dict


def _reference(path, pin):
    return {"path": str(path), "sha256": pin}


def _round_path(number):
    if type(number) is not int or not 1 <= number <= ROUND_LIMIT:
        raise ValueError("round number is outside the user's 100 additional rounds")
    return CAMPAIGN / "rounds" / f"round-{number:03d}"


def _environment_path(number):
    return _round_path(number) / "environment/manifest.json"


def _ordinary(path):
    path = Path(path).absolute()
    if not path.is_relative_to(ROOT / ARTIFACTS) or path.resolve() != path:
        raise ValueError("expected a canonical ordinary campaign artifact")
    return path


def _ref(path):
    path = _ordinary(path)
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("a bounded ordinary artifact file is required")
    return _reference(path.relative_to(ROOT), prior._sha(path.read_bytes()))


def _pinned(ref, *, exact=None):
    if exact is not None and ref.get("path") != str(exact):
        raise ValueError("pinned reference is outside the expected experiment path")
    if not isinstance(ref.get("sha256"), str) or not HASH.fullmatch(ref["sha256"]):
        raise ValueError("an exact lowercase SHA-256 pin is required")
    return prior.base.repo_pair_absence._metadata(_ordinary(ROOT / ref["path"]), digest=ref["sha256"])


def _authority(ref):
    if ref != _reference(AUTHORIZATION, AUTHORIZATION_SHA):
        raise ValueError("the pinned user authorization for the additional rounds is required")
    value = _pinned(ref, exact=AUTHORIZATION)
    if (value.get("schema") != AUTHORIZATION_SCHEMA or value.get("approved") is not True
            or value.get("provider") != "codex"
            or any(type(value.get(key)) is not int or value[key] != count for key, count in {
                "round_limit": ROUND_LIMIT, "cells_per_round": 4, "max_primary_cells": 400,
                "max_native_roles": 800, "native_provider_limit": 1,
            }.items())
            or value.get("stop_benefit") != STOP_POLICY
            or value.get("target_case") != prior.CASE_ID or value.get("source_card_task") != "exp-6461"
            or any(value.get(key) is not True for key in (
                "already_started_cells_never_retried", "formal_T_decides_adoption", "R_observation_only",
                "candidate_frozen_before_each_round", "no_new_card_writeback",
                "credit_exhaustion_stops_entire_campaign", "same_environment_model_and_budget"))
            or value.get("completed_predecessor_seal") != _reference(PREVIOUS_SEAL, PREVIOUS_SEAL_SHA)
            or value.get("completed_predecessor_report") != _reference(PREVIOUS_REPORT, PREVIOUS_REPORT_SHA)):
        raise ValueError("the authorized additional-round scope differs")
    return value


def _sources():
    legacy = prior._sources()
    own = Path(__file__)
    return {**legacy, str(own.relative_to(ROOT)): prior._sha(own.read_bytes())}


def _credit_open(execution=None):
    markers = [prior.base.GUARD / "credit-stop.json", ROOT / CAMPAIGN / "credit-stop.json"]
    if execution is not None:
        markers.append(Path(execution) / "credit-stop.json")
    if any(path.exists() or path.is_symlink() for path in markers):
        raise prior.base.NativeStop("stopped_credit_exhausted")


def _protocol(proposal, variant):
    path = _proposal_path(proposal["round"], proposal.get("revision", 1)).with_name(f"{variant}.txt")
    ref = proposal["protocols"][variant]
    if ref.get("path") != str(path) or _ref(ROOT / path) != ref:
        raise ValueError("the exact local round protocol must match its frozen reference")
    return prior._protocol(proposal, variant)


def _threads(closed):
    result = []
    for cell in closed["cells"]:
        for role in cell["roles"].values():
            for thread in role["thread_sha256s"]:
                if not HASH.fullmatch(thread):
                    raise ValueError("invalid historical native session identifier")
                result.append(thread)
    if len(set(result)) != len(result):
        raise ValueError("an actual native session is shared in a closed round")
    return set(result)


def _verified_round(round_dir, number, *, anchor=None):
    execution = round_dir / "execution-001"
    closed_ref = _ref(ROOT / execution / "closed.json")
    closure_ref = _ref(ROOT / execution / "controller-closure.json")
    request_ref = _ref(ROOT / execution / "request.json")
    if anchor is not None and (anchor["actual_closed"] != closed_ref
                              or anchor["controller_closure"] != closure_ref
                              or anchor["actual_request"] != request_ref):
        raise ValueError("the sealed ten-round predecessor bytes changed")
    closed, closure, request = map(_pinned, (closed_ref, closure_ref, request_ref))
    plan_path = Path(request["plan_path"])
    plan_ref = _reference(plan_path, request["plan_sha256"])
    if (plan_path.parent.parent != round_dir or plan_path.name != "plan.json"
            or not PREPARATION.fullmatch(plan_path.parent.name)
            or (anchor is not None and anchor["actual_plan"] != plan_ref)
            or request["schema"] != SCHEMA or closed["schema"] != SCHEMA
            or closed["status"] != "completed" or closed["active_or_partial_cell"] is not None
            or closed["error_type"] is not None or closed["new_cards_written"] != 0
            or closed["production_promoted"] is not False
            or closure["closed_sha256"] != closed_ref["sha256"]
            or closure["request_sha256"] != request_ref["sha256"]
            or closure["plan_path"] != request["plan_path"]
            or closure["plan_sha256"] != request["plan_sha256"]
            or closed["plan_sha256"] != request["plan_sha256"]
            or closure["controller_pid"] != request["os_pid"]
            or closure["controller_os_exit"] != 0 or closure["awake_helper_os_exit"] != 0
            or closure["caffeinate_os_exit"] != 0 or closure["independent_pid_query_empty"] is not True
            or closure["owned_absence_verified"] is not True or closure["source_and_input_pins_verified"] is not True):
        raise ValueError("predecessor lacks its actual completed controller, OS waits and owned cleanup")
    plan = _pinned(plan_ref)
    if plan["round_number"] != number or plan["schema"] != SCHEMA:
        raise ValueError("the independently closed plan has a different round identity")
    owned_path = execution / "independent-owned-closure.json"
    owned_ref = _reference(closure["independent_owned_closure_path"], closure["independent_owned_closure_sha256"])
    if anchor is not None and anchor["independent_owned_closure"] != owned_ref:
        raise ValueError("old exact owned absence differs from the delivery anchor")
    owned = _pinned(owned_ref, exact=owned_path)
    waits = ("controller_exec_session", "controller_os_exit", "awake_exec_session", "awake_helper_os_exit",
             "controller_os_wait_source")
    top = owned["top_pid_queries"]
    if (owned["verified"] is not True or owned["closed_sha256"] != closed_ref["sha256"]
            or owned["request_sha256"] != request_ref["sha256"]
            or owned["global_resource_enumeration"] is not False
            or owned["permission_denied_counted_as_absent"] is not False
            or len(top) != 3 or {row["role"] for row in top} != {"controller", "awake_helper", "caffeinate"}
            or len({row["pid"] for row in top}) != 3
            or any(row["absent"] is not True or row["result"] != "ESRCH"
                   or (row["role"] == "controller" and row["pid"] != closure["controller_pid"]) for row in top)
            or any(owned["actual_waits"][key] != closure[key] for key in waits)):
        raise ValueError("exact independent owned absence does not attest the actual native OS waits")
    completed = _pinned(_ref(ROOT / execution / "close-round-receipt.json"))
    metadata_ref = _reference(closure["metadata_audit_path"], closure["metadata_audit_sha256"])
    metadata = _pinned(metadata_ref, exact=execution / "metadata-final-audit.json")
    if (completed["status"] != "verified_closed_round" or completed["round"] != number
            or completed["controller_closed"] != closed_ref
            or completed["controller_closure"] != closure_ref
            or completed["independent_owned_closure"] != owned_ref
            or completed["metadata_audit"] != metadata_ref
            or metadata["closed_sha256"] != closed_ref["sha256"] or metadata["plan_sha256"] != plan_ref["sha256"]):
        raise ValueError("predecessor lacks its complete independent closure receipt")
    by_id = closed["cells"]
    if (tuple(cell["cell_id"] for cell in by_id) != tuple(cell[0] for cell in CELLS)
            or any(cell["owned_absence_verified"] is not True or cell["credit_stop"] is not False
                   or (type(cell["target"]) is not bool if cell["status"] == "scored"
                       else cell["status"] != "budget_unknown" or cell["target"] is not None
                       or cell["regression"] is not None) for cell in by_id)
            or closed["decision"] != prior.decide(by_id)):
        raise ValueError("predecessor does not support its formal T-only decision")
    return VerifiedRound(closed_ref, closure_ref, closed, plan)


def _old_history():
    seal = _pinned(_reference(PREVIOUS_SEAL, PREVIOUS_SEAL_SHA))
    report = _pinned(_reference(PREVIOUS_REPORT, PREVIOUS_REPORT_SHA))
    audit_ref = _reference(PREVIOUS_AUDIT, PREVIOUS_AUDIT_SHA)
    audit = _pinned(audit_ref)
    if (seal["status"] != "COMPLETE_VERIFIED" or seal["rounds_completed"] != 10
            or seal["formal_cells_scored"] != 40 or seal["candidate_rules_adopted"] != 0
            or seal["new_native_roles"] != 80 or seal["round_11_started"] is not False
            or audit_ref not in seal["independent_and_root_audits"]
            or _reference(PREVIOUS_REPORT, PREVIOUS_REPORT_SHA) not in seal["final_outputs"]
            or report["status"] != "VERIFIED" or report["input_sha256"].get(str(PREVIOUS_AUDIT)) != PREVIOUS_AUDIT_SHA
            or audit["status"] != "VERIFIED_CLOSED_TEN_ROUND_CAMPAIGN"
            or audit["fresh_role_threads"] != 80 or audit["origin_threads_excluded"] != 8
            or len(audit["rounds"]) != 10):
        raise ValueError("the previous ten-round delivery seal is unverified")
    origin = prior.ORIGIN / "execution-001"
    closed = _pinned(_reference(origin / "closed.json", ORIGIN_CLOSED_SHA))
    origin_proof = _pinned(_reference(origin / "controller-closure.json", ORIGIN_PROOF_SHA))
    if (origin_proof["closed_sha256"] != ORIGIN_CLOSED_SHA or origin_proof["controller_os_exit"] != 0
            or origin_proof["owned_absence_verified"] is not True):
        raise ValueError("the older experimental origin did not close")
    origin_plan = _pinned(_reference(prior.ORIGIN_PLAN, prior.ORIGIN_PLAN_SHA))
    tested = {cell["protocol_sha256"] for cell in origin_plan["cells"]}
    threads = _threads(closed)
    for number, anchor in enumerate(audit["rounds"], 1):
        if anchor["round"] != number:
            raise ValueError("the ten-round completed anchors are not chronological")
        verified = _verified_round(PREVIOUS / "rounds" / f"round-{number:03d}", number, anchor=anchor)
        if verified.closed["decision"]["protocol_adoption"] != "retain_incumbent":
            raise ValueError("the prior campaign's sealed policy record changed")
        old_threads = _threads(verified.closed)
        if not threads.isdisjoint(old_threads):
            raise ValueError("a protected predecessor thread was reused")
        threads.update(old_threads)
        tested.update(ref["sha256"] for ref in verified.plan["protocols"].values())
    if len(threads) != 88 or len(tested) != 12:
        raise ValueError("the exact old thread or protocol roster changed")
    return verified, threads, tested


def _history_state(proposal):
    number = proposal["round"]
    _round_path(number)
    previous, threads, tested = _old_history()
    for earlier in range(1, number):
        _credit_open(ROOT / _round_path(earlier) / "execution-001")
        verified = _verified_round(_round_path(earlier), earlier)
        predecessor = verified.plan
        if (predecessor["previous_completed"] != previous.closed_ref
                or predecessor["previous_external_closure"] != previous.closure_ref):
            raise ValueError("the added rounds do not form an actual contiguous closure chain")
        incumbent = predecessor["protocols"]["incumbent"]["sha256"]
        candidate = predecessor["protocols"]["candidate"]["sha256"]
        if incumbent != previous.plan["protocols"]["incumbent"]["sha256"] or candidate in tested:
            raise ValueError("a prior added round diverged from the retained rule or repeated a known candidate")
        if verified.closed["decision"]["protocol_adoption"] == BENEFIT:
            raise ValueError("a complete independently closed formal-T benefit already ended the campaign")
        new_threads = _threads(verified.closed)
        if not threads.isdisjoint(new_threads):
            raise ValueError("an added predecessor reused a native thread")
        threads.update(new_threads)
        tested.add(candidate)
        previous = verified
    if (proposal["source_previous_closed"] != previous.closed_ref
            or proposal["source_previous_external_closure"] != previous.closure_ref):
        raise ValueError("the immediately preceding independently closed actual round is required")
    if proposal["protocols"]["incumbent"]["sha256"] != previous.plan["protocols"]["incumbent"]["sha256"]:
        raise ValueError("the next proposal did not retain the incumbent")
    if proposal["protocols"]["candidate"]["sha256"] in tested:
        raise ValueError("the candidate repeats a protocol already used by the origin, the previous ten or this campaign")
    return previous, threads


def _history(proposal):
    return _history_state(proposal)[0].closed


def _proposal_path(number, revision=1):
    folder = CAMPAIGN / "proposals" / _round_path(number).name
    if type(revision) is not int or not 1 <= revision <= 999:
        raise ValueError("proposal revision must be an integer in 1…999")
    if revision > 1:
        folder /= f"revision-{revision:03d}"
    return folder / "proposal.json"


def _proposal_path_shape(path):
    path = Path(path)
    parent = CAMPAIGN / "proposals"
    parts = path.relative_to(parent).parts if path.is_relative_to(parent) else ()
    if (len(parts) not in (2, 3) or not PROPOSAL_ROUND.fullmatch(parts[0])
            or parts[-1] != "proposal.json" or (len(parts) == 3 and not REVISION.fullmatch(parts[1]))):
        raise ValueError("expected the exact proposal path for this new campaign round")


def _read_proposal(ref, *, round_number=None):
    _proposal_path_shape(ref["path"])
    proposal = _pinned(ref)
    number = proposal["round"]
    if (ref["path"] != str(_proposal_path(number, proposal.get("revision", 1)))
            or (round_number is not None and number != round_number)):
        raise ValueError("proposal path, round or revision differs from its frozen identity")
    return proposal


def _legacy_metadata(function):
    # The legacy rendering and input validator are unchanged. Bind only the
    # campaign dependencies in a private namespace, never in the imported module.
    namespace = dict(function.__globals__)
    namespace.update({"_authority": _authority, "_sources": _sources, "_round_path": _round_path,
                      "_environment_path": _environment_path, "_history": _history,
                      "_protocol": _protocol, "_ref": _ref, "_pinned": _pinned, "validate": validate})
    return FunctionType(function.__code__, namespace, function.__name__, function.__defaults__, function.__closure__)


def validate(plan):
    proposal = _read_proposal(plan["proposal"], round_number=plan["round_number"])
    if (proposal.get("schema") != "personal-memory/prompt-rsi-proposal/v1"
            or plan["regression"] != "observation_only" or plan["development_only"] is not True
            or plan["credit_stop"] != "global_on_confirmed_credit_exhaustion"):
        raise ValueError("the extended proposal or experimental rules differ")
    return _legacy_metadata(prior.validate)(plan)


def _exact_authority_sha(pin):
    if pin != AUTHORIZATION_SHA:
        raise ValueError("supply the exact new authorization SHA-256")


def _exclusive_execution(folder):
    if folder.exists() or folder.is_symlink():
        raise ValueError("a registered or partial round cannot be restarted, resumed or prepared again")


def prepare(authorization_path, authorization_sha256, proposal_path, output):
    _exact_authority_sha(authorization_sha256)
    _authority(_ref(authorization_path))
    _credit_open()
    path = _ordinary(proposal_path)
    _proposal_path_shape(path.relative_to(ROOT))
    proposal = _read_proposal(_ref(path))
    number = proposal["round"]
    output = _ordinary(output)
    folder = ROOT / _round_path(number)
    if output.parent != folder or not PREPARATION.fullmatch(output.name):
        raise ValueError("preparation must use an exclusive prepare-NNN path in the selected round")
    _exclusive_execution(folder / "execution-001")
    return _legacy_metadata(prior.prepare)(authorization_path, proposal_path, output)


def _arm(plan, frozen, proposal, spec, question, cell, root, threads):
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, prior.base._interrupted)
    active = cell["cell_id"]
    parent = root / "cells" / active
    (parent / "xarray").mkdir(parents=True)
    arm, row = cell["arm"], cell["case"]
    directory = parent / "xarray" / arm
    selection = prior._selection(proposal, question, arm)
    body = _protocol(proposal, cell["protocol"])
    binding = prior.ProtocolBindings(body, directory / "validation", credit_root=root,
                                     environment_manifest=ROOT / plan["environment"]["path"],
                                     protocol_sha256=prior._sha(body.encode()))
    result = binding.arm(cell["native_plan"], row, spec, question, arm, selection,
                         frozen["controls"][prior.CASE_ID]["checks"], directory)
    for terminal in result["roles"]:
        prior.base._credit(root, terminal, raise_stop=False)
    audit = binding.audit_arm(parent, cell["native_plan"], row, arm, result, selection, question)
    audit = prior.base._enrich_audit(audit, directory)
    for role in result["roles"]:
        for thread in role["thread_sha256s"]:
            if not HASH.fullmatch(thread) or thread in threads:
                raise ValueError("native session was reused or not valid across fresh coding roles")
            threads.add(thread)
    evidence = [directory / "evaluation/diagnostics-receipt.json", directory / "evaluation/diagnostics.json"]
    evidence.extend((directory / "validation").glob("*-validation.json"))
    evidence.extend(path for path in (directory / "verification").rglob("*") if path.is_file())
    if any(path.is_symlink() for path in evidence):
        raise ValueError("verification evidence must be ordinary files")
    audit["evidence_pins"].update({str(path): prior._sha(path.read_bytes()) for path in evidence if path.is_file()})
    summary = {**audit, "cell_id": active, "protocol": cell["protocol"], "arm": arm,
               "directory": str(directory.relative_to(ROOT))}
    prior._write(directory / "independent-audit.json", summary)
    return summary


def run(plan_path, plan_sha256, output, authorization_sha256):
    _exact_authority_sha(authorization_sha256)
    path = _ordinary(plan_path)
    plan_ref = _reference(path.relative_to(ROOT), plan_sha256)
    plan = _pinned(plan_ref)
    folder = ROOT / _round_path(plan["round_number"])
    execution = folder / "execution-001"
    if (_ordinary(output) != execution or path.parent.parent != folder or path.name != "plan.json"
            or not PREPARATION.fullmatch(path.parent.name)):
        raise ValueError("the exact registered new round and exclusive execution directory are required")
    _exclusive_execution(execution)
    _credit_open(execution)
    frozen, proposal, spec, question = validate(plan)
    _, threads = _history_state(proposal)
    scored, status, error, active = [], "completed", None, None
    with ExitStack() as stack:
        stack.enter_context(prior._lock(prior.base.GUARD))
        stack.enter_context(prior._lock(prior.base.GUARD / "campaign"))
        _exclusive_execution(execution)
        _credit_open(execution)
        # Revalidate under the same unique native lane lock before registering.
        validate(_pinned(plan_ref))
        root = prior.repo_pair._new_output(execution)
        prior._write(root / "request.json", {"schema": SCHEMA, "plan_sha256": plan_sha256,
                                            "plan_path": plan_ref["path"], "os_pid": os.getpid(),
                                            "started_at_utc": prior.base._now()})
        (root / "cells").mkdir()
        try:
            for cell in plan["cells"]:
                _credit_open(root)
                validate(_pinned(plan_ref))
                active = cell["cell_id"]
                prior.base._progress(root, phase="cell_starting", cell_id=active, protocol=cell["protocol"],
                                     arm=cell["arm"], completed_cells=len(scored))
                row = _arm(plan, frozen, proposal, spec, question, cell, root, threads)
                scored.append(row)
                prior.base._progress(root, phase="cell_closed", cell_id=active, target=row["target"],
                                     regression=row["regression"], status=row["status"], completed_cells=len(scored))
                active = None
                if row["credit_stop"]:
                    raise prior.base.NativeStop("stopped_credit_exhausted")
                _credit_open(root)
                validate(_pinned(plan_ref))
        except prior.base.NativeStop as exc:
            status = str(exc)
        except (Exception, SystemExit) as exc:
            status = ("stopped_credit_exhausted" if (root / "credit-stop.json").exists()
                      else "stopped_execution_exception")
            error = type(exc).__name__
        finally:
            for process in tuple(prior.base._ACTIVE_PROCESSES):
                prior.base._kill_owned(process)
        decision = prior.decide(scored)
        if status != "completed":
            decision["protocol_adoption"] = "inconclusive"
        closed = {"schema": SCHEMA, "plan_sha256": plan_sha256, "status": status, "error_type": error,
                  "cells": scored, "active_or_partial_cell": active, "decision": decision,
                  "new_cards_written": 0, "production_promoted": False,
                  "controller_os_wait": "external_observer_required"}
        prior._write(root / "closed.json", closed)
        prior.base._progress(root, phase="controller_closed", status=status, completed_cells=len(scored),
                             decision=decision, error_type=error)
    return int(status != "completed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    metadata = sub.add_parser("prepare")
    metadata.add_argument("--authorization", type=Path, required=True)
    metadata.add_argument("--proposal", type=Path, required=True)
    execute = sub.add_parser("run")
    execute.add_argument("--plan", type=Path, required=True)
    execute.add_argument("--plan-sha256", required=True)
    for command in (metadata, execute):
        command.add_argument("--authorization-sha256", required=True)
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.authorization, args.authorization_sha256, args.proposal, args.output)
        return 0
    return run(args.plan, args.plan_sha256, args.output, args.authorization_sha256)


if __name__ == "__main__":
    raise SystemExit(main())
