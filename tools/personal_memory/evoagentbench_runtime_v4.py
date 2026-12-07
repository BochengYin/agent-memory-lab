"""Preserve the frozen Evo v3 runtime and repair Sphinx-7910 result reporting only."""

from collections import Counter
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
from . import evoagentbench_runtime_v3 as prior


TASK = "sphinx-doc__sphinx-7910"
POSITION = 63
BASE = "27ac10de04697e2372d31db5548e56a7c6d9265d"
IMAGE = "sha256:db46b5daeddfbb1b80724b4dbd8c32ad86124373ac80987e74c2d1491ad9774f"
PLATFORM_IMAGE = "docker.io/swebench/sweb.eval.x86_64.sphinx-doc_1776_sphinx-7910@" + IMAGE
V3_SHA256 = "bc506fe6bc9cb92234b47791e20c6f40ead54f547422b126ae13d526aef8599a"
MANIFEST_SHA256 = "a3f685d8aaa065007cf2f886f79b9b81a533e2cb0810cc9a9d009c2283a5460a"
STOCK_BINDING = "4873d6220fce73c0887ee38744bac59b81a2387c2991e9910a45ff1c58582c13"
STOCK_SCRIPT = "117b6618ba36fc4064a91aa5886e94bea64d8c26b5d7808d7f686ab9807647f7"
EFFECTIVE_SCRIPT = "dafa94b6540c8df1ab497a8b7d33a640489ad668123052cd2d287696dbcf5d5c"
STOCK_COMMAND = "aaeeda4f4dd88b773e3034233596696a2461feceb97ce56aed41bb0077ab4c26"
STOCK_PARSER = "685e8b6f03265da70e22246ce1dc6bc711f7f9fd8b390413e1785d49c29a06f4"
FLAG = "-rpfEsxX"
MAX_LOG_BYTES = 16_000_000
PARTITIONS = {"target": "FAIL_TO_PASS", "regression": "PASS_TO_PASS"}
ANSI = re.compile(r"\x1b\[[0-9;]*m")
TOX_COMMAND = re.compile(r"^([A-Za-z0-9_.-]+)(?:\s+run-test:|:)\s+(commands(?:_pre|_post)?)\[([0-9]+)\](?:\s+\|\s+|>\s+)(\S.*)$")
TOX_COMMAND_SIGNAL = re.compile(r"^\S+(?:\s+run-test:|:)\s+commands")
XTRACE = re.compile(r"^\++[ \t]")
COLLECT = re.compile(r"^collected ([0-9]{1,6}) items?(?: / 0 errors?)?(?: / 0 deselected)?$")
SUMMARY = re.compile(r"^=+\s+(.{1,1024}?)\s+in\s+[0-9.]+(?:s| seconds)\s+=+$")
SHORT = re.compile(r"^=+\s+short test summary info\s+=+$")
SESSION = re.compile(r"^=+\s+test session starts\s+=+$")
RESULT = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) (.+)$")
COUNT = re.compile(r"([0-9]{1,6}) (passed|failed|errors?|skipped|xfailed|xpassed|warnings?)")
FOOTER_CATEGORY = {"PASSED": "passed", "FAILED": "failed", "ERROR": "error",
                   "SKIPPED": "skipped", "XFAIL": "xfailed", "XPASS": "xpassed"}
BAD_COLLECT = re.compile(r"^_{3,}\s+ERROR collecting .+?\s+_{3,}$")
GREEN = "sphinx-7910-reporting-green-004"
RED = "sphinx-7910-stock-reference-diagnosis-001"
OLD = "operator-qualifications-054/" + TASK
FULL_ARGV_RECEIPT = "sphinx-7910-argv-metadata-001/typed-readback-001.json"
FULL_ARGV_RECEIPT_SHA256 = "ae2c4505787252ce16e970449fd4b230144a3f2c6c5b7cf84b902785d2e16851"
PINS = {
    OLD + "/qualification.json": "b2d046cb90da7902e2059a95bf2eeea09f7766081239f57fa900b365f42de6a8",
    OLD + "/reference/receipt.json": "a72868f65f16b553c9886e1eb0f259e643b457cd4680414e7c797bfa037db2eb",
    RED + "/diagnosis-001.json": "132f556fd3f800e0305deb6dc7ce6b801f9d23fed01a337b706f2f579cfdec1d",
    RED + "/independent-closure-001.json": "ad6bb5f526ad2e41918681a8b4a2b529f08f1bc75d8d14c22bed91455bf865eb",
    GREEN + "/scratch-controls-closure-001.json": "aad2066a44e5ded473c8061353c6cf23054b41f109495412a4ff20021b031e79",
}


