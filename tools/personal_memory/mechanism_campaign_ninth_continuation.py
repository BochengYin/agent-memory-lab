"""Resume only R77's three never-started cells using its original frozen treatment."""

import argparse
from contextlib import ExitStack
import os
from pathlib import Path

from . import mechanism_campaign_eighth_continuation_reporting_v3 as reporting
from . import mechanism_campaign_eighth_continuation_v3 as e8
from . import mechanism_manifest_reference_fix_v1 as fix


ROOT, CAMPAIGN = e8.ROOT, e8.CAMPAIGN
EPOCH = CAMPAIGN / "continuation-009"
ROUND, GLOBAL_ROUND = 77, 87
ROUND_DIR = CAMPAIGN / "rounds" / "round-077"
ORIGINAL, SUFFIX = ROUND_DIR / "execution-001", ROUND_DIR / "execution-002"
PLAN = ROUND_DIR / "prepare-001" / "plan.json"
PREFIX_PATH = EPOCH / "prefix-first-cell-audit-001.json"
FREEZE_PATH = EPOCH / "r77-suffix-source-freeze-001.json"
ADMISSION_PATH = EPOCH / "r77-suffix-admission-001.json"
GO_PATH = EPOCH / "r77-suffix-launch-go-001.json"
SUFFIX_ORDER = ("candidate_memory", "candidate_none", "incumbent_memory")
ORDER = ("incumbent_none", *SUFFIX_ORDER)
SCHEMA = "personal-memory/e9-r77-physical-suffix/v1"

absolute, reference, file_ref = e8.absolute, e8.reference, e8.file_ref
load, require, write_new = e8.load, e8.require, e8.write_new
unstarted = e8._directory_unstarted
AUTHORIZATION = reference(EPOCH / "authorization-001.json",
    "fc7edd27e54c644fb8ef0973b51e5469cd6a2fd4bb0bd1750cd9edeeb578d5f2")
METHODS = reference(EPOCH / "prospective-methods-001.json",
    "4ac6409d3a78a0f185a0a83c9cb4601f0bd9d107486d65b1c3a96b3f1b179770")
BINDING = reference(e8.BINDING, "1b108f3d2ce1359c869c571799352a3373171ea22fba1325e065395eb771bfe8")
E8_FREEZE = reference(e8.FREEZE, "0c7e5262afc75b5a70d09bb8e2bd53b37cf3f089b7dcd273ccd4efcd4126eda7")
ORIGINAL_PLAN = reference(PLAN, "9fda9aa049c047ee6ccba41075c643ad57190f18bb029fdbeb90e32fc3c82a4d")
ORIGINAL_GO = reference(ROUND_DIR / "launch-go.json",
    "7a01ac46582bb88c36c57b9c806e3f63fbef21fdd4fc345cfe334f15782e1aa5")
ORIGINAL_REQUEST = reference(ORIGINAL / "request.json",
    "190b4da1676f5f27a5ff4f0dcc089d4e92f2ba6a59d084bcc0eb3eaad1749f47")
ORIGINAL_WAITS = reference(e8.EPOCH / "r77-native-and-owned-awake-original-os-waits-001.json",
    "3deb68b86e301d095c62cf2c6842d82ed2a54209432f060077f9ce5f05cee321")
FIX = reference(Path("tools/personal_memory/mechanism_manifest_reference_fix_v1.py"),
    "57100930dc6e5786ce96ba0d2c1efe17d0ffb897325345c644a9f43e362fde82")
RETAINED_PREFIX = reference(PREFIX_PATH, "dad5850a330ddee59daf7e67102741be2c21b3a901963a49cae2c8c64a7c992e")
RETAINED_PREFIX_ROOT = reference(EPOCH / "prefix-first-cell-audit-root-readback-001.json",
    "415bf5bc3fc6dd108dce089054533d3386b77640bd356bc6bff824af2a81d0c3")
ORIGINAL_LAUNCH = reference(ORIGINAL / "launch.json",
    "753652cca4b839526ab24c1463173bbc83a0e465286a08d6df66d576b7277d03")
