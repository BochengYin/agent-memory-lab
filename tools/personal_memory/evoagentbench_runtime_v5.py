"""Preserve Evo v4 and add the position 64 Sphinx test-reporting transport."""

from dataclasses import replace
import json
from pathlib import Path
import re
import shlex
from subprocess import TimeoutExpired
from tarfile import TarError

from . import clbench_checks as local
from . import evoagentbench_checks as controls
from . import evoagentbench_runtime as foundation
from . import evoagentbench_runtime_v4 as prior
from . import evoagentbench_sphinx_8056 as reporter


TASK = reporter.TASK
POSITION = 64
BASE = "e188d56ed1248dead58f3f8018c0e9a3f99193f7"
PLATFORM_IMAGE = "docker.io/swebench/sweb.eval.x86_64.sphinx-doc_1776_sphinx-8056@" + reporter.IMAGE
STOCK_BINDING = "21fb55098540a28a1118cfd015e291c0eb765dfc22d8084d5dab9b060cd754cc"
STOCK_PARSER = "685e8b6f03265da70e22246ce1dc6bc711f7f9fd8b390413e1785d49c29a06f4"
EFFECTIVE_SCRIPT = "b74f1c4817d4420a47a0089c2eb8a7ac2d2425133c6b66b48cabb0706553f66b"
V4_SHA256 = "b7bf8c8c541b1a44412578f92eced417587053558f06df1bb4571e64d9ccf3e9"
REPORTER_BODY_SHA = "ea5fda6f093bcd88411ebfab7900b3e9fe54fa6f2bc8a11b0b6fe61c6e85034e"
DESIGN_SHA = "85445af6d817caee014bd34183c2d666a4368e6e4eb823624c4c53dfe58e60ee"
OLD = "operator-qualifications-055/" + TASK
STOCK_DIAG = "sphinx-8056-stock-reference-diagnosis-001"
ARGV = "sphinx-8056-argv-metadata-001"
EFFECTIVE_REF = "sphinx-8056-reporting-reference-diagnosis-001"
T_SIZE = 1
R_SIZE = 40
PINS = {
    OLD + "/qualification.json": "17a607fce822ee39a8be08408c8a40c802697625a98f921e1bab614e4af2cfb8",
    OLD + "/base/receipt.json": "19cf70d57bdb60213e437c532a345510e55489091dd9f8ee6f987a3cdb946c5c",
    OLD + "/reference/receipt.json": "866373a5d6c74244904da27451929224eba6591b277ff1d8b65395f073a09672",
    OLD + "/independent-closure-001.json": "eeabd9f6858a31a50719539d45577bbe0c002d6df4aa6d6d6a5273e3c181ec31",
    "operator-qualifications-055/wait-00064.json": "965a8f1f2d3b2d12f550c7c6e7c62b4c610895ef4b873fdd2c3a88db48431322",
    STOCK_DIAG + "/typed-readback-001.json": "6c816c114be28268814320487b1e6056f9529764baa106120073cf3f6cc190c9",
    ARGV + "/typed-readback-001.json": "ffca620bd1a56cb19e3fea47a9d0ee0b759932799bf74293fd2cff255291626e",
    EFFECTIVE_REF + "/typed-readback-001.json": "560b2d592785ff17d40e15970b3ef4564963201aeb4e466f462da2b6f8678bf9",
    EFFECTIVE_REF + "/request.json": "da0c91e38099484e72d83ba8a5882a46176e6b0ad4b70ccb5b693f93f1d47bf4",
}
ABSENCE = {"status": "absent", "exit_code": 0, "present_names": []}


def _read(path, sha):
    return json.loads(foundation._pinned_file(path, sha))