def _metadata(path, pin):
    return json.loads(foundation._pinned_file(path, pin))


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _argv_sha256(argv):
    _require(type(argv) is list and bool(argv) and all(type(arg) is str for arg in argv),
             "evo_e63_command_tokens_unverified")
    return foundation._payload_sha(argv)


def _full_argv_capability(root, stock_outer, effective_outer):
    pin = FULL_ARGV_RECEIPT_SHA256
    _require(type(pin) is str and re.fullmatch(r"[0-9a-f]{64}", pin),
             "E63 exact inner argv capability has no measured pin")
    path = root / "preflight" / FULL_ARGV_RECEIPT
    closure = _metadata(path, pin)
    _require(closure["schema"] == "personal-memory/e63-cached-argv-observation-combined-proof/v1"
             and (closure["position"], closure["instance_id"]) == (POSITION, TASK)
             and closure["metadata_only"] is closure["independent_registered_exact_owned_absence_verified"] is True
             and closure["actual_observer_and_child_exits"] == [0, 0]
             and closure["registered_resource_count"] == 1
             and closure["provider_called"] is closure["authorized_for_dispatch"] is False
             and closure["registry_calls"] == closure["test_executions"] == 0,
             "E63 exact inner argv capability differs from its required scope")
    data = _metadata(path.parent / "receipt.json", closure["receipt_sha256"])
    child_wait = _metadata(path.parent / "os-wait-001.json", closure["actual_child_os_wait_sha256"])
    outer_wait = _metadata(path.parent / "outer-os-wait-001.json", closure["actual_outer_os_wait_sha256"])
    absence = _metadata(path.parent / "independent-closure-001.json", closure["independent_closure_sha256"])
    observer = _metadata(path.parent / "observer-request.json", outer_wait["observer_request_sha256"])
    request = _metadata(path.parent / "request.json",
                        "1f41f95d6d7be5ef97b447e5355048bd106337f1ae0c97712cb5257b5b8f8ddc")
    _require(child_wait["schema"] == "personal-memory/e63-metadata-child-os-wait/v1"
             and outer_wait["schema"] == "personal-memory/e63-cached-argv-observer-os-wait/v1"
             and absence["schema"] == "personal-memory/e63-argv-independent-closure/v1"
             and child_wait["actual_child_os_wait_exit"] == outer_wait["actual_observer_exit"] == absence["child_wait_exit"] == 0
             and outer_wait["receipt_sha256"] == absence["receipt_sha256"] == closure["receipt_sha256"]
             and outer_wait["actual_child_wait_sha256"] == absence["actual_child_os_wait_sha256"] == closure["actual_child_os_wait_sha256"]
             and outer_wait["independent_closure_sha256"] == closure["independent_closure_sha256"]
             and child_wait["observer_pid"] == observer["pid"] == outer_wait["observer_pid_registered"]
             and child_wait["child_pid"] == observer["child_pid"]
             and absence["registered_resource_count"] == 1
             and absence["exact_docker_absence"] == {"exit_code": 0, "present_names": [], "status": "absent"}
             and absence["independent_exact_docker_queries"] == {
                 "exact_name": {"exit_code": 0, "matched_count": 0, "stderr_empty": True},
                 "exact_owner_label": {"exit_code": 0, "matched_count": 0, "stderr_empty": True}}
             and outer_wait["provider_called"] is absence["provider_called"] is False
             and outer_wait["test_executions"] == outer_wait["registry_calls"] == absence["test_executions"] == absence["registry_calls"] == 0,
             "E63 exact argv process or owner closure changed")
    _require(data["schema"] == "personal-memory/e63-cached-typed-argv-observation/v1"
             and (data["position"], data["instance_id"], data["image_id"]) == (POSITION, TASK, IMAGE)
             and (request["position"], request["instance_id"], request["image_id"]) == (POSITION, TASK, IMAGE)
             and request["network_none"] is True and request["registry_calls"] == 0
             and request["provider_called"] is request["test_execution_allowed"] is False
             and request["cap004_sha256"] == data["capability_proof_sha256"]
             and request["green004_sha256"] == data["capability_original_green_sha256"]
             and data["stock_original_eval_sha256"] == STOCK_SCRIPT and data["effective_eval_sha256"] == EFFECTIVE_SCRIPT
             and data["capability_proof_sha256"] == "ba5131401659c9294e6729ad89341ca8da479a069fa5287c977259e7387f68e3"
             and data["capability_original_green_sha256"] == PINS[GREEN + "/scratch-controls-closure-001.json"]
             and data["official_argv_canonical_method"] == ("SHA256 of UTF-8 JSON string array with ensure_ascii=True "
                 "and separators comma/colon; live tokens from full shlex.split with no normalization")
             and data["outer_original_tox_argv_sha256"] == _argv_sha256(stock_outer)
             and data["outer_effective_tox_argv_sha256"] == _argv_sha256(effective_outer)
             and data["collection_tail_sha256"] == _argv_sha256(stock_outer[-2:]) == _argv_sha256(effective_outer[-2:])
             and data["collection_arg_count"] == 2 and data["collection_target_count"] == 1 and data["collection_regression_count"] == 16
             and data["outer_original_token_count"] == len(stock_outer) and data["outer_effective_token_count"] == len(effective_outer)
             and data["typed_inner_original_token_count"] == 5 and data["typed_inner_effective_token_count"] == 6
             and data["typed_inner_effective_without_report_flag_sha256"] == data["typed_inner_original_sha256"]
             and data["report_flag_is_only_argv_delta"] is data["typed_installed_probe_replay_equal_to_cap004"] is True
             and data["old_and_effective_showconfig_prepost_settings_text_empty"] == {"commands_pre": True, "commands_post": True}
             and data["prepost_empty_source"] == "only native showconfig settings text"
             and data["provider_called"] is data["raw_argv_or_logs_written"] is data["authorized_for_dispatch"] is False
             and data["test_executions"] == data["registry_calls"] == 0,
             "E63 exact inner argv capability differs from its required scope")
    for field in ("typed_inner_original_sha256", "typed_inner_effective_sha256"):
        _require(type(data[field]) is str and re.fullmatch(r"[0-9a-f]{64}", data[field]),
                 "E63 exact inner argv evidence missing")
    _require(data["typed_inner_original_sha256"] != data["typed_inner_effective_sha256"],
             "E63 report argv difference not measured")
    return {"stock_outer_argv_sha256": data["outer_original_tox_argv_sha256"],
            "effective_outer_argv_sha256": data["outer_effective_tox_argv_sha256"],
            "stock_inner_argv_sha256": data["typed_inner_original_sha256"],
            "effective_inner_argv_sha256": data["typed_inner_effective_sha256"]}


