"""Preflight, close and seal the E8 public Docker tool epoch."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from types import SimpleNamespace

from . import mechanism_campaign_eighth_continuation_v3 as core
from . import mechanism_campaign_seventh_continuation_reporting as prior
from . import mechanism_environment_reporting as environment

ROOT = core.ROOT
require, isolated, load, file_ref, absolute = core.require, core.isolated, core.load, core.file_ref, core.absolute
GO_SCHEMA = "personal-memory/e8-ordinary-post-run-report-compatibility-go/v1"
GO_FILE = "post-run-report-compat-go-001.json"
CLOSE_LINK = "e8-postrun-close-link-001.json"
ACTIONS = ("close-round", "seal-round-report")
DISPLAY_SIDES = {"native_submission": "pytest-temp-native-submission.json",
                 "mediated_session": "pytest-temp-session.json",
                 "observed_routes": "pytest-temp-observed-routes.json"}
CHUNK = re.compile(r"[0-9a-f]{6,64}\Z")


def inspect_proposal(epoch, round_dir, plan):
    inspect = isolated(prior.inspect_proposal, core=SimpleNamespace(
        _next_number=core._next_number, verify_tool_plan=epoch.verify_tool_plan,
        EPOCH=core.EPOCH, AMENDMENT=core.AMENDMENT, METHODS=core.METHODS))
    # The original helper _plan_path intentionally uses only unchanged path APIs.
    return inspect(round_dir, plan)


def _go_checker(epoch):
    facade = SimpleNamespace(PRIOR_ROUNDS=prior.display.PRIOR_ROUNDS,
                             predecessor_directory=prior.display.predecessor_directory)
    return isolated(prior.close._check_go, reporting=facade,
                    PAID_FILES=frozenset(epoch.verify_freeze(epoch.binding["source_freeze"])["paid_sources"]))


def preflight_round_go(epoch, plan_path, plan_pin, go_pin, plan):
    path = absolute(plan_path)
    directory, number = prior.display.coordinates(path.parent.parent)
    core._next_number(number)
    require(load(core.reference(path.relative_to(ROOT), plan_pin), path) == plan, "wrong exact E8 plan")
    binding, admission, freeze, proposal = epoch.verify_tool_plan(path, plan)
    inspect_proposal(epoch, directory, plan)
    authority = prior.display.authorization(plan["authorization"])
    go_path = directory / "launch-go.json"
    helpers = _go_checker(epoch)(directory, number, go_path, go_pin, path, plan, plan_pin, authority)
    go = load(core.reference(go_path.relative_to(ROOT), go_pin), go_path)
    prepared = file_ref(core.prepared_epoch_path(path))
    require(go["launch_owner"] == "/root" and go["continuation_admission"] == binding
            and go["epoch_binding"] == binding and go["tool_epoch"] == proposal["tool_epoch"]
            and go["prepared_tool_epoch"] == prepared and go["tool_amendment"] == core.AMENDMENT
            and go["tool_methods"] == core.METHODS and go["source_pins"] == plan["source_pins"] == freeze["paid_sources"]
            and go["qualified_equipment"] == core.EQUIPMENT
            and go["historical_protection"] == epoch.refs["historical_protection"]
            and go["runtime_descriptor"] == epoch.refs["runtime_descriptor"]
            and go["runtime_commitment_sha256"] == epoch.runtime_sha,
            "E8 GO is detached from its admitted runtime or original prepared treatment")
    require(all(helpers.get(name) == pin for name, pin in epoch.history["fixed_raw_sha256"].items()),
            "the exact protected history union was not carried forward")
    for ref in (core.AMENDMENT, core.METHODS, core.AUTHOR, core.PREDECESSOR, binding, prepared,
                core.CALIBRATION, core.CALIBRATION_ROOT, core.CALIBRATION_ABSENCE, core.EXECUTION_PROJECTION,
                *epoch.refs.values()):
        require(helpers.get(ref["path"]) == ref["sha256"], "an admitted runtime or review commitment is unpinned")
    archive = core.verify_round_archive(path, plan, live=True)
    committed = go["source_archive_pre_dispatch_commitments"]
    require(len(archive) == len(committed) == len(freeze["paid_sources"]) + 1
            and all(ref in committed and helpers.get(ref["path"]) == ref["sha256"] for ref in archive)
            and all(helpers.get(name) == pin for name, pin in epoch.sources.items()),
            "the GO omitted an exact runtime source or archived copy")
    return helpers


def _round_state(round_dir):
    directory, number = prior.display.coordinates(round_dir)
    core._next_number(number)
    execution = directory / "execution-001"
    request_ref, closed_ref = (file_ref(execution / name) for name in ("request.json", "closed.json"))
    request, closed = load(request_ref), load(closed_ref)
    path = absolute(request["plan_path"])
    plan_ref = core.reference(path.relative_to(ROOT), request["plan_sha256"])
    plan = load(plan_ref, path)
    ids = core.first._cell_ids(closed["cells"])
    require(path.name == "plan.json" and path.parent.parent == directory
            and re.fullmatch(r"prepare-[0-9]{3}", path.parent.name) and plan["round_number"] == number
            and request["schema"] == plan["schema"] == closed["schema"] == core.SCHEMA
            and request["plan_sha256"] == closed["plan_sha256"] and core.first._cell_ids(plan["cells"]) == core.ORDER
            and ids == core.ORDER[:len(ids)] and (closed["status"] != "completed" or ids == core.ORDER),
            "post-run reporting must use the actual E8 frozen roster")
    return directory, execution, number, plan, closed, {"request": request_ref, "closed": closed_ref, "plan": plan_ref}


def verify_metadata_go(epoch, round_dir, pin, action, *, historical=False):
    directory, execution, number, plan, closed, refs = _round_state(round_dir)
    path = directory / GO_FILE
    if historical:
        link = load(file_ref(execution / CLOSE_LINK), execution / CLOSE_LINK)
        require(link["schema"] == "personal-memory/e8-postrun-close-link/v1" and link["epoch_binding"] == epoch.ref
                and link["closed"] == refs["closed"] and link["controller_closure"] == file_ref(execution / "controller-closure.json")
                and link["close_receipt"] == file_ref(execution / "close-round-receipt.json"),
                "historical public Docker metadata is detached from original close")
        ref = core._exact_ref(link["metadata_go"], scope=core.CAMPAIGN)
    else:
        require(pin is not None, "exact E8 post-run GO needs its SHA")
        ref = core.reference(path.relative_to(ROOT), pin)
    go = load(ref, path)
    refs.update(launch_go=file_ref(directory / "launch-go.json"), launch=file_ref(execution / "launch.json"),
                awake_request=file_ref(execution / "owned-awake-request.json"),
                awake_closed=file_ref(execution / "owned-awake-closed.json"))
    require(go["schema"] == GO_SCHEMA and go["status"] == "READY_FOR_POST_RUN_CLOSE_AND_SEAL_ONLY"
            and go["issuer"] == "/root" and go["round"] == number and go["global_round"] == number + prior.display.PRIOR_ROUNDS
            and go["allowed_actions"] == list(ACTIONS) and action in ACTIONS
            and go["authority"] == core.AUTHORIZATION == plan["authorization"]
            and go["epoch_binding"] == epoch.ref and go["source"] == file_ref(Path(__file__))
            and go["native_dispatch_authorized"] is False and go["post_run_metadata_only"] is True and go["inputs"] == refs,
            "post-run-only authorization must bind actual inputs and exact E8 source")
    if historical:
        require(go["public_docker_closure"] == link["public_docker_closure"], "historical independent public closure differs")
    launch, awake = load(refs["launch"]), load(refs["awake_closed"])
    waits = (go["controller_wait"], go["awake_wait"])
    sessions = launch["controller_exec_session"], launch["owned_awake_exec_session"]
    require(len(set(sessions)) == 2 and all(type(session) is int and session > 0 for session in sessions)
            and all(wait["kind"] == "session_exit" and type(wait["session"]) is int and wait["session"] == session
                    and type(wait["os_exit"]) is int and type(wait["completion_chunk_id"]) is str
                    and CHUNK.fullmatch(wait["completion_chunk_id"]) for wait, session in zip(waits, sessions, strict=True))
            and ((closed["status"] == "completed" and waits[0]["os_exit"] == waits[1]["os_exit"] == awake["caffeinate_os_exit"] == 0)
                 or (closed["status"] != "completed" and waits[0]["os_exit"] != 0)),
            "requires the original actual native and awake waits")
    return go


def _cell_reader(epoch, go):
    def read(execution, cell, closed_cell, *, execution_closed, original, environment_pin):
        _, registered, _, plan, closed, refs = _round_state(execution.parent)
        require(refs["plan"] == go["inputs"]["plan"] and refs["closed"] == go["inputs"]["closed"], "post-run input changed")
        identity = cell["cell_id"]
        planned = next(row for row in plan["cells"] if row["cell_id"] == identity)
        recorded = next(row for row in closed["cells"] if row["cell_id"] == identity)
        require(execution == registered and execution_closed is True and planned == cell and recorded == closed_cell
                and core.old._settled_row(recorded) and original == plan["original_card"]
                and environment_pin == plan["environment"]["sha256"] == core.EQUIPMENT["base_environment_sha256"],
                "display cell must be the exact original settled controller cell")
        equipment = epoch.verify_role_equipment(execution, planned, recorded, refs["plan"]["sha256"])
        sides, _ = epoch.audit_handoff_sidecars(execution, plan, planned, recorded)
        expected = execution / "cells" / identity / "xarray" / cell["arm"]
        allowed = {}
        for role, assets in equipment["roles"].items():
            source = {name: assets[key] for key, name in DISPLAY_SIDES.items()}
            source.update(sides.get(role, {}))
            for name, ref in source.items():
                relative = f"verification/{role}/{name}"
                path = expected / relative
                require(ref == file_ref(path) and recorded["evidence_pins"].get(str(path)) == ref["sha256"],
                        "one exact equipment or public Docker sidecar lacks its original evidence pin")
                allowed[relative] = str(path)

        def pins(directory, evidence):
            require(directory == expected and evidence == recorded["evidence_pins"],
                    "the report evidence map must be the whole original cell map")
            for raw in evidence:
                p = Path(raw)
                if p.is_absolute() or p.parts[:1] == ("artifacts",):
                    p = (ROOT / p).relative_to(directory)
                if p.as_posix() in allowed:
                    require(raw == allowed[p.as_posix()], "sidecar must use its exact original absolute path")
            journal = SimpleNamespace(fullmatch=lambda key: key in allowed or environment._JOURNAL_FILE.fullmatch(key))
            verified = isolated(environment._pins, _JOURNAL_FILE=journal)(directory, evidence)
            require(len(verified) == len(evidence), "the original whole evidence map must survive display")
            return verified
        reader = isolated(environment._cell, _pins=pins)
        return reader(execution, cell, recorded, execution_closed=execution_closed, original=original,
                      environment_pin=environment_pin)
    return read


def close_round(epoch, round_dir, metadata_go_sha256):
    go = verify_metadata_go(epoch, round_dir, metadata_go_sha256, "close-round")
    directory, execution, _, plan, closed, _ = _round_state(round_dir)
    epoch.verify_independent_public_closure(execution, plan, closed, go["public_docker_closure"])
    require(core._directory_unstarted(execution / CLOSE_LINK), "exclusive E8 close link already exists")
    preflight = lambda path, pin, go_pin, p: preflight_round_go(epoch, path, pin, go_pin, p)
    inspect = lambda folder, p: inspect_proposal(epoch, folder, p)
    read_cell = _cell_reader(epoch, go)
    facade = SimpleNamespace(absolute=absolute, _next_number=core._next_number, file_ref=file_ref, load=load,
        reference=core.reference, ROOT=ROOT, _native=core._native, verify_admission=epoch.verify_admission,
        verify_freeze=epoch.verify_freeze, native_epoch=epoch.native_epoch, guard_diagnostic=core.guard_diagnostic,
        cell_identity=core.cell_identity, GUARD_SOURCE=core.GUARD_SOURCE, write_new=core.write_new, isolated=core.isolated)
    env_view = SimpleNamespace(**{**vars(environment), "_cell": read_cell})
    audit = isolated(prior.close.close_round, display=env_view)
    close_view = SimpleNamespace(**{**vars(prior.close), "close_round": audit})
    close = isolated(prior.original_reporter.close_round, core=facade, close=close_view,
                     preflight_round_go=preflight, inspect_proposal=inspect, _go_checker=lambda: _go_checker(epoch))
    a, b = go["controller_wait"], go["awake_wait"]
    launch = go["inputs"]["launch_go"]
    result = close(directory, a["session"], a["os_exit"], b["session"], b["os_exit"],
                   launch_go_path=ROOT / launch["path"], launch_go_sha256=launch["sha256"])
    if result["status"] == "verified_closed_round":
        core.write_new(execution / CLOSE_LINK, {"schema": "personal-memory/e8-postrun-close-link/v1",
                        "epoch_binding": epoch.ref, "metadata_go": file_ref(directory / GO_FILE),
                        "closed": go["inputs"]["closed"], "public_docker_closure": go["public_docker_closure"],
                        "controller_closure": file_ref(execution / "controller-closure.json"),
                        "close_receipt": file_ref(execution / "close-round-receipt.json")})
    return result


def seal_round_report(epoch, round_dir, metadata_go_sha256):
    go = verify_metadata_go(epoch, round_dir, metadata_go_sha256, "seal-round-report")
    directory, _, number, _, _, _ = _round_state(round_dir)
    epoch.verify_historical_ordinary(directory.relative_to(ROOT), number)
    read_cell = _cell_reader(epoch, go)
    renderer = isolated(environment.build_report, _cell=read_cell)
    env_view = SimpleNamespace(**{**vars(environment), "build_report": renderer})
    original_build = isolated(prior.display.build_round_report, display=env_view,
                              inspect_proposal=lambda folder, plan: inspect_proposal(epoch, folder, plan))

    def build(*args, **kwargs):
        output = original_build(*args, **kwargs)
        output["methods.zh.md"] += (
            "\n## 本阶段的公开检查运行时\n\n"
            "四格的原生代理和正式评分沿用冻结配置。两组候选的注册公开检查经同一受控 Docker 工具运行，"
            "两组对照的注册公开检查沿用原宿主路径。自由终端命令及其未观察到的运行情况仍不由注册证据覆盖。\n\n"
            "原卡仅向 MEMORY 送达，同一格的公开检查交接属于题内上下文。"
            "来源与运行证据仅对应已登记的公开检查，卡片和交接材料的语义使用仍未知。采纳依原正式 T，R 只观察。\n"
        )
        return output

    return isolated(prior.display.seal_round_report, build_round_report=build)(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    preflight = sub.add_parser("preflight-round-go")
    preflight.add_argument("--plan", type=Path, required=True)
    preflight.add_argument("--plan-sha256", required=True)
    preflight.add_argument("--launch-go-sha256", required=True)
    for action in ACTIONS:
        cli = sub.add_parser(action)
        cli.add_argument("--round-dir", required=True, type=Path)
        cli.add_argument("--metadata-go-sha256", required=True)
    for cli in sub.choices.values():
        cli.add_argument("--epoch-binding-sha256", required=True)
    args = parser.parse_args(argv)
    epoch = core.Epoch(args.epoch_binding_sha256)
    if args.action == "preflight-round-go":
        path = absolute(args.plan)
        plan = load(core.reference(path.relative_to(ROOT), args.plan_sha256), path)
        result = preflight_round_go(epoch, path, args.plan_sha256, args.launch_go_sha256, plan)
    elif args.action == "close-round":
        result = close_round(epoch, args.round_dir, args.metadata_go_sha256)
    else:
        result = seal_round_report(epoch, args.round_dir, args.metadata_go_sha256)
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get("status") not in {"blocked_exact_owned_absence_unverified", "blocked_stopped_or_partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