def _verify_owned_absence(proof):
    reporter.need(proof["registered_resource_count"] == 1 and proof["exact_docker_absence"] == ABSENCE
                  and proof["independent_exact_docker_queries"] == {
                      "exact_name": {"exit_code": 0, "matched_count": 0, "stderr_empty": True},
                      "exact_owner_label": {"exit_code": 0, "matched_count": 0, "stderr_empty": True}},
                  "e64_recorded_exact_owner_closure_changed")


def _stock_refusal(docs, case):
    q = docs[OLD + "/qualification.json"]
    base, ref = docs[OLD + "/base/receipt.json"], docs[OLD + "/reference/receipt.json"]
    closure, wait = docs[OLD + "/independent-closure-001.json"], docs["operator-qualifications-055/wait-00064.json"]
    stock = docs[STOCK_DIAG + "/typed-readback-001.json"]
    reporter.need(q["verified"] is False and q["base_target"] is base["target"] is False
                  and q["reference_target"] is ref["target"] is None
                  and q["reference_regression"] is base["regression"] is ref["regression"] is None
                  and q["binding"]["evaluator_spec_sha256"] == case.evaluator_spec_sha256 == STOCK_BINDING
                  and q["image_id"] == base["image_id"] == ref["image_id"] == reporter.IMAGE
                  and closure["controller_os_exit"] == wait["controller_child_os_wait_exit"] == 1
                  and closure["qualification_sha256"] == PINS[OLD + "/qualification.json"]
                  and closure["controller_os_wait_evidence"]["receipt_sha256"] == PINS["operator-qualifications-055/wait-00064.json"]
                  and closure["post_exit_owned_absence"] == ABSENCE and len(closure["registered_names"]) == 3
                  and stock["stock_qualification_still_refused"] is stock["q055_original_preserved"] is True
                  and stock["actual_inner_outer_wait_exits"] == [0, 0]
                  and stock["independent_registered_exact_resources_absent"] == 1,
                  "e64_original_q055_refusal_changed")