def _replay_controls(root):
    preflight = root / "preflight"
    data = {path: _metadata(preflight / path, pin) for path, pin in PINS.items()}
    original = data[OLD + "/qualification.json"]
    reference = data[OLD + "/reference/receipt.json"]
    diagnostic = data[RED + "/diagnosis-001.json"]
    red_closure = data[RED + "/independent-closure-001.json"]
    green = data[GREEN + "/scratch-controls-closure-001.json"]
    _require(original["verified"] is False and original["base_target"] is False
             and original["binding"]["evaluator_spec_sha256"] == STOCK_BINDING and original["image_id"] == IMAGE
             and original["reference_target"] is reference["target"] is diagnostic["stock_target"] is None
             and reference["regression"] is diagnostic["stock_regression"] is None
             and diagnostic["provider_called"] is False
             and diagnostic["original_q054_reference_partition_reproduced"] is True
             and red_closure["outer_os_wait_exit"] == red_closure["child_os_wait_exit"] == 0
             and red_closure["registered_resource_count"] == 1
             and all(row == {"exit_code": 0, "present_count": 0}
                     for row in red_closure["independent_exact_docker_queries"].values()), "E63 old UNKNOWN proof changed")
    _require(green["position"] == POSITION and green["instance_id"] == TASK
             and green["official_control_executions"] == {"base": 1, "reference": 1}
             and green["owned_resources_exact_absent_count"] == green["checked_mode_count"] == 3
             and green["candidate_report_option"] == FLAG and green["effective_scratch_eval_sha256"] == EFFECTIVE_SCRIPT
             and green["unchanged_original_eval_sha256"] == STOCK_SCRIPT
             and green["provider_called"] is green["network_used"] is green["eligibility_or_production_authority"] is False
             and green["original_q054_reference_null_retained"] is True
             and green["official_declared_lists_and_selector_order_preserved"] is True
             and green["random_policy_in_actual_controls_unchanged"] is True
             and set(green["proof_by_mode"]) == {"capability", "base", "reference"}, "E63 scratch controls changed")
    for mode, pins in green["proof_by_mode"].items():
        folder = preflight / GREEN / mode
        report = _metadata(folder / "receipt.json", pins["receipt_sha256"])
        wait = _metadata(folder / "os-wait-001.json", pins["actual_os_wait_receipt_sha256"])
        close = _metadata(folder / "independent-closure-001.json", pins["independent_absence_sha256"])
        _require(report["control_verified"] is True and report["provider_called"] is False
                 and report["original_q054_and_source_untouched"] is True
                 and all(row["instance_id"] == TASK and row["mode"] == mode for row in (report, wait, close))
                 and wait["receipt_sha256"] == pins["receipt_sha256"]
                 and close["artifact_sha256_by_path"]["receipt.json"] == pins["receipt_sha256"]
                 and close["artifact_sha256_by_path"]["os-wait-001.json"] == pins["actual_os_wait_receipt_sha256"]
                 and wait["controller_child_os_wait_exit"] == close["outer_os_wait_exit"] == close["child_os_wait_exit"] == 0
                 and close["registered_resources_exact_absent"] is True and close["registered_resource_count"] == 1
                 and close["actual_executable_session"] == pins["session"]
                 and close["independent_exact_docker_queries"] == {
                     "exact_registered_name": {"exit_code": 0, "present_count": 0},
                     "exact_registered_owner_label": {"exit_code": 0, "present_count": 0}}, "E63 mode closure changed")
        if mode == "capability":
            cap = report["capability"]
            _require(cap["capability_verified"] is cap["typed_tox_command_array_capture"] is True
                     and cap["effective_pytest_equals_original_after_removing_only_report_option"] is True
                     and cap["original_two_collection_args_preserved"] is cap["fixed_metadata_same_environment"] is True
                     and cap["noncommand_change_kind"] == "set_env_stock_pythonhashseed_rng_policy_unchanged"
                     and cap["pytest_terminal_only_reportchars"] is True, "E63 native transport capability changed")
        else:
            measure = report["measurement"]
            _require(measure["target"] is (mode == "reference") and measure["regression"] is True
                     and measure["exact_independent_declared_status_agreement"] is True
                     and measure["original_two_collection_args_preserved"] is True
                     and measure["collection_counts"]["items"] == 17, "E63 measured repair controls changed")
    return green


