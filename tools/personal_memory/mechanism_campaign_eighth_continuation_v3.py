"""Candidate-only public Docker checker epoch. Prior epoch files stay unchanged."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

from . import mechanism_campaign_seventh_continuation as prior

ROOT, CAMPAIGN, SCHEMA = prior.ROOT, prior.CAMPAIGN, prior.SCHEMA
first, second, third, old = prior.first, prior.second, prior.third, prior.old
ORDER, ROLES, LIMIT = prior.ORDER, prior.ROLES, prior.LIMIT
EQUIPMENT, GUARD_SOURCE = prior.EQUIPMENT, prior.GUARD_SOURCE
AUTHORIZATION = prior.AUTHORIZATION
EPOCH = CAMPAIGN / "continuation-008"
BINDING = EPOCH / "epoch-binding-001.json"
FREEZE = EPOCH / "source-freeze-001.json"
AMENDMENT = prior.reference(EPOCH / "authorization-001.json",
    "6cb469c8f0e3728240ad903ddd083541041aa6f48b638843bc061cbbf71db07e")
METHODS = prior.reference(EPOCH / "prospective-methods-001.json",
    "bd84fd8777c577b1d3f3baa77789a24608298b979b9f65241673ce955febbb69")
AUTHOR = prior.reference(EPOCH / "epoch-source-author-decision-001.json",
    "f71c8607e56bacade4e6f8927f8d0b510da53375eb4081359e323124c4ad613a")
PREDECESSOR = prior.reference(prior.EPOCH / "r76-publication-independent-root-readback-001.json",
    "9829c8f02d6858e256233298ae9cff5025e5ed3e90cd77c8599bf39db537697b")
CALIBRATION = prior.reference(prior.EPOCH / "public-source-route-calibration-002/run-001/outcome.json",
    "193dd4583dee7e20f7e9142a5eec64e524bdc49cd2fe1619faed41e5dfe1cce3")
CALIBRATION_ROOT = prior.reference(prior.EPOCH / "r76-public-calibration-run002-root-readback-001.json",
    "3116bb611c88624fe627156523106ae3a92aa57db54a361b930bfa8b443e525e")
CALIBRATION_ABSENCE = prior.reference(prior.EPOCH / "r76-public-calibration-run002-exact-owned-absence-001.json",
    "ed9eb3121d23b37a8da9db24abeebfd5ce8bbfffb348533dfa0bdca81d04cb81")
EXECUTION_PROJECTION = prior.reference(prior.EPOCH / "r76-public-calibration-exact-task-environment-execution-projection-001.json",
    "14f3e2669e362e88e5945d8edcfae228539167efc3f99c760ad3b97a0c6e5678")
RUNTIME_CANDIDATE = prior.reference(EPOCH / "public-runtime-candidate-descriptor-001.json",
    "fc5a6be868fcfbc0d799eb2db1bf71e5f076cad2564ab9d2180fafaf970b7629")
SOURCE_PATHS = frozenset(Path("tools/personal_memory") / name for name in (
    "validation_docker_runtime_v1.py", "mechanism_docker_handoff_bindings_v1.py",
    "mechanism_docker_handoff_bindings_v2.py",
    "mechanism_campaign_eighth_continuation_v3.py", "mechanism_campaign_eighth_continuation_reporting_v3.py",
))
TOOL_PATHS = frozenset(path for path in SOURCE_PATHS if "campaign" not in path.name)
RUNTIME_SCHEMA = "personal-memory/registered-public-docker-runtime/v1"
RUNTIME_FILE = "docker-runtime-session.json"
HANDOFF_FILE = "handoff-receipt.json"
ABSENCE_FILE = "independent-public-docker-closure-001.json"
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
absolute, file_ref, reference = prior.absolute, prior.file_ref, prior.reference
load, require, write_new, isolated = prior.load, prior.require, prior.write_new, prior.isolated
verify_round_archive = prior.verify_round_archive
cell_identity, guard_diagnostic = prior.cell_identity, prior.guard_diagnostic
_native, _directory_unstarted = prior._native, prior._directory_unstarted


def _next_number(number):
    require(type(number) is int and 77 <= number <= LIMIT,
            "the public Docker epoch starts at 77 without resetting the original limit")
    return number


def _exact_ref(ref, *, scope=None):
    require(type(ref) is dict and set(ref) == {"path", "sha256"}
            and type(ref["path"]) is str and type(ref["sha256"]) is str
            and DIGEST.fullmatch(ref["sha256"]), "exact path and SHA-256 required")
    path = Path(ref["path"])
    require(not path.is_absolute() and ".." not in path.parts and str(path) == ref["path"]
            and (scope is None or path.is_relative_to(scope)), "reference escaped its admitted scope")
    old._verify(ref)
    return ref


def _digest_runtime(runtime):
    return sha256(json.dumps(runtime, sort_keys=True).encode()).hexdigest()


def _verify_calibration(descriptor, runtime):
    require(descriptor["public_calibration_actual_outcome"] == CALIBRATION
            and descriptor["public_calibration_root"] == CALIBRATION_ROOT
            and descriptor["public_calibration_independent_closure"] == CALIBRATION_ABSENCE
            and descriptor["original_formal_execution_metadata"] == EXECUTION_PROJECTION,
            "runtime must bind the actual synthetic calibration and its separate closure")
    outcome, report, absence = (load(ref) for ref in (CALIBRATION, CALIBRATION_ROOT, CALIBRATION_ABSENCE))
    require(report["status"] == "VERIFIED_BOUNDED_PUBLIC_SOURCE_ROUTE_ENGINEERING"
            and report["actual_outcome"] == CALIBRATION and report["independent_exact_owned_absence"] == CALIBRATION_ABSENCE
            and absence["after_true_outer_OS_zero"] is True and absence["all_exact_owned_absent"] is True
            and absence["source_outcome_sha256"] == CALIBRATION["sha256"]
            and outcome["status"] == "EXPECTED_PUBLIC_SOURCE_ROUTE_SIGNALS_OBSERVED"
            and outcome["scope"] == "CURRENT_SYNTHETIC_PUBLIC_ENGINEERING_ONLY"
            and outcome["formal_T_R_or_old_scores_changed"] is False and outcome["error"] is None,
            "synthetic calibration proof was not actually closed")
    image = outcome["cached_image_observation"]
    resources = load(EXECUTION_PROJECTION)["projection"]["environment_manifest"]["resources"]
    require(image["image_content_id"] == runtime["image_content_id"]
            and image["os"] + "/" + image["architecture"] == runtime["platform"]
            and image["query_os_exit"] == 0 and runtime["python_root"] == "."
            and {key: runtime[key] for key in ("memory", "pids_limit", "tmpfs_size")} == resources,
            "runtime must use the observed calibrated image and public import layout")
    results = outcome["public_results"]
    require([row["variant"] for row in results] == ["A", "B"] and all(
        row["engineering_status"] == "EXPECTED_PUBLIC_TERMINAL_OBSERVED"
        and row["attestation"]["sys_executable"] == runtime["interpreter"]
        and ".".join(map(str, row["attestation"]["python_version"])) == runtime["python_version"] for row in results),
        "runtime Python identity must come from both actual calibration observations")


def verify_authorities():
    authority, old_amendment, _ = prior.verify_authorities()
    amendment, methods, author = (load(ref) for ref in (AMENDMENT, METHODS, AUTHOR))
    boundary, fixed = methods["historical_boundary"], methods["fixed"]
    require(amendment["issuer"] == "/root" and amendment["approved"] is True
            and amendment["inherits"] == AUTHORIZATION and amendment["prior_tool_authorization"] == prior.AMENDMENT
            and amendment["predecessor"] == PREDECESSOR and amendment["completed_before_amendment"] == 76
            and amendment["maximum_additional_rounds_original"] == LIMIT
            and amendment["remaining_rounds_upper_bound"] == LIMIT - 76
            and amendment["native_launch_owner"] == "/root" and amendment["native_global_limit"] == 1
            and amendment["engineering_Docker_limit"] == 2
            and amendment["paid_launch_authorized_by_this_record_alone"] is False,
            "the specific prospective public Docker authority is required")
    require(methods["status"] == "APPROVED_PROSPECTIVE_METHOD_NOT_LAUNCH_GO"
            and methods["authorization"] == AMENDMENT and methods["four_cells_in_order"] == list(ORDER)
            and boundary["new_tool_epoch_first_round"] == 77 and boundary["absolute_maximum_rounds"] == LIMIT
            and boundary["old_unknown_cells_permanently_protected"] == 6 and boundary["no_previous_cell_retry"] is True
            and (fixed["shared_solver_seconds"], fixed["review_reserve_seconds"], fixed["formal_evaluation_seconds"]) == (900, 240, 180)
            and (fixed["new_semantic_context_limit_per_candidate_role"],
                 fixed["construction_or_affected_case_revision_attempt_limit_per_candidate_role"]) == (2, 4)
            and fixed["memory_rendered_bytes"] == 3603 and fixed["NONE_historical_card_bytes"] == 0
            and fixed["new_card_capture_or_writeback"] == 0 and methods["R_used_for_adoption"] is False
            and methods["T_adoption_formula"] == amendment["stop_formula"] == old_amendment["stop_formula"],
            "fixed original treatment, budgets or T-only rule differed")
    require(author["sourceonly"] is True and author["authorization"] == AMENDMENT
            and author["methods"] == METHODS and author["predecessor"] == PREDECESSOR,
            "source-author record differs")
    load(PREDECESSOR)
    return authority


def _runtime_commitment(arguments):
    return {"schema": RUNTIME_SCHEMA, **arguments, "network": "none", "mount_mode": "read_only_public_stage",
            "container_uid_gid": "65534:65534", "cli_environment_inherited": False}


def _freeze_document(previous, additions, refs, runtime_sha, previous_ref):
    require(not additions.keys() & previous["paid_sources"].keys(), "E8 cannot replace a previously frozen source")
    paid = {**previous["paid_sources"], **additions}
    require(len(paid) == len({Path(name).name for name in paid}), "source archive basenames must be unique")
    return {"schema": "personal-memory/public-docker-tool-epoch-source-freeze/v1", "epoch": str(EPOCH),
            "authorization": AMENDMENT, "methods": METHODS, "original_authorization": AUTHORIZATION,
            "prior_freeze": previous_ref, "original_plan": old.ORIGINAL_INPUTS["plan"],
            **{key: value for key, value in refs.items() if key != "source_freeze"},
            "public_calibration": CALIBRATION, "runtime_commitment_sha256": runtime_sha,
            "paid_sources": paid, "auxiliary_sources": previous["auxiliary_sources"],
            "candidate_only_tool_sources": {str(path): additions[str(path)] for path in sorted(TOOL_PATHS)},
            "qualified_equipment": EQUIPMENT,
            "source_archive": {name: reference(EPOCH / "source-archive-001" / Path(name).name, pin)
                               for name, pin in paid.items()}}


def expected_source_freeze(*, runtime_descriptor, qualification, source_review, historical_protection):
    """Describe the archive before admission. Epoch re-verifies qualification and every archived copy."""
    refs = {"runtime_descriptor": runtime_descriptor, "qualification": qualification,
            "source_review": source_review, "historical_protection": historical_protection}
    for ref in refs.values():
        _exact_ref(ref, scope=EPOCH)
    require(runtime_descriptor == RUNTIME_CANDIDATE, "source freeze requires the exact observed runtime candidate")
    descriptor = load(runtime_descriptor)
    _verify_calibration(descriptor, descriptor["runtime"])
    _, admission, _, _ = prior.verify_admission()
    previous_ref = admission["source_freeze"]
    previous = prior.verify_freeze(previous_ref)
    sources = {str(path): file_ref(path)["sha256"] for path in sorted(SOURCE_PATHS)}
    return _freeze_document(previous, sources, refs, _digest_runtime(_runtime_commitment(descriptor["runtime"])), previous_ref)


class Epoch:
    """Explicit, hash-locked future admission. Constructing it never queries Docker."""

    def __init__(self, pin):
        self.ref = _exact_ref(reference(BINDING, pin), scope=EPOCH)
        self.binding = load(self.ref, BINDING)
        b = self.binding
        require(set(b) == {"schema", "issuer", "status", "authorization", "methods", "predecessor", "source_author",
                           "runtime_descriptor", "qualification", "source_review", "historical_protection", "source_freeze",
                           "paid_launch_authorized"}
                and b["schema"] == "personal-memory/public-docker-tool-epoch-binding/v1"
                and b["issuer"] == "/root" and b["status"] == "ADMIT_FROZEN_PUBLIC_DOCKER_EPOCH_AFTER_QUALIFICATION"
                and b["authorization"] == AMENDMENT and b["methods"] == METHODS and b["predecessor"] == PREDECESSOR
                and b["source_author"] == AUTHOR and b["paid_launch_authorized"] is False,
                "an actual E8 admission binding is required")
        self.original_authority = verify_authorities()
        self.predecessor = load(PREDECESSOR)
        self.previous_admission, old_admission, self.original, self.rows = prior.verify_admission()
        self.previous_freeze = prior.verify_freeze(old_admission["source_freeze"])
        self.refs = {key: _exact_ref(b[key], scope=EPOCH) for key in
                     ("runtime_descriptor", "qualification", "source_review", "historical_protection", "source_freeze")}
        require(self.refs["source_freeze"]["path"] == str(FREEZE), "expected only the fixed E8 source freeze")
        self.history = load(self.refs["historical_protection"])
        historical = self.history["fixed_raw_sha256"]
        require(self.history["schema"] == "personal-memory/public-docker-epoch-history-protection/v1"
                and self.history["issuer"] == "/root" and self.history["predecessor"] == PREDECESSOR
                and self.history["guard_bodies_parsed"] is False and type(historical) is dict
                and self.history["fixed_raw_count"] == len(historical)
                and all(historical.get(path) == sha for path, sha in self.predecessor["raw_input_sha256"].items())
                and historical.get(PREDECESSOR["path"]) == PREDECESSOR["sha256"]
                and all(historical.get(path) == sha for path, sha in load(prior.HISTORY_BASELINE)["fixed_raw_sha256"].items()),
                "E8 must protect the complete prior actual metadata union")
        require(self.refs["runtime_descriptor"] == RUNTIME_CANDIDATE, "runtime must name the exact observed candidate descriptor")
        descriptor = load(self.refs["runtime_descriptor"])
        require(descriptor["schema"] == "personal-memory/prospective-public-runtime-candidate-descriptor/v1"
                and descriptor["issuer"] == "/root"
                and descriptor["status"] == "CANDIDATE_FOR_PROVIDER_FREE_QUALIFICATION_NOT_ADMITTED"
                and descriptor["qualified"] is False and descriptor["paid_launch_authorized"] is False,
                "runtime candidate identity differs from the original observed metadata")
        _exact_ref(descriptor["local_client_metadata"], scope=EPOCH)
        _exact_ref(descriptor["local_metadata_original_tools"], scope=EPOCH)
        self.public_calibration = _exact_ref(descriptor["public_calibration_actual_outcome"], scope=prior.EPOCH)
        self.runtime_arguments = descriptor["runtime"]
        require(type(self.runtime_arguments) is dict and set(self.runtime_arguments) == {
            "docker_executable", "docker_executable_sha256", "local_socket_path", "image_content_id", "platform", "interpreter",
            "python_version", "public_calibration_sha256", "memory", "pids_limit", "tmpfs_size", "python_root"}
            and self.runtime_arguments["public_calibration_sha256"] == self.public_calibration["sha256"],
            "runtime descriptor does not match the admitted public calibration")
        _verify_calibration(descriptor, self.runtime_arguments)
        self.runtime_commitment = _runtime_commitment(self.runtime_arguments)
        self.runtime_sha = _digest_runtime(self.runtime_commitment)
        self.sources = {str(path): file_ref(path)["sha256"] for path in sorted(SOURCE_PATHS)}
        self.tools = {str(path): self.sources[str(path)] for path in sorted(TOOL_PATHS)}
        self._verify_review_and_qualification()
        self.verify_freeze(self.refs["source_freeze"])

    def _verify_review_and_qualification(self):
        proof = load(self.refs["qualification"])
        review = load(self.refs["source_review"])
        require(proof["schema"] == "personal-memory/qualified-public-docker-checker-root-readback/v1"
                and proof["status"] == "VERIFIED_PROVIDER_FREE_QUALIFIED_DOCKER_CHECKER"
                and proof["issuer"] == "/root" and proof["runtime_descriptor"] == self.refs["runtime_descriptor"]
                and proof["runtime_commitment_sha256"] == self.runtime_sha and proof["tool_source_sha256"] == self.tools
                and type(proof["actual_os_wait_exit"]) is int and proof["actual_os_wait_exit"] == 0
                and all(proof[key] is True for key in ("real_public_interface_red_green", "negative_scope_checks_verified",
                                                       "exact_owned_absence_closed"))
                and all(proof[key] is False for key in ("native_submission_proven", "model_delivery_proven",
                                                        "semantic_use_proven", "formal_T_R_computed")),
                "actual provider-free qualified proof does not match the runtime and sources")
        require(review["schema"] == "personal-memory/public-docker-epoch-source-review/v1"
                and review["issuer"] == "/root" and review["status"] == "INDEPENDENTLY_REVIEWED_RUNTIME_SOURCE_GRAPH"
                and review["reviewed_runtime_source_sha256"] == self.sources,
                "independent source coverage must match the exact five additions")
        for refs in (proof["evidence_refs"], review["independent_review_refs"]):
            require(type(refs) is list and refs, "the original qualification and review references are required")
            for ref in refs:
                _exact_ref(ref)

    def expected_freeze(self):
        return _freeze_document(self.previous_freeze, self.sources, self.refs, self.runtime_sha, file_ref(prior.FREEZE))

    def verify_freeze(self, ref, original=None):
        require(ref == self.refs["source_freeze"] and (original is None or original == self.original),
                "E8 freeze differs from its admitted original basis")
        frozen = load(ref, FREEZE)
        require(frozen == self.expected_freeze(), "E8 source freeze does not match real prospective inputs")
        for table in (frozen["paid_sources"], frozen["auxiliary_sources"]):
            for path, pin in table.items():
                _exact_ref(reference(path, pin))
        for ref in frozen["source_archive"].values():
            _exact_ref(ref, scope=EPOCH)
        return frozen

    def verify_admission(self, pin=None):
        require(pin is None or self.ref["sha256"] == pin, "the E8 binding SHA differed")
        _exact_ref(self.ref, scope=EPOCH)
        return self.ref, self.binding, self.original, self.rows

    def expected_tool_epoch(self, proposal, admitted, admission, freeze):
        require(admitted == self.ref and admission == self.binding, "wrong E8 binding")
        return {**prior.expected_tool_epoch(proposal, admitted, admission, freeze),
                "epoch": str(EPOCH), "authorization": AMENDMENT, "methods": METHODS,
                "runtime_descriptor": self.refs["runtime_descriptor"], "runtime_commitment_sha256": self.runtime_sha,
                "candidate_checker_runtime": "qualified_public_Docker_transport_only"}

    def authority(self, ref):
        require(ref == AUTHORIZATION, "original fixed-component authority must remain exact")
        return self.original_authority

    def native_epoch(self, campaign, freeze):
        return isolated(prior.native_epoch, _authority=self.authority,
                        verify_historical_ordinary=self.verify_historical_ordinary)(campaign, freeze)

    def _tool_proposal(self, *args):
        return isolated(prior._tool_proposal, _next_number=_next_number,
                        expected_tool_epoch=self.expected_tool_epoch)(*args)

    def _prepared_epoch(self, path, plan):
        return {**prior._prepared_epoch(path, plan),
                "schema": "personal-memory/prepared-public-docker-tool-epoch/v1", "epoch_binding": self.ref}

    def verify_tool_plan(self, path, plan, *, sidecar=True):
        verify = isolated(prior.verify_tool_plan, verify_admission=self.verify_admission,
                          verify_freeze=self.verify_freeze, _tool_proposal=self._tool_proposal,
                          _prepared_epoch=self._prepared_epoch)
        return verify(path, plan, sidecar=sidecar)

    def _preview_epoch(self, campaign, freeze, proposal):
        from .mechanism_docker_handoff_bindings_v2 import render_runtime_equipment

        original = campaign.prior
        controls = original.ProtocolBindings
        runtime = SimpleNamespace(**self.runtime_arguments)
        protocols = {side: (proposal["protocols"][side]["sha256"], campaign._protocol(proposal, side))
                     for side in ("incumbent", "candidate")}
        require(protocols["incumbent"][0] != protocols["candidate"][0]
                and protocols["incumbent"][1] != protocols["candidate"][1],
                "candidate-only prompt equipment requires distinct frozen protocols")

        class PreviewBindings(controls):
            def __init__(binding, protocol_text, *args, protocol_sha256, **kwargs):
                identity = (protocol_sha256, protocol_text)
                require(identity in protocols.values(), "preview must use one exact frozen protocol")
                binding._preview_candidate = identity == protocols["candidate"]
                super().__init__(protocol_text, *args, protocol_sha256=protocol_sha256, **kwargs)

            def role_prompt(binding, task, role, memory):
                rendered = super().role_prompt(task, role, memory)
                if binding._preview_candidate:
                    return render_runtime_equipment(rendered, binding.environment, runtime)
                return rendered

        # Only the two old metadata functions see the preview adapter. This does
        # not change historical replay, the actual native binding, or imports.
        metadata = SimpleNamespace(**{
            **vars(original),
            "prepare": isolated(original.prepare, ProtocolBindings=PreviewBindings),
            "validate": isolated(original.validate, ProtocolBindings=PreviewBindings),
        })
        prepared_campaign = SimpleNamespace(**{
            **vars(campaign),
            "prepare": isolated(campaign.prepare, prior=metadata),
            "validate": isolated(campaign.validate, prior=metadata),
        })
        return self.native_epoch(prepared_campaign, freeze)

    def validate(self, plan, *, plan_path):
        _, _, freeze, proposal = self.verify_tool_plan(plan_path, plan)
        _, validate_plan, _ = self._preview_epoch(_native(), freeze, proposal)
        return validate_plan(plan)

    def prepare_round(self, proposal_path, output):
        proposal = _native()._read_proposal(file_ref(proposal_path))

        def preview(campaign, freeze):
            return self._preview_epoch(campaign, freeze, proposal)

        return isolated(prior.prepare_round, verify_admission=self.verify_admission, verify_freeze=self.verify_freeze,
                        _tool_proposal=self._tool_proposal, native_epoch=preview,
                        verify_tool_plan=self.verify_tool_plan, _prepared_epoch=self._prepared_epoch,
                        validate=self.validate)(proposal_path, output, self.ref["sha256"])

    def archive_round_sources(self, plan_path, pin):
        from . import mechanism_campaign_eighth_continuation_reporting_v3 as reporting

        path = absolute(plan_path)
        plan = load(reference(path.relative_to(ROOT), pin), path)
        self.verify_tool_plan(path, plan)
        return isolated(third._archive_round_sources, _next_number=_next_number,
                        verify_admission=self.verify_admission, verify_freeze=self.verify_freeze)(
                            path, pin, lambda folder, prepared: reporting.inspect_proposal(self, folder, prepared))

    def _docker_runs(self, manifest, evidence, role):
        session_ref = file_ref(evidence / RUNTIME_FILE)
        session = load(session_ref, evidence / RUNTIME_FILE)
        handoff_ref = file_ref(evidence / HANDOFF_FILE)
        handoff = load(handoff_ref, evidence / HANDOFF_FILE)
        require(session["schema"] == RUNTIME_SCHEMA and session["role"] == manifest["role"] == handoff["role"] == role
                and session["session_id"] == manifest["session_id"] == handoff["session_id"]
                and session["workspace_lifetime_id"] == handoff["workspace_lifetime_id"]
                and session["runtime"] == self.runtime_commitment and session["runtime_commitment_sha256"] == self.runtime_sha,
                "candidate Docker session differs from its qualified own handoff role and runtime")
        containers = []
        for run in manifest["runs"]:
            docker = run["docker_runtime"]
            require(type(docker) is dict and docker["schema"] == RUNTIME_SCHEMA
                    and docker["runtime_commitment_sha256"] == self.runtime_sha
                    and docker["image_content_id"] == self.runtime_arguments["image_content_id"]
                    and docker["owned_cleanup_confirmed"] is True and docker["quarantined_stage"] is None
                    and type(docker["container_creation_attempted"]) is bool,
                    "candidate checker has another runtime or unproven owned cleanup")
            if docker["container_creation_attempted"]:
                identity, name = docker["container_id"], docker["container_name"]
                require(type(identity) is str and DIGEST.fullmatch(identity) and type(name) is str
                        and re.fullmatch(r"aml-public-check-" + re.escape(manifest["session_id"]) + r"-[0-9a-f]{32}", name),
                        "candidate checker lacks a trustworthy own container identity")
                containers.append({"run": run["run"], "name": name, "container_id": identity})
            if run["complete"]:
                require(docker["container_creation_attempted"] is True and type(docker["container_payload_exit"]) is int
                        and docker["container_payload_exit"] == run["exit_code"]
                        and docker["source_snapshot_admitted"] == run["source_start_sha256"]
                        and docker["source_snapshot_live_end"] == run["source_end_sha256"],
                        "complete registered Docker run is detached from its payload exit or source endpoints")
        return session_ref, handoff_ref, containers

    def _host_mediated(self, manifest, evidence):
        # The captured host attach PID is not a host pytest process. Audit the
        # Docker record before excluding it from the original host-only proof.
        self._docker_runs(manifest, evidence, manifest["role"])
        return set()

    def observe_role(self, candidate, binding, workspace, role, terminal, exposure, environment):
        observe = old._observe_or_retain_terminal
        if candidate:
            save = isolated(old._save_route_observations, _mediated_groups_with_observed_passes=self._host_mediated)
            observe = isolated(observe, _save_route_observations=save)
        return observe(binding, workspace, role, terminal, exposure, environment)

    def verify_role_equipment(self, execution, cell, row, pin):
        verify = old.verify_role_equipment
        if cell["protocol"] == "candidate":
            verify = isolated(verify, _mediated_groups_with_observed_passes=self._host_mediated)
        return verify(execution, cell, row, pin)

    def audit_handoff_sidecars(self, execution, plan, cell, row):
        isolated(prior.audit_handoff_sidecars, EPOCH=EPOCH)(execution, plan, cell, row)
        directory = absolute(execution) / "cells" / cell["cell_id"] / "xarray" / cell["arm"]
        sides, containers = {}, []
        for role in row["roles"]:
            evidence = directory / "verification" / role
            pin = row["validation"][role]["trusted_verification"]["manifest_sha256"]
            manifest = load(reference(evidence / "manifest.json", pin))
            if cell["protocol"] == "incumbent":
                require(_directory_unstarted(evidence / RUNTIME_FILE)
                        and all("docker_runtime" not in run for run in manifest["runs"]),
                        "incumbent must use the unchanged host route")
                continue
            session, handoff, records = self._docker_runs(manifest, evidence, role)
            require(row["evidence_pins"].get(str(absolute(session["path"]))) == session["sha256"],
                    "the original cell audit must bind the Docker session sidecar")
            sides[role] = {RUNTIME_FILE: session, HANDOFF_FILE: handoff}
            containers.extend({"cell_id": cell["cell_id"], "role": role, "manifest_sha256": pin, **item}
                              for item in records)
        return sides, containers

    def _scoped_arm(self, campaign, freeze, before_role, plan_pin):
        from .mechanism_pytest_temp_bindings_v2 import PytestTempBindings

        def arm(plan, frozen, proposal, spec, question, cell, root, threads):
            before_role(cell, root, "cell")
            scratch = old._cell_equipment(root, cell, plan_pin, plan["environment"])
            candidate = cell["protocol"] == "candidate"
            if candidate:
                from .mechanism_docker_handoff_bindings_v2 import DockerHandoffBindings
                from .validation_docker_runtime_v1 import PublicDockerRuntime
                from .validation_handoff_v1 import HandoffScope
                runtime = PublicDockerRuntime(**self.runtime_arguments)
                require(runtime.commitment() == self.runtime_commitment, "actual tool runtime contract changed")
                scope = HandoffScope(str(EPOCH), plan["round_number"], cell["case"]["task_id"], cell["cell_id"], cell["arm"])
                base = DockerHandoffBindings
                extra = {"public_runtime": runtime, "handoff_scope": scope,
                         "handoff_allows": lambda definition: prior._public_egress(scope, definition)}
            else:
                base, extra = PytestTempBindings, {}

            class ScopedBindings(base):
                def __init__(binding, *args, **kwargs):
                    super().__init__(*args, temp_extension_ref=EQUIPMENT["extension_manifest"],
                                     temp_scratch_parent=scratch, **extra, **kwargs)

                def run_role(binding, provider, workspace, public_task_text, role, memory_text, seconds):
                    before_role(cell, root, role)
                    old._credit_open(campaign)
                    campaign._credit_open(binding.credit_root)
                    terminal = super().run_role(provider, workspace, public_task_text, role, memory_text, seconds)
                    if terminal["credit_observation"] != "confirmed":
                        self.observe_role(candidate, binding, workspace, role, terminal,
                                          cell["case"]["exposure"][cell["arm"]][role], plan["environment"])
                    return terminal

            previous = SimpleNamespace(**{**vars(campaign.prior), "ProtocolBindings": ScopedBindings})
            scoped = isolated(campaign._arm, prior=previous)
            namespace = SimpleNamespace(**{**vars(campaign), "_arm": scoped})
            row = first._arm_wrapper(namespace, freeze)(plan, frozen, proposal, spec, question, cell, root, threads)
            if not row["credit_stop"] and old._settled_row(row):
                self.verify_role_equipment(root, cell, row, plan_pin)
                self.audit_handoff_sidecars(root, plan, cell, row)
            return row
        return arm

    def run_round(self, path, pin, output, go_pin):
        from . import mechanism_campaign_eighth_continuation_reporting_v3 as reporting

        path = absolute(path)
        plan_ref = reference(path.relative_to(ROOT), pin)
        plan = load(plan_ref, path)
        number = _next_number(plan["round_number"])
        admitted, admission, _, _ = self.verify_admission()
        freeze = self.verify_freeze(admission["source_freeze"])
        reporting.preflight_round_go(self, path, pin, go_pin, plan)
        campaign = _native()
        old._credit_open(campaign)
        history, _, _ = self.native_epoch(campaign, freeze)
        _, threads = history(load(plan["proposal"]))
        old.check_capacity(4 * (number - 1), len(threads) - old.HISTORICAL_ROLES, len(ORDER))
        go_ref = reference(CAMPAIGN / "rounds" / f"round-{number:03d}/launch-go.json", go_pin)

        def under_lease():
            second._verify_role_lease(admitted, go_ref, plan_ref, admission["source_freeze"], AMENDMENT, METHODS,
                                      self.refs["runtime_descriptor"], self.refs["qualification"])
            self.verify_tool_plan(path, plan)
            old.verify_equipment(plan["environment"])
            second._verify_future_empty(number)
            old._credit_open(campaign)
            old.check_capacity(4 * (number - 1), len(threads) - old.HISTORICAL_ROLES, len(ORDER))

        def validate_under_lane(candidate):
            require(candidate == plan, "the locked plan differs")
            under_lease()
            reporting.preflight_round_go(self, path, pin, go_pin, plan)
            return self.validate(candidate, plan_path=path)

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

        scoped = self._scoped_arm(campaign, freeze, before_role, pin)

        def arm(*args, **kwargs):
            row = scoped(*args, **kwargs)
            if not row["credit_stop"]:
                require(old._settled_row(row), "an unqualified result stops the public Docker epoch")
            return row

        return isolated(campaign.run, _history_state=history, validate=validate_under_lane, _arm=arm)(
            path, pin, output, AUTHORIZATION["sha256"])

    def verify_independent_public_closure(self, execution, plan, closed, ref):
        execution = absolute(execution)
        expected = []
        for cell, row in zip(plan["cells"], closed["cells"]):
            if old._settled_row(row):
                _, found = self.audit_handoff_sidecars(execution, plan, cell, row)
                expected.extend(found)
        closure = load(_exact_ref(ref, scope=CAMPAIGN), execution / ABSENCE_FILE)
        require(closure["schema"] == "personal-memory/e8-independent-public-docker-closure/v1"
                and closure["issuer"] == "/root" and closure["epoch_binding"] == self.ref
                and closure["round"] == plan["round_number"] and closure["closed"] == file_ref(execution / "closed.json")
                and closure["runtime_commitment_sha256"] == self.runtime_sha
                and closure["scope"] == "settled_registered_candidate_public_containers_only"
                and closure["permission_denied_counted_as_absence"] is False
                and closure["global_resource_enumeration"] is False and closure["live_resources_terminated"] is False,
                "independent public Docker closure does not bind the actual settled registered roster")
        observed = closure["queries"]
        require(type(observed) is list and len(expected) == len(observed)
                and len({row["container_id"] for row in expected}) == len({row["name"] for row in expected}) == len(expected),
                "missing or duplicated independent public Docker observations")
        for item, observation in zip(expected, observed, strict=True):
            require(observation["target"] == item and observation["result"] == "EXACT_OWNED_ID_ABSENT"
                    and observation["absent"] is True,
                    "one exact registered public Docker target remains unverified")
            _exact_ref(observation["original_tools"], scope=EPOCH)
        return ref

    def verify_historical_ordinary(self, round_dir, number, *, anchor=None):
        if number <= 76:
            return prior.verify_historical_ordinary(round_dir, number, anchor=anchor)
        from . import mechanism_campaign_eighth_continuation_reporting_v3 as reporting

        _next_number(number)
        proof = second._metadata_closed(round_dir, number, anchor=anchor)
        execution = Path(round_dir) / "execution-001"
        request = load(file_ref(execution / "request.json"))
        path = absolute(request["plan_path"])
        closure = load(proof.closure_ref)
        self.verify_tool_plan(path, proof.plan)
        reporting.preflight_round_go(self, path, request["plan_sha256"], closure["launch_go_sha256"], proof.plan)
        for cell, row in zip(proof.plan["cells"], proof.closed["cells"], strict=True):
            self.verify_role_equipment(execution, cell, row, request["plan_sha256"])
        post = reporting.verify_metadata_go(self, absolute(round_dir), None, "seal-round-report", historical=True)
        self.verify_independent_public_closure(execution, proof.plan, proof.closed, post["public_docker_closure"])
        return proof


prepared_epoch_path = prior.prepared_epoch_path


def verify_historical_ordinary(round_dir, number, *, anchor=None, epoch_binding_sha256=None):
    if number <= 76:
        return prior.verify_historical_ordinary(round_dir, number, anchor=anchor)
    require(epoch_binding_sha256 is not None, "a current E8 binding is required for new history")
    return Epoch(epoch_binding_sha256).verify_historical_ordinary(round_dir, number, anchor=anchor)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prepare = sub.add_parser("prepare-round")
    prepare.add_argument("--proposal", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    archive = sub.add_parser("archive-round-sources")
    run = sub.add_parser("run-round")
    for command in (archive, run):
        command.add_argument("--plan", type=Path, required=True)
        command.add_argument("--plan-sha256", required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--launch-go-sha256", required=True)
    for command in (prepare, archive, run):
        command.add_argument("--epoch-binding-sha256", required=True)
    args = parser.parse_args(argv)
    epoch = Epoch(args.epoch_binding_sha256)
    if args.action == "prepare-round":
        result = epoch.prepare_round(args.proposal, args.output)
    elif args.action == "archive-round-sources":
        result = epoch.archive_round_sources(args.plan, args.plan_sha256)
    else:
        return epoch.run_round(args.plan, args.plan_sha256, args.output, args.launch_go_sha256)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