SOURCE_NAMES = frozenset((
    FIX["path"],
    "tools/personal_memory/mechanism_campaign_ninth_continuation.py",
    "tools/personal_memory/mechanism_campaign_ninth_continuation_closure.py",
))


class RecoveryEpoch(e8.Epoch):
    def audit_handoff_sidecars(self, execution, plan, cell, row):
        return fix.audit_handoff_sidecars(self, execution, plan, cell, row)


def authorities():
    authority, methods = load(AUTHORIZATION), load(METHODS)
    require(authority["schema"] == "personal-memory/e9-r77-suffix-authorization/v1"
            and authority["issuer"] == methods["issuer"] == "/root"
            and authority["status"] == "AUTHORIZED_ONLY_R77_UNSTARTED_SUFFIX"
            and methods["status"] == "APPROVED_REPAIR_METHOD_NOT_PAID_LAUNCH_GO"
            and (authority["round"], authority["global_round"]) == (ROUND, GLOBAL_ROUND)
            and authority["inherits"] == e8.AUTHORIZATION and authority["e8_amendment"] == e8.AMENDMENT
            and authority["original_plan"] == methods["original_round_plan"] == ORIGINAL_PLAN
            and authority["fix_source"] == methods["source_fix"] == FIX
            and authority["metadata_red"] == methods["actual_metadata_red"]
            and authority["metadata_green"] == methods["actual_metadata_green"]
            and authority["first_audit"] == methods["first_scored_audit"]
            and authority["suffix_cells"] == methods["only_unstarted_cells"] == list(SUFFIX_ORDER)
            and methods["authorization"] == AUTHORIZATION
            and methods["first_physical_execution"] == str(ORIGINAL)
            and methods["prospective_suffix_execution"] == str(SUFFIX)
            and methods["original_public_previews_reused_byte_identically"] == 8
            and authority["maximum_additional_rounds"] == e8.LIMIT == 100
            and authority["native_global_limit"] == 1 and authority["no_credit_stop"] is True
            and all(authority[key] is False for key in (
                "first_cell_retry", "score_change", "treatment_or_budget_change", "new_card_writeback",
                "regression_used_for_adoption", "paid_launch_authorized_by_this_record_alone")),
            "the stopped-round engineering authorization differs")
    for ref in (e8.AUTHORIZATION, e8.AMENDMENT, FIX, authority["metadata_red"],
                methods["actual_green_original_tools"], methods["source_static_review"]):
        e8.first._verify(ref)
    green = load(authority["metadata_green"])
    require(green["status"] == "SAME_ACTUAL_METADATA_ACCEPTED_AND_WRONG_DIGEST_REJECTED"
            and green["wrong_recorded_digest_rejected"] is True
            and green["first_cell_rerun_or_regraded"] is False, "the saved metadata correction is unproven")
    return authority


def registered_unstarted():
    require(all(unstarted(ORIGINAL / "cells" / cell) for cell in SUFFIX_ORDER),
            "the original execution contains a registration for a proposed suffix cell")


def first_row(authority):
    request = load(ORIGINAL_REQUEST, ORIGINAL / "request.json")
    stop = load(authority["original_stop"], ORIGINAL / "closed.json")
    actual = load(authority["failure_closure"])
    row = load(authority["first_audit"])
    require(request["plan_path"] == ORIGINAL_PLAN["path"]
            and request["plan_sha256"] == stop["plan_sha256"] == ORIGINAL_PLAN["sha256"]
            and stop["cells"] == [] and stop["status"] == "stopped_execution_exception"
            and stop["active_or_partial_cell"] == ORDER[0] and stop["error_type"] == "ValueError"
            and actual["original_closed"] == authority["original_stop"]
            and actual["original_true_waits"] == ORIGINAL_WAITS
            and actual["first_cell_saved_scored"]["audit"] == authority["first_audit"]
            and actual["first_cell_saved_scored"]["no_retry"] is True
            and actual["no_credit_failure_established"] is True
            and row["cell_id"] == ORDER[0] and row["status"] == "scored"
            and row["target"] is False and row["regression"] is True and e8.old._settled_row(row),
            "the original STOP and sole retained scored cell do not agree")
    e8.first._verify_scored_binding(ORIGINAL, row)
    registered_unstarted()
    return row