def _argv_proof(preflight, readback, old_outer, new_outer):
    reporter.need(readback["schema"] == "personal-memory/e64-cached-argv-observation-combined-proof/v1"
                  and (readback["position"],readback["instance_id"]) == (POSITION,TASK)
                  and readback["actual_observer_and_child_exits"] == [0, 0]
                  and readback["metadata_only"] is readback["independent_registered_exact_owned_absence_verified"] is True
                  and readback["registered_resource_count"] == 1
                  and readback["authorized_for_dispatch"] is readback["provider_called"] is False
                  and readback["registry_calls"] == readback["test_executions"] == 0,
                  "e64_cached_full_argv_scope_changed")
    root = preflight / ARGV
    data = _read(root / "receipt.json", readback["receipt_sha256"])
    request = _read(root / "request.json", readback["request_sha256"])
    outer = _read(root / "outer-os-wait-001.json", readback["actual_outer_os_wait_sha256"])
    inner = _read(root / "os-wait-001.json", readback["actual_child_os_wait_sha256"])
    absence = _read(root / "independent-closure-001.json", readback["independent_closure_sha256"])
    _verify_owned_absence(absence)
    reporter.need(outer["actual_observer_exit"] == inner["actual_child_os_wait_exit"] == absence["child_wait_exit"] == 0
                  and outer["independent_closure_sha256"] == readback["independent_closure_sha256"]
                  and outer["actual_child_wait_sha256"] == absence["actual_child_os_wait_sha256"] == readback["actual_child_os_wait_sha256"]
                  and outer["receipt_sha256"] == absence["receipt_sha256"] == readback["receipt_sha256"]
                  and all(doc["provider_called"] is False and doc["registry_calls"] == doc["test_executions"] == 0
                          for doc in (data, outer, absence)),
                  "e64_cached_argv_process_proof_changed")
    reporter.need(request["network_none"] is True and request["image_id"] == data["image_id"] == reporter.IMAGE
                  and (data["position"], data["instance_id"]) == (POSITION, TASK)
                  and data["stock_original_eval_sha256"] == reporter.SOURCE_SCRIPT
                  and data["effective_eval_sha256"] == EFFECTIVE_SCRIPT and data["reporter_design_sha256"] == DESIGN_SHA
                  and data["official_argv_canonical_method"] == ("SHA256 of UTF-8 JSON string array with ensure_ascii=True "
                      "and separators comma/colon; live tokens from full shlex.split with no normalization")
                  and data["outer_original_tox_argv_sha256"] == reporter.hash_argv(old_outer)
                  and data["outer_effective_tox_argv_sha256"] == reporter.hash_argv(new_outer)
                  and data["collection_tail_sha256"] == reporter.hash_argv(old_outer[-1:]) == reporter.hash_argv(new_outer[-1:])
                  and data["collection_arg_count"] == T_SIZE and data["collection_target_count"] == T_SIZE
                  and data["collection_regression_count"] == R_SIZE
                  and data["outer_original_token_count"] == len(old_outer) == 6
                  and data["outer_effective_token_count"] == len(new_outer) == 7
                  and data["typed_inner_original_token_count"] == 4 and data["typed_inner_effective_token_count"] == 5
                  and data["typed_inner_effective_without_report_flag_sha256"] == data["typed_inner_original_sha256"]
                  and data["typed_inner_original_sha256"] != data["typed_inner_effective_sha256"]
                  and data["typed_installed_capability_positive"] is data["report_flag_is_only_argv_delta"] is True
                  and data["old_and_effective_showconfig_prepost_settings_text_empty"] == {"commands_pre": True, "commands_post": True}
                  and data["prepost_empty_source"] == "only native showconfig settings text"
                  and data["raw_argv_or_logs_written"] is data["authorized_for_dispatch"] is False,
                  "e64_exact_argv_or_original_single_collection_argument_changed")
    reporter.need(all(type(data[key]) is str and re.fullmatch(r"[0-9a-f]{64}", data[key]) for key in (
        "typed_inner_original_sha256", "typed_inner_effective_sha256")), "e64_cached_typed_vector_digest_missing")
    return {
        "stock_outer_sha256": data["outer_original_tox_argv_sha256"], "effective_outer_sha256": data["outer_effective_tox_argv_sha256"],
        "stock_inner_sha256": data["typed_inner_original_sha256"], "effective_inner_sha256": data["typed_inner_effective_sha256"],
    }


