"""Prospectively admitted tool epoch; keep all original components immutable."""

from __future__ import annotations

import json
from pathlib import Path
import re
from types import SimpleNamespace

from . import mechanism_campaign_sixth_continuation as old

ROOT, CAMPAIGN, SCHEMA = old.ROOT, old.CAMPAIGN, old.SCHEMA
first, second, third = old.first, old.second, old.third
ORDER, ROLES, LIMIT = old.ORDER, old.ROLES, old.LIMIT
EPOCH = CAMPAIGN / "continuation-007"
FREEZE = EPOCH / "source-freeze-001.json"
ADMISSION = EPOCH / "admission-001.json"
AUTHORIZATION = old.AUTHORIZATION
AMENDMENT = old.reference(EPOCH / "authorization-001.json",
    "2ad627690685c8c39620c79758ac0139c825886a918fcc386ccdef7c87d38207")
METHODS = old.reference(EPOCH / "prospective-methods-001.json",
    "99f4eff10456f3199a1bc688992d0e3660d4c936fe1fc96803bd68eb683ad83a")
HISTORY_BASELINE = old.reference(EPOCH / "historical-protection-root-baseline-001.json",
    "8fde4f647258b86dce7fb2f525b7334e5a0ef3bbda0e746745cc0338a7ef0305")
PREVIOUS_PUBLICATION = old.reference(old.EPOCH / "r74-publication-independent-root-readback-001.json",
    "a9bea2b837d0e1a29fea27c1bd0fe82619afb2cc9ca617e17b270f47a202bee6")
OLD_CONTROL_PLAN = old.reference(CAMPAIGN / "rounds/round-074/prepare-001/plan.json",
    "681dc6da45a449f398af2927994e1ddb4c36df3461996e282755ddc8d0033e88")
SOURCE_PATHS = frozenset(Path("tools/personal_memory") / name for name in (
    "validation_handoff_v1.py", "mechanism_handoff_bindings_v1.py",
    "mechanism_campaign_seventh_continuation.py",
    "mechanism_campaign_seventh_continuation_reporting.py",
))
TOOL_PATHS = frozenset(Path("tools/personal_memory") / name for name in (
    "validation_handoff_v1.py", "mechanism_handoff_bindings_v1.py",
))
QUALIFICATION_SOURCE_PATHS = TOOL_PATHS | {
    Path("tests/unit/test_mechanism_handoff_bindings_v1.py"),
}
QUALIFICATION_READBACK = old.reference(EPOCH / "production-checker-qualified-root-readback-001.json",
    "a24ed5d6141cd048410777c28774c22c0db1224a73002a656168ed333ed79689")
EQUIPMENT, GUARD_SOURCE = old.EQUIPMENT, old.GUARD_SOURCE
absolute, file_ref, reference = old.absolute, old.file_ref, old.reference
load, require, write_new, isolated = old.load, old.require, old.write_new, old.isolated
_directory_unstarted = old._directory_unstarted
verify_round_archive, verify_role_equipment = old.verify_round_archive, old.verify_role_equipment
guard_diagnostic, cell_identity = first.guard_diagnostic, first.cell_identity
_native = first._native


def _next_number(number):
    require(type(number) is int and 75 <= number <= LIMIT,
            "this separately authorized tool epoch starts at round75, without resetting100")
    return number


def verify_authorities():
    """c206 validates original fixed components; it does not alone authorize tools."""
    campaign = _native()
    authority = campaign._authority(AUTHORIZATION)
    amendment, methods = load(AMENDMENT), load(METHODS)
    require(amendment["approved"] is True and amendment["issuer"] == "/root"
            and amendment["inherits"] == AUTHORIZATION
            and amendment["predecessor"] == PREVIOUS_PUBLICATION
            and amendment["completed_before_amendment"] == 74
            and amendment["remaining_rounds_upper_bound"] == 26
            and amendment["paid_launch_authorized_by_this_record_alone"] is False,
            "the actual new user tool amendment is independently required")
    require(methods["status"] == "APPROVED_PROSPECTIVE_METHOD_NOT_LAUNCH_GO"
            and methods["authorization"] == AMENDMENT
            and methods["historical_boundary"]["new_tool_epoch_first_round"] == 75
            and methods["historical_boundary"]["absolute_maximum_rounds"] == LIMIT
            and methods["four_cells_in_order"] == list(ORDER)
            and methods["T_adoption_formula"] == amendment["stop_formula"]
            and methods["R_used_for_adoption"] is False,
            "the prospectively approved bundled comparison differs")
    load(PREVIOUS_PUBLICATION)
    return authority, amendment, methods