def _command(case):
    from swebench.harness.constants import MAP_REPO_VERSION_TO_SPECS

    cmd = MAP_REPO_VERSION_TO_SPECS[case.test_spec.repo][case.test_spec.version]["test_cmd"]
    cmd = cmd if isinstance(cmd, str) else cmd[-1]
    _require(foundation._sha(cmd.encode()) == STOCK_COMMAND, "E63 stock tox command changed")
    return cmd


def _with_report_option(original, command):
    lines = original.splitlines(keepends=True)
    positions = [index for index, line in enumerate(lines) if command in line]
    _require(len(positions) == 1 and FLAG not in original, "E63 original script command is ambiguous")
    index = positions[0]
    line = lines[index]
    prefix = shlex.split(command)
    original_args = shlex.split(line)
    selected = original_args[len(prefix):]
    _require(line.startswith(command + " ") and line.endswith("\n")
             and prefix[0] == "tox" and prefix.count("--") == 1 and prefix[-1] == "--"
             and original_args[:len(prefix)] == prefix and len(selected) == 2
             and all(value and not value.startswith("-") for value in selected)
             and not any(x in line for x in ("$", "\\", "`", "\r", "&&", "||", ";", "|")),
             "E63 original selection is unbound")
    line = command + " " + FLAG + line[len(command):]
    _require(shlex.split(line) == [*prefix, FLAG, *selected], "E63 effective selection changed")
    lines[index] = line
    return "".join(lines)