def _reference_proof(preflight, readback, request):
    reporter.need(readback["schema"] == "personal-memory/e64-effective-reference-report-accounting-proof/v1"
                  and (readback["position"], readback["instance_id"]) == (POSITION, TASK)
                  and readback["argv_capability_sha256"] == PINS[ARGV + "/typed-readback-001.json"]
                  and readback["original_q055_sha256"] == PINS[OLD + "/qualification.json"]
                  and readback["effective_eval_sha256"] == EFFECTIVE_SCRIPT
                  and readback["reference_executions"] == 1 and readback["baseline_executions"] == 0
                  and readback["actual_child_and_outer_exits"] == [0, 0]
                  and readback["owned_container_count"] == 1 and readback["independent_exact_owned_absence"] is True
                  and readback["qualified_environment_created"] is readback["dispatch_authorized"] is readback["provider_called"] is False,
                  "e64_prior_reference_observation_scope_changed")
    root = preflight / EFFECTIVE_REF
    diagnosis = _read(root / "diagnosis-001.json", readback["diagnosis_sha256"])
    outer = _read(root / "outer-os-wait-001.json", readback["outer_wait_sha256"])
    closure = _read(root / "independent-closure-001.json", readback["independent_closure_sha256"])
    inner = _read(root / "os-wait-001.json", outer["actual_child_os_wait_sha256"])
    _verify_owned_absence(closure)
    reporter.need(outer["actual_observer_os_wait_exit"] == inner["actual_child_os_wait_exit"] == closure["actual_child_os_wait_exit"] == 0
                  and outer["independent_closure_sha256"] == readback["independent_closure_sha256"]
                  and outer["actual_child_os_wait_sha256"] == closure["actual_child_os_wait_sha256"]
                  and closure["diagnosis_sha256"] == readback["diagnosis_sha256"]
                  and request["network_none"] is True and request["image_id"] == reporter.IMAGE
                  and request["baseline_executions"] == request["candidate_executions"] == 0
                  and request["argv_capability_sha256"] == readback["argv_capability_sha256"]
                  and diagnosis["mode"] == "reference_diagnosis" and diagnosis["official_shell_exit"] == 0
                  and diagnosis["raw_names_or_output_written"] is diagnosis["formal_score_written"] is False
                  and readback["source_and_original_preserved"] is readback["original_formal_reference_scores_unchanged_and_unverified"] is True,
                  "e64_prior_reference_execution_or_closure_changed")
    accounting = diagnosis["accounting"]
    reporter.need(accounting == readback["accounting"] and accounting["complete_exact_named_accounting"] is True
                  and accounting["full_identity_to_stock_key_injective_in_complete_frame"] is True
                  and readback["nondeclared_outcome_retained"] is True
                  and accounting["number_exact_named"] == accounting["collected"] == 42
                  and accounting["counts_by_membership"] == {"target": {"passed": 1},
                      "regression": {"passed": 40}, "nondeclared": {"failed": 1}}
                  and accounting["footer_counts"] == {"failed": 1, "passed": 41, "warning": 7},
                  "e64_prior_reference_non_declared_failure_or_accounting_missing")


def _command(case):
    from swebench.harness.constants import MAP_REPO_VERSION_TO_SPECS

    command = MAP_REPO_VERSION_TO_SPECS[case.test_spec.repo][case.test_spec.version]["test_cmd"]
    return command if isinstance(command, str) else command[-1]


def _scores(membership, expected):
    """Use the stock binary rules for the declared partitions only."""
    reporter.need(sum(membership.values()) == expected, "e64_partition_member_count_changed")
    passed, failed = membership.get("passed", 0), membership.get("failed", 0)
    unknown = expected - passed - failed
    return (not failed if not unknown else None), {
        "declared": expected, "passed": passed, "failed": failed, "unknown": unknown,
    }