def verify_source_freeze(ref):
    value = load(ref, FREEZE_PATH)
    pins = value["operational_sources"]
    require(value["schema"] == "personal-memory/e9-r77-recovery-source-freeze/v1"
            and value["issuer"] == "/root" and value["original_source_freeze"] == E8_FREEZE
            and value["epoch_binding"] == BINDING and value["authorization"] == AUTHORIZATION
            and value["methods"] == METHODS and type(pins) is dict and set(pins) == SOURCE_NAMES
            and pins[FIX["path"]] == FIX["sha256"], "the recovery source overlay differs")
    e8.first._verify(E8_FREEZE)
    for path, pin in pins.items():
        e8.first._verify(reference(Path(path), pin))
    return pins


def admission_and_go(admission_pin, go_pin):
    admitted, go_ref = reference(ADMISSION_PATH, admission_pin), reference(GO_PATH, go_pin)
    authority = authorities()
    row = first_row(authority)
    admission, go = load(admitted, ADMISSION_PATH), load(go_ref, GO_PATH)
    require(admission["schema"] == "personal-memory/e9-r77-suffix-admission/v1"
            and admission["status"] == "ADMITTED_UNSTARTED_SUFFIX_METADATA_ONLY"
            and admission["issuer"] == go["issuer"] == "/root"
            and (admission["round"], admission["global_round"]) == (ROUND, GLOBAL_ROUND)
            and admission["original_plan"] == ORIGINAL_PLAN and admission["original_go"] == ORIGINAL_GO
            and admission["authorization"] == AUTHORIZATION and admission["methods"] == METHODS
            and admission["epoch_binding"] == BINDING and admission["suffix_cells"] == list(SUFFIX_ORDER)
            and admission["execution"] == str(SUFFIX) and admission["model_dispatch_authorized"] is False,
            "the metadata admission is not for the original unstarted suffix")
    verify_source_freeze(admission["source_freeze"])
    prefix = load(admission["retained_prefix"], PREFIX_PATH)
    require(prefix["schema"] == "personal-memory/E9-R77-immutable-first-cell-audit/v1"
            and prefix["status"] == "VERIFIED_ORIGINAL_FIRST_CELL_METADATA_ONLY"
            and prefix["issuer"] == "/root" and prefix["plan"] == ORIGINAL_PLAN
            and prefix["original_request"] == ORIGINAL_REQUEST and prefix["original_closed"] == authority["original_stop"]
            and prefix["saved_first_cell"] == authority["first_audit"]
            and prefix["formal_existing"] == {"T": row["target"], "R": row["regression"], "scored": True}
            and set(prefix["thread_sha256s"]) == e8.first._threads([row])
            and prefix["cross_696_not_replayed"] is True, "the independently audited prefix changed")
    require(admission["retained_prefix"] == RETAINED_PREFIX
            and admission["retained_prefix_actual_root_readback"] == RETAINED_PREFIX_ROOT,
            "the exact retained-prefix records differ")
    proved = load(RETAINED_PREFIX_ROOT)
    tools = load(proved["original_tools"])
    actual = proved["actual_OS_wait"]
    require(proved["schema"] == "personal-memory/e9-first-cell-prefix-root-readback/v1"
            and proved["issuer"] == "/root" and proved["status"] == "VERIFIED_SAVED_FIRST_CELL_AUDITOR_ACTUAL_OS_ZERO"
            and proved["prefix"] == RETAINED_PREFIX and proved["formal_existing"] == prefix["formal_existing"]
            and proved["actual_original_audit_cell_calls"] == 1
            and proved["first_cell_reexecuted_or_regraded"] is False
            and proved["all_prefix_raw_fresh"] is True and proved["paid_launch_authorized"] is False
            and tools["subsequent"] == [] and tools["start"].get("session_id") is None
            and type(tools["start"]["exit_code"]) is int
            and tools["start"]["exit_code"] == actual["exit_code"] == 0
            and tools["start"]["chunk_id"] == actual["chunk"] and actual["session"] is None and actual["interims"] == 0,
            "the original prefix auditor tool did not prove an actual clean exit")
    require(go["schema"] == "personal-memory/e9-r77-suffix-launch-go/v1"
            and go["status"] == "READY_FOR_SINGLE_R77_SUFFIX"
            and go["launch_owner"] == "/root"
            and (go["round"], go["global_round"]) == (ROUND, GLOBAL_ROUND)
            and go["admission"] == admitted and go["original_plan"] == ORIGINAL_PLAN
            and go["original_stop"] == authority["original_stop"]
            and go["suffix_cells"] == list(SUFFIX_ORDER) and go["execution"] == str(SUFFIX)
            and go["model_dispatch_authorized"] is True and type(go["maximum_executions"]) is int
            and go["maximum_executions"] == 1, "no exact single suffix launch authorization")
    return admitted, admission, go_ref, authority, row