def _authority(ref):
    require(ref == AUTHORIZATION, "legacy fixed-component authorization must stay byte-exact")
    return verify_authorities()[0]


def _old_basis():
    _, admission, original, rows = old.verify_admission()
    return original, rows, old.verify_freeze(admission["source_freeze"], original)


def expected_freeze():
    verify_authorities()
    original, _, previous = _old_basis()
    additions = {str(path): file_ref(path)["sha256"] for path in SOURCE_PATHS}
    require(not previous["paid_sources"].keys() & additions.keys(),
            "new epoch files cannot overwrite old paid sources")
    paid = {**previous["paid_sources"], **additions}
    require(len(paid) == len({Path(path).name for path in paid}),
            "all source archive basenames must remain unique")
    return {
        "schema": "personal-memory/tool-epoch-source-freeze/v1",
        "epoch": str(EPOCH), "authorization": AMENDMENT, "methods": METHODS,
        "original_authorization": AUTHORIZATION, "prior_freeze": file_ref(old.FREEZE),
        "original_plan": old.ORIGINAL_INPUTS["plan"], "historical_protection": HISTORY_BASELINE,
        "paid_sources": paid, "auxiliary_sources": previous["auxiliary_sources"],
        "candidate_only_tool_sources": {str(p): additions[str(p)] for p in TOOL_PATHS},
        "qualification_sources": {str(p): file_ref(p)["sha256"] for p in QUALIFICATION_SOURCE_PATHS},
        "qualified_equipment": EQUIPMENT,
        "source_archive": {name: reference(EPOCH / "source-archive-001" / Path(name).name, pin)
                           for name, pin in paid.items()},
    }


def verify_freeze(ref, original=None):
    frozen = load(ref, FREEZE)
    if original is not None:
        require(original == load(old.ORIGINAL_INPUTS["plan"]), "the parent original plan differs")
    require(frozen == expected_freeze(), "the new tool epoch source freeze differs")
    for table in (frozen["paid_sources"], frozen["auxiliary_sources"]):
        for path, pin in table.items():
            old._verify(reference(path, pin))
    for ref in frozen["source_archive"].values():
        old._verify(ref)
    for path, pin in frozen["qualification_sources"].items():
        old._verify(reference(path, pin))
    baseline = load(HISTORY_BASELINE)
    require(baseline["fixed_raw_count"] == len(baseline["fixed_raw_sha256"]) == 7135
            and baseline["guard_bodies_parsed"] is False,
            "the actual protected-history baseline differs")
    return frozen


def verify_epoch_source_evidence(freeze, qualification, source_review):
    """Validate public source-evidence documents without IO or authority mocks.

    This checks source compatibility and the recorded bounded qualification,
    not whether an oracle is correct or any native model path was exercised.
    """
    required_qualified = {str(path) for path in QUALIFICATION_SOURCE_PATHS}
    qualified = freeze["qualification_sources"]
    require(type(qualified) is dict and set(qualified) == required_qualified
            and all(type(pin) is str and re.fullmatch(r"[0-9a-f]{64}", pin)
                    for pin in qualified.values()),
            "qualification must bind the exact backend, binding and real checker test")
    runtime = {str(path): freeze["paid_sources"][str(path)] for path in SOURCE_PATHS}
    require(all(qualified[str(path)] == runtime[str(path)] for path in TOOL_PATHS),
            "qualified tool code must equal the runtime code in the new freeze")
    require(qualification["schema"] == "personal-memory/qualified-public-handoff-checker-root-readback/v1"
            and qualification["status"] == "VERIFIED_PROVIDER_FREE_QUALIFIED_CHECKER_HANDOFF"
            and qualification["issuer"] == "/root"
            and qualification["source_before"] == qualification["source_after"] == qualified
            and type(qualification["actual_os_wait_exit"]) is int
            and qualification["actual_os_wait_exit"] == 0,
            "actual checker qualification must match the current source graph and true zero wait")
    runs = qualification["observed_role_runs"]
    require(type(runs) is dict and runs == {"implementation": 1, "review": 2}
            and all(type(value) is int for value in runs.values())
            and all(qualification[key] is True for key in (
                "all_registered_manifests_complete", "base_environment_verified",
                "exact_owned_absence_closed", "owned_temporary_root_absent"))
            and all(qualification[key] is False for key in (
                "native_submission_proven", "model_delivery_proven",
                "semantic_use_proven", "formal_T_R_computed")),
            "the bounded real checker lifecycle and its unexercised scopes must stay explicit")
    require(source_review["schema"] == "personal-memory/tool-epoch-source-review-coverage/v1"
            and source_review["status"] == "INDEPENDENTLY_REVIEWED_RUNTIME_SOURCE_GRAPH"
            and source_review["issuer"] == "/root"
            and source_review["reviewed_runtime_source_sha256"] == runtime
            and not {"source_freeze", "admission"} & source_review.keys(),
            "independent coverage must name exactly the actual four new runtime sources")
    refs = source_review["independent_review_refs"]
    require(type(refs) is list and refs
            and all(type(ref) is dict and {"path", "sha256"} <= set(ref)
                    and type(ref["path"]) is str and ref["path"]
                    and not Path(ref["path"]).is_absolute() and ".." not in Path(ref["path"]).parts
                    and type(ref["sha256"]) is str
                    and re.fullmatch(r"[0-9a-f]{64}", ref["sha256"]) for ref in refs),
            "actual independent peer receipt commitments are required")