def _parse_response(text, command, outer_args, argv_pins, selectors, official_stock_statuses, markers):
    start, end = markers
    start_line, end_line = "+ : " + shlex.quote(start), "+ : " + shlex.quote(end)
    lines = text.splitlines()
    exact_starts = [i for i, line in enumerate(lines) if line == start_line]
    exact_ends = [i for i, line in enumerate(lines) if line == end_line]
    _require(len(exact_starts) == len(exact_ends) == 1 and exact_starts[0] < exact_ends[0]
             and sum(start in line or end in line for line in lines) == 2, "evo_e63_stock_frame_unverified")
    scope = lines[exact_starts[0] + 1:exact_ends[0]]
    clean = [ANSI.sub("", line) for line in scope]
    for raw, stripped in zip(scope, clean):
        command_candidate = stripped.lstrip()
        _require(raw == command_candidate or not (XTRACE.match(command_candidate)
                 or TOX_COMMAND_SIGNAL.match(command_candidate)), "evo_e63_noncanonical_command_frame")
    outer = [(i, line) for i, line in enumerate(scope) if XTRACE.match(line)]
    _require(len(outer) == 1 and outer[0][1].startswith("+ tox ") and text.count(command) == 1,
             "evo_e63_outer_runner_changed")
    outer_index, outer_line = outer[0]
    measured_outer = shlex.split(outer_line[2:])
    _require(measured_outer == outer_args and _argv_sha256(measured_outer) == argv_pins["effective_outer_argv_sha256"],
             "evo_e63_effective_outer_argv_mismatch")
    env = [token[2:] for token in outer_args if re.fullmatch(r"-epy[0-9]+",token)]
    commands = [(i, TOX_COMMAND.fullmatch(line)) for i, line in enumerate(scope) if TOX_COMMAND_SIGNAL.match(line)]
    _require(len(env) == len(commands) == 1 and commands[0][1] is not None,
             "evo_e63_extra_or_unrecognized_tox_execution_frame")
    inner_index, inner_match = commands[0]
    _require(inner_match.group(1, 2, 3) == (env[0], "commands", "0"),
             "evo_e63_tox_execution_scope_mismatch")
    # Native typed argv and the observed shell rendering must round trip exactly. No option or path aliases are removed.
    measured_inner = shlex.split(inner_match[4])
    _require(_argv_sha256(measured_inner) == argv_pins["effective_inner_argv_sha256"]
             and measured_inner.count(FLAG) == 1 and measured_inner[-2:] == measured_outer[-2:]
             and ("--" not in measured_inner or measured_inner.index(FLAG) < measured_inner.index("--")),
             "evo_e63_effective_inner_argv_mismatch")
    clean = [line.strip() for line in clean]
    declared = tuple(node for group in selectors.values() for node in group)
    collects = [(i, int(match[1])) for i, line in enumerate(clean) if (match := COLLECT.fullmatch(line))]
    sessions = [i for i, line in enumerate(clean) if SESSION.fullmatch(line)]
    summary = [i for i, line in enumerate(clean) if SHORT.fullmatch(line)]
    _require(len(declared) == len(set(declared)) and len(collects) == len(sessions) == len(summary) == 1
             and collects[0][1] == len(declared)
             and not any(BAD_COLLECT.fullmatch(line) for line in clean), "evo_e63_collection_or_summary_unverified")
    summaries = [(i, match[1]) for i, line in enumerate(clean) if (match := SUMMARY.fullmatch(line))]
    _require(len(summaries) == 1, "evo_e63_final_summary_unverified")
    end_index, final = summaries[0]
    _require(outer_index < inner_index < sessions[0] < collects[0][0] < summary[0] < end_index,
             "evo_e63_runner_and_summary_out_of_order")
    totals = {}
    for part in final.split(","):
        metric = COUNT.fullmatch(part.strip())
        _require(metric is not None, "evo_e63_unknown_summary_category")
        count,kind = metric.groups()
        kind = kind.rstrip("s") if kind in ("errors", "warnings") else kind
        _require(kind not in totals, "evo_e63_conflicting_summary_counts")
        totals[kind] = int(count)
    _require(sum(count for name, count in totals.items() if name != "warning") == len(declared),
             "evo_e63_summary_declared_count_mismatch")
    independent = {}
    for line in clean[summary[0]+1:end_index]:
        match = RESULT.fullmatch(line)
        if match is None:
            continue
        nodes = [node for node in declared if match[2] == node or match[2].startswith(node + " - ")]
        _require(len(nodes) <= 1 and (not nodes or nodes[0] not in independent), "evo_e63_duplicate_or_ambiguous_name")
        if nodes:
            independent[nodes[0]] = match[1]
    stock = official_stock_statuses(text.split(command, 1)[1])
    _require(independent == {node: stock[node] for node in declared if node in stock},
             "evo_e63_official_independent_named_evidence_disagree")
    observed = Counter(FOOTER_CATEGORY[status] for status in independent.values())
    complete = len(independent) == len(declared)
    _require(all(observed[category] <= totals.get(category, 0)
                 and (not complete or observed[category] == totals.get(category, 0))
                 for category in FOOTER_CATEGORY.values()), "evo_e63_terminal_counts_disagree_with_named_evidence")
    return independent, totals