def _verify(case, item):
    from swebench.harness.constants import APPLY_PATCH_FAIL, END_TEST_OUTPUT, RESET_FAILED, START_TEST_OUTPUT, TESTS_ERROR, TESTS_TIMEOUT
    from swebench.harness.log_parsers import MAP_REPO_TO_PARSER
    from swebench.harness.log_parsers.python import parse_log_pytest_v2

    metadata = case.metadata["evaluator_reporting_transport"]
    command = _command(case)
    reporter.need(reporter.digest_text(case.eval_script) == EFFECTIVE_SCRIPT
                  and reporter.digest_text(command) == reporter.STOCK_COMMAND
                  and MAP_REPO_TO_PARSER[case.test_spec.repo] is parse_log_pytest_v2, "e64_scoped_script_or_parser_changed")
    runner = [part for part in case.eval_script.splitlines() if part.startswith(command + " " + reporter.REPORT_OPTION + " ")]
    reporter.need(len(runner) == 1, "e64_scoped_runner_missing")
    outer = shlex.split(runner[0])
    argv = metadata["measured_argv_sha256"]
    reporter.need(reporter.hash_argv(outer) == argv["effective_outer_sha256"], "e64_effective_outer_argv_changed")
    result = local._docker("exec", "-i", "-w", local.WORKDIR, item.name, "/bin/bash", "-lc",
                           "exec /bin/bash -s 2>&1", data=case.eval_script.encode(), timeout=controls.EVAL_TIMEOUT)
    raw = result.stdout or b""
    stats = {"official_shell_exit": result.returncode, "official_log_sha256": foundation._sha(raw),
             "official_parser_completed": False, "nondeclared_failure_count": None}
    target, regression = case.test_spec.FAIL_TO_PASS, case.test_spec.PASS_TO_PASS
    for key, names in (("target", target), ("regression", regression)):
        stats[key], stats[key + "_counts"] = controls._partition_score({}, names)
        stats[key + "_selectors_sha256"] = foundation._sha(json.dumps(names).encode())
    try:
        reporter.need(result.returncode == 0 and len(raw) <= 16_000_000, "e64_official_shell_or_stream_unverified")
        text = raw.decode("utf-8", errors="strict")
        reporter.need(not any(marker in text for marker in (APPLY_PATCH_FAIL, RESET_FAILED, TESTS_ERROR, TESTS_TIMEOUT)),
                      "e64_official_stream_error_marker")
        accounting = reporter.exact_named_accounting(text, command, outer, argv["effective_inner_sha256"],
            target, regression, (START_TEST_OUTPUT, END_TEST_OUTPUT), lambda tail: parse_log_pytest_v2(tail, case.test_spec))
        membership = accounting["counts_by_membership"]
        stats["target"], stats["target_counts"] = _scores(membership["target"], T_SIZE)
        stats["regression"], stats["regression_counts"] = _scores(membership["regression"], R_SIZE)
        stats.update(official_parser_completed=True, exact_all_collected_outcomes_accounted=True,
                     nondeclared_outcome_counts=membership["nondeclared"],
                     nondeclared_failure_count=membership["nondeclared"].get("failed", 0),
                     reporting_collected_count=accounting["collected"],
                     reporting_footer_counts=accounting["footer_counts"])
    except (UnicodeError, ValueError) as issue:
        reason = str(issue)
        stats["reason"] = reason if re.fullmatch(r"e64_[a-z0-9_]+", reason) else "e64_unverified_reporting_output"
    return stats