def verify_admission(pin=None):
    verify_authorities()
    ref = file_ref(ADMISSION)
    require(pin is None or ref["sha256"] == pin, "the exact epoch admission is required")
    admission = load(ref, ADMISSION)
    require(admission["schema"] == "personal-memory/public-handoff-tool-epoch-admission/v1"
            and admission["issuer"] == "/root"
            and admission["status"] == "ADMIT_FROZEN_TOOL_EPOCH_AFTER_PROVIDER_FREE_QUALIFICATION"
            and admission["authorization"] == AMENDMENT
            and admission["original_authorization"] == AUTHORIZATION
            and admission["methods"] == METHODS
            and admission["predecessor"] == PREVIOUS_PUBLICATION
            and admission["historical_protection"] == HISTORY_BASELINE
            and admission["first_round"] == 75 and admission["last_round"] == LIMIT
            and admission["provider_free_qualification_completed"] is True
            and admission["independent_source_review_completed"] is True
            and admission["paid_launch_authorized"] is False,
            "source authoring or user authority alone is not qualified epoch admission")
    require(type(admission["qualification_refs"]) is list and admission["qualification_refs"]
            and type(admission["independent_review_refs"]) is list and admission["independent_review_refs"],
            "actual qualification and independent review references are required")
    for ref in (*admission["qualification_refs"], *admission["independent_review_refs"]):
        old._verify(ref)
    freeze = verify_freeze(admission["source_freeze"])
    require(admission["qualification_readback"] == QUALIFICATION_READBACK
            and admission["qualification_readback"] in admission["qualification_refs"]
            and admission["source_review_coverage"] in admission["independent_review_refs"],
            "admission must name the actual checker proof and source-review coverage")
    qualification = load(admission["qualification_readback"])
    source_review = load(admission["source_review_coverage"])
    verify_epoch_source_evidence(freeze, qualification, source_review)
    old._verify(qualification["actual_tool_envelopes"])
    for ref in source_review["independent_review_refs"]:
        old._verify(ref)
    original, rows, _ = _old_basis()
    return file_ref(ADMISSION), admission, original, rows


def expected_tool_epoch(proposal, admission_ref, admission, freeze):
    return {
        "epoch": str(EPOCH), "authorization": AMENDMENT, "methods": METHODS,
        "original_authorization": AUTHORIZATION, "admission": admission_ref,
        "source_freeze": admission["source_freeze"],
        "candidate_only_tool_sources": freeze["candidate_only_tool_sources"],
        "candidate_operational_instructions": proposal["protocols"]["candidate"],
        "enabled_protocols": ["candidate"], "enabled_arms": ["memory", "none"],
        "incumbent_tools": "unchanged_E6_PytestTempBindings",
        "estimand": "bundled_tool_plus_frozen_operational_instructions",
    }