def _verify(case, item):
    from swebench.harness.constants import APPLY_PATCH_FAIL, END_TEST_OUTPUT, RESET_FAILED, START_TEST_OUTPUT, TESTS_ERROR, TESTS_TIMEOUT
    from swebench.harness.log_parsers import MAP_REPO_TO_PARSER
    from swebench.harness.log_parsers.python import parse_log_pytest_v2

    command = _command(case)
    _require(foundation._sha(case.eval_script.encode()) == EFFECTIVE_SCRIPT
             and MAP_REPO_TO_PARSER[case.test_spec.repo] is parse_log_pytest_v2, "E63 scoped script or parser changed")
    runner = [shlex.split(line) for line in case.eval_script.splitlines() if line.startswith(command + " " + FLAG + " ")]
    _require(len(runner) == 1, "E63 scoped runner was not bound")
    transport = case.metadata["evaluator_reporting_transport"]
    argv_pins = transport["measured_argv_sha256"]
    selected = {key: getattr(case.test_spec, name) for key, name in PARTITIONS.items()}
    execution = local._docker("exec", "-i", "-w", local.WORKDIR, item.name, "/bin/bash", "-lc",
                             "exec /bin/bash -s 2>&1", data=case.eval_script.encode(), timeout=controls.EVAL_TIMEOUT)
    raw = execution.stdout or b""
    stats = {"official_shell_exit": execution.returncode, "official_log_sha256": foundation._sha(raw),
             "official_parser_completed": False, "exact_independent_declared_status_agreement": False}
    evidence = {}
    try:
        _require(execution.returncode == 0 and len(raw) <= MAX_LOG_BYTES, "evo_e63_shell_exit_or_stream_unverified")
        text = raw.decode("utf-8", errors="strict")
        _require(not any(marker in text for marker in (APPLY_PATCH_FAIL, RESET_FAILED, TESTS_ERROR, TESTS_TIMEOUT)),
                 "evo_e63_stock_error_marker")
        evidence, totals = _parse_response(text, command, runner[0], argv_pins, selected,
             lambda data: parse_log_pytest_v2(data, case.test_spec), (START_TEST_OUTPUT, END_TEST_OUTPUT))
        stats.update(official_parser_completed=True, exact_independent_declared_status_agreement=True,
                     exact_complete_runner_argv_verified=True, matched_declared_count=len(evidence),
                     reporting_terminal_counts=totals)
    except (UnicodeError, ValueError) as exc:
        reason = str(exc)
        stats["reason"] = reason if re.fullmatch(r"evo_e63_[a-z0-9_]+", reason) else "evo_e63_unverified_reporting_output"
    for key, nodes in selected.items():
        stats[key], stats[key + "_counts"] = controls._partition_score(evidence, nodes)
        stats[key + "_selectors_sha256"] = foundation._sha(json.dumps(nodes).encode())
    return stats


