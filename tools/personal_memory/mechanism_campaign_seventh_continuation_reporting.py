"""Close and report the separately admitted public-handoff tool epoch."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_seventh_continuation as core
from . import mechanism_campaign_reporting as display
from . import mechanism_campaign_continuation_reporting as original_reporter
from . import prompt_campaign_close as close

_require = core.require


def _plan_path(plan):
    path = Path(plan["cells"][0]["role_prompt_refs"]["implementation"]["path"])
    path = core.absolute(path.parent.parent / "plan.json")
    _require(core.load(core.file_ref(path), path) == plan, "the exact prepared plan differs")
    return path


def inspect_proposal(round_dir, plan):
    round_dir, number = display.coordinates(round_dir)
    core._next_number(number)
    path = _plan_path(plan)
    _require(path.parent.parent == round_dir, "tool plan belongs to another round")
    core.verify_tool_plan(path, plan)
    iteration, protocols = display.inspect_proposal(round_dir, plan)
    return {**iteration, "treatment_epoch": str(core.EPOCH),
            "comparison": "bundled_tool_plus_frozen_operational_instructions",
            "tool_amendment": core.AMENDMENT, "tool_methods": core.METHODS}, protocols


def _go_checker():
    _, admission, _, _ = core.verify_admission()
    freeze = core.verify_freeze(admission["source_freeze"])
    facade = SimpleNamespace(PRIOR_ROUNDS=display.PRIOR_ROUNDS,
                             predecessor_directory=display.predecessor_directory)
    return core.isolated(close._check_go, reporting=facade,
                         PAID_FILES=frozenset(freeze["paid_sources"]))


def preflight_round_go(plan_path, plan_pin, go_pin, plan):
    path = core.absolute(plan_path)
    round_dir, number = display.coordinates(path.parent.parent)
    core._next_number(number)
    _require(core.load(core.reference(path.relative_to(core.ROOT), plan_pin), path) == plan,
             "the exact tool plan commitment differs")
    admitted, admission, freeze, proposal = core.verify_tool_plan(path, plan)
    inspect_proposal(round_dir, plan)
    authority = display.authorization(plan["authorization"])
    go_path = round_dir / "launch-go.json"
    helpers = _go_checker()(round_dir, number, go_path, go_pin, path, plan, plan_pin, authority)
    go = core.load(core.reference(go_path.relative_to(core.ROOT), go_pin), go_path)
    prepared = core.file_ref(core.prepared_epoch_path(path))
    _require(go["launch_owner"] == "/root"
             and go["continuation_admission"] == admitted
             and go["tool_epoch"] == proposal["tool_epoch"]
             and go["prepared_tool_epoch"] == prepared
             and go["tool_amendment"] == core.AMENDMENT
             and go["tool_methods"] == core.METHODS
             and go["historical_protection"] == core.HISTORY_BASELINE
             and go["source_pins"] == plan["source_pins"] == freeze["paid_sources"]
             and go["qualified_equipment"] == core.EQUIPMENT,
             "tool GO must independently bind new authority and prepared treatment")
    baseline = core.load(core.HISTORY_BASELINE)
    _require(all(helpers.get(name) == pin for name, pin in baseline["fixed_raw_sha256"].items()),
             "the tool epoch cannot discard the protected old metadata union")
    for ref in (core.AMENDMENT, core.METHODS, core.HISTORY_BASELINE, admitted,
                admission["source_freeze"], prepared):
        _require(helpers.get(ref["path"]) == ref["sha256"],
                 "the GO omitted a real tool authority or treatment commitment")
    archive = core.verify_round_archive(path, plan, live=True)
    committed = go["source_archive_pre_dispatch_commitments"]
    _require(len(archive) == len(committed) == len(freeze["paid_sources"]) + 1
             and all(ref in committed and helpers.get(ref["path"]) == ref["sha256"] for ref in archive)
             and all(helpers.get(str(source)) == freeze["paid_sources"][str(source)]
                     for source in core.SOURCE_PATHS),
             "the GO omitted a new runtime source or exact round archive")
    return helpers


def close_round(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                *, launch_go_path, launch_go_sha256):
    round_dir, number = display.coordinates(round_dir)
    core._next_number(number)
    request = core.load(core.file_ref(round_dir / "execution-001/request.json"))
    path = core.absolute(request["plan_path"])
    plan = core.load(core.reference(request["plan_path"], request["plan_sha256"]), path)
    preflight_round_go(path, request["plan_sha256"], launch_go_sha256, plan)
    closed = core.load(core.file_ref(round_dir / "execution-001/closed.json"))
    for cell, row in zip(plan["cells"], closed["cells"]):
        if core.old._settled_row(row):
            core.verify_role_equipment(round_dir / "execution-001", cell, row, request["plan_sha256"])
            core.audit_handoff_sidecars(round_dir / "execution-001", plan, cell, row)
    # Reuse the original true-wait, guard, source/archive and exact-owned close.
    # Only the epoch metadata dependencies are bound in this private namespace.
    facade = SimpleNamespace(**vars(core))
    return core.isolated(original_reporter.close_round, core=facade,
                         preflight_round_go=preflight_round_go,
                         inspect_proposal=inspect_proposal, _go_checker=_go_checker)(
        round_dir, controller_session, controller_exit, awake_session, awake_exit,
        launch_go_path=launch_go_path, launch_go_sha256=launch_go_sha256)


def seal_round_report(round_dir):
    round_dir, number = display.coordinates(round_dir)
    core._next_number(number)
    core.verify_historical_ordinary(round_dir.relative_to(core.ROOT), number)
    build = core.isolated(display.build_round_report, inspect_proposal=inspect_proposal)
    return core.isolated(display.seal_round_report, build_round_report=build)(round_dir)


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    closer = sub.add_parser("close-round")
    closer.add_argument("--round-dir", type=Path, required=True)
    closer.add_argument("--controller-session", type=int, required=True)
    closer.add_argument("--controller-exit", type=int, required=True)
    closer.add_argument("--awake-session", type=int, required=True)
    closer.add_argument("--awake-exit", type=int, required=True)
    closer.add_argument("--launch-go-path", type=Path, required=True)
    closer.add_argument("--launch-go-sha256", required=True)
    seal = sub.add_parser("seal-round-report")
    seal.add_argument("--round-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "close-round":
        result = close_round(args.round_dir, args.controller_session, args.controller_exit,
                             args.awake_session, args.awake_exit,
                             launch_go_path=args.launch_go_path,
                             launch_go_sha256=args.launch_go_sha256)
    else:
        result = seal_round_report(args.round_dir)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