def _tool_proposal(proposal, admission_ref, admission, freeze):
    _next_number(proposal["round"])
    require(proposal["authorization"] == AUTHORIZATION,
            "the proposal must retain the original fixed-component authorization")
    require(proposal["tool_epoch"] == expected_tool_epoch(proposal, admission_ref, admission, freeze),
            "proposal must explicitly bind the new authority, code, scope and exact operations text")


def _verify_incumbent_previews(plan):
    previous = load(OLD_CONTROL_PLAN)
    older = {cell["cell_id"]: cell for cell in previous["cells"] if cell["protocol"] == "incumbent"}
    for cell in plan["cells"]:
        if cell["protocol"] != "incumbent":
            continue
        old_cell = older[cell["cell_id"]]
        for role in ROLES:
            before = load(old_cell["role_prompt_refs"][role])
            after = load(cell["role_prompt_refs"][role])
            require(before["role"] == after["role"] == role
                    and before["input"].encode() == after["input"].encode()
                    and old_cell["case"]["exposure"][cell["arm"]][role]
                    == cell["case"]["exposure"][cell["arm"]][role],
                    "an incumbent must retain its exact original full stdin and historical packet")


def prepared_epoch_path(plan_path):
    return Path(plan_path).parent / "preparedtool-epoch.json"


def _prepared_epoch(plan_path, plan):
    return {
        "schema": "personal-memory/prepared-public-handoff-tool-epoch/v1",
        "plan": file_ref(plan_path), "proposal": plan["proposal"],
        "original_authorization": AUTHORIZATION,
        "tool_epoch": load(plan["proposal"])["tool_epoch"],
    }


def verify_tool_plan(plan_path, plan, *, sidecar=True):
    admission_ref, admission, _, _ = verify_admission()
    freeze = verify_freeze(admission["source_freeze"])
    require(plan["authorization"] == AUTHORIZATION
            and plan["source_pins"] == freeze["paid_sources"],
            "the legacy plan must bind the old fixed components and actual new frozen sources")
    proposal = load(plan["proposal"])
    _tool_proposal(proposal, admission_ref, admission, freeze)
    _verify_incumbent_previews(plan)
    if sidecar:
        path = prepared_epoch_path(plan_path)
        require(load(file_ref(path), path) == _prepared_epoch(plan_path, plan),
                "the separate prepared tool record is detached from its exact plan")
    return admission_ref, admission, freeze, proposal


def native_epoch(campaign, freeze):
    facade = SimpleNamespace(**{**vars(campaign), "_authority": _authority})
    return isolated(second.native_epoch, history_round=old.history_round,
                    _metadata_closed=verify_historical_ordinary)(facade, freeze)


def validate(plan, *, plan_path):
    _, _, freeze, _ = verify_tool_plan(plan_path, plan)
    _, original_validate, _ = native_epoch(_native(), freeze)
    return original_validate(plan)


def prepare_round(proposal_path, output, admission_pin):
    admitted, admission, _, _ = verify_admission(admission_pin)
    freeze = verify_freeze(admission["source_freeze"])
    campaign = _native()
    proposal = campaign._read_proposal(file_ref(proposal_path))
    _tool_proposal(proposal, admitted, admission, freeze)
    old._credit_open(campaign)
    _, _, original_prepare = native_epoch(campaign, freeze)
    # The legacy record keeps c206. The independently checked E7 entrypoint and
    # explicit proposal/tool sidecar provide the new, separate tool authority.
    plan = original_prepare(absolute(AUTHORIZATION["path"]), AUTHORIZATION["sha256"],
                            absolute(proposal_path), absolute(output))
    path = absolute(output) / "plan.json"
    verify_tool_plan(path, plan, sidecar=False)
    write_new(prepared_epoch_path(path), _prepared_epoch(path, plan))
    validate(plan, plan_path=path)
    return plan


def archive_round_sources(plan_path, pin):
    from .mechanism_campaign_seventh_continuation_reporting import inspect_proposal

    path = absolute(plan_path)
    plan = load(reference(path.relative_to(ROOT), pin), path)
    verify_tool_plan(path, plan)
    return isolated(third._archive_round_sources, _next_number=_next_number,
                    verify_admission=verify_admission, verify_freeze=verify_freeze)(
                        path, pin, inspect_proposal)


def _public_egress(scope, definition):
    # The service additionally checks exact registered bytes, path, redaction,
    # source/session ownership and the bound public workspace lifetime.
    return definition.scope == scope and definition.source_path.startswith(".lab_validation/checks/")