class Runtime(prior.Runtime):
    @classmethod
    def load(cls, root: Path):
        foundation._pinned_file(Path(prior.__file__), V3_SHA256)
        stock = prior.Runtime.load(root)
        manifest = _metadata(root / "preflight/arm-plan-001/arm-manifest.json", MANIFEST_SHA256)
        row = manifest["rows"][POSITION - 1]
        _require((row["position"], row["instance_id"], row["phase"], row["base_commit"]) ==
                 (POSITION, TASK, "paired_target", BASE), "E63 ordered manifest scope changed")
        case = stock._cases[TASK]
        _require(case.base_commit == BASE and case.platform_image == PLATFORM_IMAGE
                 and case.evaluator_spec_sha256 == STOCK_BINDING and case.metadata["executed_eval_sha256"] == STOCK_SCRIPT
                 and foundation._sha(case.eval_script.encode()) == STOCK_SCRIPT and case.metadata["parser"] == "parse_log_pytest_v2"
                 and case.metadata["swebench_source_sha256"]["swebench.harness.log_parsers.python"] == STOCK_PARSER
                 and case.metadata["target_count"] == 1 and case.metadata["regression_count"] == 16,
                 "E63 original evaluator scope changed")
        green = _replay_controls(root)
        command = _command(case)
        effective = _with_report_option(case.eval_script, command)
        _require(foundation._sha(effective.encode()) == EFFECTIVE_SCRIPT, "E63 transport bytes changed")
        stock_outer = [shlex.split(line) for line in case.eval_script.splitlines() if line.startswith(command + " ")]
        effective_outer = [shlex.split(line) for line in effective.splitlines() if line.startswith(command + " ")]
        _require(len(stock_outer) == len(effective_outer) == 1, "E63 full outer argv absent")
        argv_pins = _full_argv_capability(root, stock_outer[0], effective_outer[0])
        provenance = {"schema": "personal-memory/evo-sphinx-reporting-transport/v1", "instance_id": TASK, "position": POSITION,
              "image_id": IMAGE, "original_evaluator_spec_sha256": STOCK_BINDING, "original_eval_sha256": STOCK_SCRIPT,
              "effective_eval_sha256": EFFECTIVE_SCRIPT, "stock_parser_source_sha256": STOCK_PARSER, "report_option": FLAG,
              "source_sha256": foundation._sha(Path(__file__).read_bytes()), "pinned_control_evidence_by_path": PINS,
              "green_scope_sha256": PINS[GREEN + "/scratch-controls-closure-001.json"],
              "green_scratch_code_sha256": green["scratch_code_sha256"], "measured_argv_sha256": argv_pins,
              "full_argv_capability_closure_sha256": FULL_ARGV_RECEIPT_SHA256}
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
                  "image_id": None, "target": None, "regression": None}
        try:
            with foundation._container(case, output / "container-request.json", audit) as (item, image_id):
                _require(image_id == IMAGE, "E63 local config image changed")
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
        except local.CLBenchEvaluationError as exc:
            result.update(target=None, regression=None, reason=str(exc))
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