class Runtime(prior.Runtime):
    @classmethod
    def load(cls, root: Path):
        foundation._pinned_file(Path(prior.__file__), V4_SHA256)
        helper = Path(reporter.__file__).read_bytes()
        reporter.need(foundation._sha(helper.split(b"\n",1)[1]) == REPORTER_BODY_SHA, "e64_measured_reporter_parser_body_changed")
        stock = prior.Runtime.load(root)
        row = _read(root / "preflight/arm-plan-001/arm-manifest.json", prior.MANIFEST_SHA256)["rows"][POSITION - 1]
        reporter.need((row["position"], row["instance_id"], row["phase"], row["base_commit"]) ==
                      (POSITION, TASK, "history_source", BASE), "e64_frozen_task_manifest_scope_changed")
        case = stock._cases[TASK]
        reporter.need(case.base_commit == BASE and case.platform_image == PLATFORM_IMAGE
                      and case.evaluator_spec_sha256 == STOCK_BINDING and case.metadata["executed_eval_sha256"] == reporter.SOURCE_SCRIPT
                      and case.metadata["parser"] == "parse_log_pytest_v2"
                      and case.metadata["swebench_source_sha256"]["swebench.harness.log_parsers.python"] == STOCK_PARSER
                      and case.metadata["target_count"] == T_SIZE and case.metadata["regression_count"] == R_SIZE,
                      "e64_original_evaluator_scope_changed")
        preflight = root / "preflight"
        docs = {path: _read(preflight / path, sha) for path, sha in PINS.items()}
        _stock_refusal(docs, case)
        effective, old_outer, new_outer = reporter.reporter_script(case.eval_script, _command(case))
        reporter.need(reporter.digest_text(effective) == EFFECTIVE_SCRIPT, "e64_effective_script_bytes_changed")
        argv = _argv_proof(preflight, docs[ARGV + "/typed-readback-001.json"], old_outer, new_outer)
        _reference_proof(preflight, docs[EFFECTIVE_REF + "/typed-readback-001.json"], docs[EFFECTIVE_REF + "/request.json"])
        provenance = {
            "schema": "personal-memory/evo-sphinx-8056-reporting-transport/v1", "instance_id": TASK,
            "image_id": reporter.IMAGE, "position": POSITION, "collection_argument_count": 1,
            "original_evaluator_spec_sha256": STOCK_BINDING, "original_eval_sha256": reporter.SOURCE_SCRIPT,
            "effective_eval_sha256": EFFECTIVE_SCRIPT, "stock_parser_source_sha256": STOCK_PARSER,
            "report_option": reporter.REPORT_OPTION, "measured_argv_sha256": argv,
            "pinned_evidence_by_relative_path": PINS, "reporter_helper_sha256": foundation._sha(helper),
            "runtime_source_sha256": foundation._sha(Path(__file__).read_bytes()),
        }
        binding = {**case.metadata, "executed_eval_sha256": EFFECTIVE_SCRIPT, "evaluator_reporting_transport": provenance}
        cases = {**stock._cases, TASK: replace(case, eval_script=effective, metadata=binding,
                                             evaluator_spec_sha256=foundation._payload_sha(binding))}
        return cls(stock._public, cases, stock._fixture)

    def evaluate(self, task_id, candidate, output, *, reference=False):
        if task_id != TASK:
            return super().evaluate(task_id, candidate, output, reference=reference)
        if reference and candidate is not None:
            raise ValueError("candidate and reference modes are mutually exclusive")
        case = self._cases[task_id]
        output.mkdir(parents=True, exist_ok=False, mode=0o700)
        audit = output / "container-cleanup.json"
        result = {"schema": "personal-memory/evo-swe-evaluator-receipt/v1", "instance_id": task_id,
                  "mode": "reference" if reference else "candidate" if candidate is not None else "base",
                  "provider_called": False, "evaluator_spec_sha256": case.evaluator_spec_sha256,
                  "platform_image": case.platform_image, "base_commit": case.base_commit,
                  "evaluator_reporting_transport": case.metadata["evaluator_reporting_transport"],
                  "image_id": None, "target": None, "regression": None, "nondeclared_failure_count": None}
        try:
            with foundation._container(case, output / "container-request.json", audit) as (item, image_id):
                reporter.need(image_id == reporter.IMAGE, "e64_local_config_image_changed")
                result["image_id"] = image_id
                patch = case.reference_patch if reference else b""
                if candidate is not None:
                    result["candidate_tree_sha256"] = self.tree_sha256(candidate)
                    protected = set(case.protected_paths) | foundation._unexported_paths(item, case)
                    patch, ignored = local._candidate_patch(item, candidate, protected)
                    result["ignored_protected_file_count"] = ignored
                local._apply(item, patch, "evo_patch_apply_failed")
                result["patch_sha256"] = foundation._sha(patch)
                result.update(_verify(case, item))
                if candidate is not None and self.tree_sha256(candidate) != result["candidate_tree_sha256"]:
                    result.update(target=None, regression=None, reason="evo_candidate_tree_changed")
        except local.CLBenchEvaluationError as issue:
            result.update(target=None, regression=None, reason=str(issue))
        except TimeoutExpired:
            result.update(target=None, regression=None, reason="evo_evaluation_timeout")
        except (OSError, ValueError, TarError):
            result.update(target=None, regression=None, reason="evo_evaluation_input_or_evidence_unavailable")
        cleanup = json.loads(audit.read_text()) if audit.is_file() else {"absent": False}
        result["owned_absence_verified"] = cleanup["absent"] is True
        result["owned_evaluator_cleanup"] = [cleanup]
        if not cleanup["absent"]:
            result.update(target=None, regression=None)
            result.setdefault("reason", "evo_evaluator_cleanup_unverified")
        local._save(output / "receipt.json", result)
        return result