def _scoped_arm(campaign, freeze, before_role, plan_pin):
    from .mechanism_pytest_temp_bindings_v2 import PytestTempBindings

    def arm(plan, frozen, proposal, spec, question, cell, root, threads):
        before_role(cell, root, "cell")
        scratch = old._cell_equipment(root, cell, plan_pin, plan["environment"])
        candidate = cell["protocol"] == "candidate"
        if candidate:
            from .mechanism_handoff_bindings_v1 import HandoffBindings
            from .validation_handoff_v1 import HandoffScope
            base = HandoffBindings
        else:
            base = PytestTempBindings

        class ScopedBindings(base):
            def __init__(self, *args, **kwargs):
                extra = {}
                if candidate:
                    scope = HandoffScope(str(EPOCH), plan["round_number"], cell["case"]["task_id"],
                                         cell["cell_id"], cell["arm"])
                    extra = {"handoff_scope": scope,
                             "handoff_allows": lambda definition: _public_egress(scope, definition)}
                super().__init__(*args, temp_extension_ref=EQUIPMENT["extension_manifest"],
                                 temp_scratch_parent=scratch, **extra, **kwargs)

            def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
                before_role(cell, root, role)
                old._credit_open(campaign)
                campaign._credit_open(self.credit_root)
                terminal = super().run_role(provider, workspace, public_task_text, role, memory_text, seconds)
                if terminal["credit_observation"] != "confirmed":
                    old._observe_or_retain_terminal(
                        self, workspace, role, terminal,
                        cell["case"]["exposure"][cell["arm"]][role], plan["environment"])
                return terminal

        prior = SimpleNamespace(**{**vars(campaign.prior), "ProtocolBindings": ScopedBindings})
        run = isolated(campaign._arm, prior=prior)
        namespace = SimpleNamespace(**{**vars(campaign), "_arm": run})
        row = first._arm_wrapper(namespace, freeze)(
            plan, frozen, proposal, spec, question, cell, root, threads)
        if not row["credit_stop"] and old._settled_row(row):
            verify_role_equipment(root, cell, row, plan_pin)
            audit_handoff_sidecars(root, plan, cell, row)
        return row
    return arm


def audit_handoff_sidecars(execution, plan, cell, row):
    directory = absolute(execution) / "cells" / cell["cell_id"] / "xarray" / cell["arm"]
    manifests = {role: file_ref(directory / "verification" / role / "manifest.json")
                 for role in row["roles"]}
    lifetime_id = None
    for role in row["roles"]:
        manifest_path = directory / "verification" / role / "manifest.json"
        sidecar = manifest_path.with_name("handoff-receipt.json")
        if cell["protocol"] == "incumbent":
            require(_directory_unstarted(sidecar), "original-tool controls cannot gain a handoff session")
            continue
        ref = file_ref(sidecar)
        require(row["evidence_pins"].get(str(sidecar)) == ref["sha256"],
                "the original audit must pin the actual handoff sidecar")
        value = load(ref, sidecar)
        manifest = load(manifests[role], manifest_path)
        require(value["schema"] == "personal-memory/validation-handoff/v1"
                and value["role"] == role and value["session_id"] == manifest["session_id"]
                and value["scope"] == {"epoch": str(EPOCH), "round_number": plan["round_number"],
                                      "task_id": cell["case"]["task_id"],
                                      "cell_id": cell["cell_id"], "arm": cell["arm"]}
                and value["local_validation_manifest_sha256"] == manifests[role]["sha256"]
                and value["semantic_classification_verified"] is False
                and value["provider_delivery_verified"] is False,
                "handoff evidence must bind its exact role, scope and local manifest")
        token = value.get("workspace_lifetime_id")
        require(type(token) is str and re.fullmatch(r"[0-9a-f]{32}", token),
                "handoff evidence needs an actual typed workspace lifetime token")
        if lifetime_id is None:
            lifetime_id = token
        else:
            require(token == lifetime_id, "implementation and review workspace lifetimes differ")
        if role == "implementation":
            require(value["implementation_manifest_sha256"] == manifests[role]["sha256"],
                    "implementation handoff must name its own actual manifest")
        if role == "review":
            require("implementation" in manifests
                    and value["implementation_manifest_sha256"] == manifests["implementation"]["sha256"],
                    "review handoff cannot name another implementation journal")