def run_suffix(admission_pin, go_pin):
    require(unstarted(SUFFIX), "the suffix execution is already registered")
    admitted, admission, go, authority, prefix = admission_and_go(admission_pin, go_pin)
    plan = load(ORIGINAL_PLAN, PLAN)
    cells = plan["cells"]
    require(plan["round_number"] == ROUND and tuple(cell["cell_id"] for cell in cells) == ORDER,
            "the full original plan does not match the fixed cell order")
    epoch = RecoveryEpoch(BINDING["sha256"])
    binding, original_admission, _, _ = epoch.verify_admission()
    require(binding == BINDING and original_admission["source_freeze"] == E8_FREEZE,
            "the original E8 runtime binding changed")
    freeze = epoch.verify_freeze(E8_FREEZE)
    campaign = e8._native()
    prior = campaign.prior

    def credit_open():
        e8.old._credit_open(campaign)
        for execution in (ORIGINAL, SUFFIX):
            campaign._credit_open(absolute(execution))

    def verify_lease():
        e8.second._verify_role_lease(admitted, go, ORIGINAL_PLAN, ORIGINAL_GO, ORIGINAL_REQUEST,
                                    authority["original_stop"], authority["first_audit"],
                                    authority["failure_closure"], RETAINED_PREFIX, RETAINED_PREFIX_ROOT,
                                    ORIGINAL_LAUNCH, BINDING, E8_FREEZE, AUTHORIZATION, METHODS,
                                    epoch.refs["runtime_descriptor"],
                                    epoch.refs["qualification"])
        verify_source_freeze(admission["source_freeze"])
        epoch.verify_tool_plan(absolute(PLAN), plan)
        e8.old.verify_equipment(plan["environment"])
        registered_unstarted()
        e8.second._verify_future_empty(ROUND)
        credit_open()

    with ExitStack() as stack:
        for lock in (prior.base.GUARD, prior.base.GUARD / "campaign"):
            stack.enter_context(prior._lock(lock))
        require(unstarted(SUFFIX), "the suffix execution was registered before locking")
        verify_lease()
        reporting.preflight_round_go(epoch, PLAN, ORIGINAL_PLAN["sha256"], ORIGINAL_GO["sha256"], plan)
        frozen, proposal, spec, question = epoch.validate(plan, plan_path=absolute(PLAN))
        history, _, _ = epoch.native_epoch(campaign, freeze)
        _, old_threads = history(proposal)
        threads = e8.first._with_fresh(old_threads, [prefix])
        require(len(threads) == len(old_threads) + 2, "the sole retained cell must add two fresh role threads")
        starts = 4 * (ROUND - 1) + 1
        e8.old.check_capacity(starts, len(threads) - e8.old.HISTORICAL_ROLES, len(SUFFIX_ORDER))
        root = prior.repo_pair._new_output(absolute(SUFFIX))
        write_new(root / "request.json", {"schema": e8.SCHEMA, "plan_path": ORIGINAL_PLAN["path"],
                  "plan_sha256": ORIGINAL_PLAN["sha256"], "os_pid": os.getpid(),
                  "started_at_utc": prior.base._now()})
        (root / "cells").mkdir()
        rows, status, error, active = [], "completed", None, None

        def before_role(cell, execution, role):
            verify_lease()
            require(execution == root and active is cell and cell is cells[len(rows) + 1],
                    "the current role is not in the next exact original suffix cell")
            remaining = len(SUFFIX_ORDER) - len(rows)
            retained = len(threads) - e8.old.HISTORICAL_ROLES
            e8.old.check_capacity(starts + len(rows), retained, remaining)
            location = root / "cells" / cell["cell_id"]
            if role == "cell":
                require(unstarted(location), "the physical cell is already registered")
            else:
                request = location / "xarray" / cell["arm"] / "request.json"
                require(role in e8.ROLES and load(file_ref(request), request) == e8.old.expected_cell_request(cell)
                        and unstarted(request.with_name(f"{role}.json")),
                        "the original role request or one-call lease differs")

        scoped = epoch._scoped_arm(campaign, freeze, before_role, ORIGINAL_PLAN["sha256"])
        try:
            for cell in cells[1:]:
                active = cell
                for settled in rows:
                    e8.first._verify_scored_binding(SUFFIX, settled)
                prior.base._progress(root, phase="cell_starting", cell_id=cell["cell_id"], protocol=cell["protocol"],
                                     arm=cell["arm"], completed_cells=len(rows))
                row = scoped(plan, frozen, proposal, spec, question, cell, root, threads)
                require(e8.third._cell_identity(row) == e8.third._cell_identity(cell),
                        "the saved suffix row changed its frozen cell identity")
                rows.append(row)
                active = None
                prior.base._progress(root, phase="cell_closed", cell_id=row["cell_id"], target=row["target"],
                                     regression=row["regression"], status=row["status"], completed_cells=len(rows))
                if row["credit_stop"]:
                    raise prior.base.NativeStop("stopped_credit_exhausted")
                credit_open()
                require(e8.old._settled_row(row), "the suffix produced an unqualified cell")
        except prior.base.NativeStop as exc:
            status = str(exc)
        except (Exception, SystemExit) as exc:
            status = ("stopped_credit_exhausted" if (root / "credit-stop.json").exists()
                      else "stopped_execution_exception")
            error = type(exc).__name__
        finally:
            for process in tuple(prior.base._ACTIVE_PROCESSES):
                prior.base._kill_owned(process)
        diagnostic, diagnostic_status = e8.guard_diagnostic(
            root / "source-guard-stop.json", error_type=error, controller_status=status,
            identity=e8.cell_identity(plan, active) if active else None,
            guard_pin=freeze["auxiliary_sources"][str(e8.GUARD_SOURCE)])
        write_new(root / "closed.json", {"schema": SCHEMA, "plan_sha256": ORIGINAL_PLAN["sha256"],
                  "original_stop": authority["original_stop"], "status": status, "error_type": error,
                  "active_or_partial_cell": active["cell_id"] if active else None, "cells": rows,
                  "source_guard_diagnostic": diagnostic, "source_guard_diagnostic_status": diagnostic_status,
                  "new_cards_written": 0, "production_promoted": False,
                  "controller_os_wait": "external_observer_required"})
        prior.base._progress(root, phase="controller_closed", status=status, completed_cells=len(rows), error_type=error)
    return int(status != "completed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--admission-sha256", required=True)
    parser.add_argument("--go-sha256", required=True)
    args = parser.parse_args(argv)
    return run_suffix(args.admission_sha256, args.go_sha256)


if __name__ == "__main__":
    raise SystemExit(main())