def run_round(path, pin, output, go_pin):
    from .mechanism_campaign_seventh_continuation_reporting import preflight_round_go

    path = absolute(path)
    plan = load(reference(path.relative_to(ROOT), pin), path)
    number = _next_number(plan["round_number"])
    admitted, admission, _, _ = verify_admission()
    freeze = verify_freeze(admission["source_freeze"])
    preflight_round_go(path, pin, go_pin, plan)
    campaign = _native()
    old._credit_open(campaign)
    history, _, _ = native_epoch(campaign, freeze)
    _, threads = history(load(plan["proposal"]))
    old.check_capacity(4 * (number - 1), len(threads) - old.HISTORICAL_ROLES, len(ORDER))
    go_ref = reference(CAMPAIGN / "rounds" / f"round-{number:03d}/launch-go.json", go_pin)

    def under_lease():
        second._verify_role_lease(admitted, go_ref, reference(path.relative_to(ROOT), pin),
                                 admission["source_freeze"], AMENDMENT, METHODS)
        verify_tool_plan(path, plan)
        old.verify_equipment(plan["environment"])
        second._verify_future_empty(number)
        old._credit_open(campaign)
        old.check_capacity(4 * (number - 1), len(threads) - old.HISTORICAL_ROLES, len(ORDER))

    def validate_under_lane(candidate):
        require(candidate == plan, "the locked plan differs")
        under_lease()
        preflight_round_go(path, pin, go_pin, plan)
        return validate(candidate, plan_path=path)

    def before_role(cell, root, role):
        under_lease()
        require(absolute(root) == absolute(output) and cell in plan["cells"], "unexpected cell dispatch")
        campaign._credit_open(root)
        location = root / "cells" / cell["cell_id"]
        if role == "cell":
            require(_directory_unstarted(location), "an original cell cannot be retried")
        else:
            request = location / "xarray" / cell["arm"] / "request.json"
            require(load(file_ref(request), request) == old.expected_cell_request(cell)
                    and _directory_unstarted(request.with_name(f"{role}.json")),
                    "the exact role request or single-role lease differs")

    scoped = _scoped_arm(campaign, freeze, before_role, pin)

    def arm(*args, **kwargs):
        row = scoped(*args, **kwargs)
        if not row["credit_stop"]:
            require(old._settled_row(row), "an unqualified result stops the tool epoch")
        return row

    return isolated(campaign.run, _history_state=history, validate=validate_under_lane, _arm=arm)(
        path, pin, output, AUTHORIZATION["sha256"])


def verify_historical_ordinary(round_dir, number, *, anchor=None):
    if number <= 74:
        return old.history_round(round_dir, number, old.verify_historical_ordinary, anchor=anchor)
    _next_number(number)
    proof = second._metadata_closed(round_dir, number, anchor=anchor)
    request = load(file_ref(Path(round_dir) / "execution-001/request.json"))
    path = absolute(request["plan_path"])
    verify_tool_plan(path, proof.plan)
    from .mechanism_campaign_seventh_continuation_reporting import preflight_round_go
    closure = load(proof.closure_ref)
    preflight_round_go(path, request["plan_sha256"], closure["launch_go_sha256"], proof.plan)
    for cell, row in zip(proof.plan["cells"], proof.closed["cells"], strict=True):
        verify_role_equipment(Path(round_dir) / "execution-001", cell, row, request["plan_sha256"])
        audit_handoff_sidecars(Path(round_dir) / "execution-001", proof.plan, cell, row)
    return proof


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prepare = sub.add_parser("prepare-round")
    prepare.add_argument("--proposal", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--admission-sha256", required=True)
    archive = sub.add_parser("archive-round-sources")
    archive.add_argument("--plan", type=Path, required=True)
    archive.add_argument("--plan-sha256", required=True)
    run = sub.add_parser("run-round")
    run.add_argument("--plan", type=Path, required=True)
    run.add_argument("--plan-sha256", required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--launch-go-sha256", required=True)
    args = parser.parse_args(argv)
    if args.action == "prepare-round":
        print(json.dumps(prepare_round(args.proposal, args.output, args.admission_sha256), sort_keys=True))
    elif args.action == "archive-round-sources":
        print(json.dumps(archive_round_sources(args.plan, args.plan_sha256), sort_keys=True))
    else:
        return run_round(args.plan, args.plan_sha256, args.output, args.launch_go_sha256)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
