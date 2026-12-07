"""Transparent current-policy admission of pinned earlier measurement facts.

An archived observer is executed byte for byte for new natural controls. Its
older local verdict remains an immutable diagnostic. This module independently
replays all numeric/process/request/snapshot facts under the current policy.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import types

from tools.rsi_memory_study.five_repo_environments import ROOT, file_pin, sha, write_json
from tools.rsi_memory_study import five_repo_qualification as policy

QUALIFIER_SHA256 = "59c09055f3d552533d3696464624842c9b4fe2e44e8a23bfe335d1df82875506"


def _require(value, message):
    if not value:
        raise ValueError(message)


def _pin_raw(pin):
    from tools.rsi_memory_study.task_environment import _pin
    return _pin(ROOT, pin)


def _document(pin):
    return json.loads(_pin_raw(pin))


def check_source_bindings(observed, loaded_qualifier, disk_qualifier, observer_raw):
    _require(observed.get("instrumenter_source", {}).get("sha256") == observed.get("instrumenter_source_sha256")
             == sha(observer_raw), "original observer reference and declared/executed source SHA disagree")
    _require(sha(loaded_qualifier) == sha(disk_qualifier) == QUALIFIER_SHA256,
             "actual loaded and current qualifier must equal the exact original trusted qualifier")


def load_archived_producer(pin):
    raw = _pin_raw(pin)
    path = ROOT / pin["path"]
    module = types.ModuleType("_rsi_exact_archived_environment_observer")
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    _require(module._PRODUCER_SOURCE_BYTES == raw, "archived observer did not capture its actual executed bytes")
    module.ROOT = ROOT
    module.TOOL = ROOT / "tools/five_repo_solver_images"
    # PARENT_LOCK is unused by natural controls, but keep every root-derived
    # producer path explicit rather than retaining an accidental archive path.
    module.PARENT_LOCK = ROOT / "tools/memory_probe_solver_image/solver-image.lock.json"
    return module


@contextmanager
def exact_observation_policy(observed):
    expected = policy.qualification_admission_policy_v2()
    _require(observed == expected, "only the exact known v2 observation dependency can be rebound")
    original = policy.qualification_admission_policy
    policy.qualification_admission_policy = policy.qualification_admission_policy_v2
    try:
        yield
    finally:
        policy.qualification_admission_policy = original


def natural_result_valid(actual, original, natural_request, original_request, scenario_id):
    flags = ("owned_cleanup_proven", "guard_assets_verified", "evaluator_containers_removed", "evaluator_quiescent",
             "snapshot_unchanged", "all_evaluators_network_none", "reference_candidate_removed")
    return (actual.get("status") == "completed" and actual.get("provider_called") is False
        and actual.get("schema") == original.get("schema") == "rsi-memory-v1.baseline-result/v1"
        and actual.get("scenario_id") == original.get("scenario_id") == natural_request.get("scenario_id") == scenario_id
        and actual.get("task_id") == original.get("task_id") == natural_request.get("task_id")
        and type(actual.get("task_id")) is str and bool(actual["task_id"])
        and actual.get("qualification_kind") == original.get("qualification_kind") == natural_request.get("qualification_kind") == "reference"
        and actual.get("hidden_test_content_exported") is actual.get("reference_content_exported") is False
        and natural_request.get("reference_content_exported") is False
        and actual.get("exception_type") is None and actual.get("infrastructure_failure_reason") is None
        and all(actual.get(key) is True for key in flags)
        and policy.natural_reference_verdicts_valid(actual.get("partition_statuses"), original.get("partition_statuses"), scenario_id)
        and natural_request == original_request and natural_request.get("evaluation_timeout_seconds") == 180
        and actual.get("snapshot_sha256") == original.get("snapshot_sha256"))


def _source_inventory():
    files = [*list((ROOT / "src").rglob("*.py")), *list((ROOT / "tools/rsi_memory_study").rglob("*.py"))]
    return {p.relative_to(ROOT).as_posix(): sha(p.read_bytes()) for p in sorted(files) if not p.is_symlink()}


def replay_admission(original_summary, output):
    from tools.rsi_memory_study import task_environment as env
    from tools.rsi_memory_study import qualify as qualifier
    original_summary = Path(original_summary).resolve()
    output = Path(output).absolute()
    _require(".." not in output.parts and output.is_relative_to(ROOT / "artifacts/rsi-memory-v1")
        and not output.exists() and not any(p.is_symlink() for p in (output, *output.parents)), "fresh owned admission replay required")
    original = json.loads(original_summary.read_bytes())
    observed = _document(original["opaque_stream_manifest"])
    _require(observed.get("qualification_admission_policy") == policy.qualification_admission_policy_v2(),
             "exact known v2 instrumented observation required")
    check_source_bindings(observed, qualifier._QUALIFIER_SOURCE_BYTES, Path(qualifier.__file__).read_bytes(),
                          _pin_raw(observed["instrumenter_source"]))
    recipe_path = original_summary.parent / "environment-recipe.json"
    recipe = json.loads(recipe_path.read_bytes())
    core = deepcopy(recipe)
    _require(core.pop("schema") == env.RECIPE_SCHEMA, "pinned original recipe required")
    qualifications = {task: {kind: file_pin(original_summary.parent / (task + "-" + kind) / "result.json")
                            for kind in ("baseline", "reference")} for task in core["tasks"]}
    for kinds in qualifications.values():
        for reference in kinds.values():
            value = _document(reference)
            folder = ROOT / reference["path"].rsplit("/", 1)[0]
            request = _document({"path": (folder / "request.json").relative_to(ROOT).as_posix(), "sha256": value["request_sha256"]})
            _require(request.get("qualifier_sha256") == sha((folder / "qualify.py").read_bytes()) == QUALIFIER_SHA256,
                     "an original measurement did not execute the exact pinned qualifier")
    manifest = {"schema": env.MANIFEST_SCHEMA, **core, "qualifications": qualifications,
                "qualification_observations": original["opaque_stream_manifest"]}
    # Fail before spending resources unless every original measurement already
    # satisfies current T/count/actual-process rules. No natural control repairs T.
    policy.verify_qualification_observations(manifest, read_ref=_document)
    output.mkdir(parents=True)
    write_json(output / "environment-manifest.json", manifest)
    proof = env.verify_task_environment(ROOT, file_pin(output / "environment-manifest.json"))
    write_json(output / "original-controls-current-policy-replay.json", proof)
    archived = load_archived_producer(observed["instrumenter_source"])
    before = _source_inventory()
    applied = policy.qualification_admission_policy()
    execution = {"schema": "rsi-memory-v1.archived-environment-observer-execution/v1",
        "actual_observer_source": observed["instrumenter_source"], "actual_observer_source_sha256": sha(archived._PRODUCER_SOURCE_BYTES),
        "root_configuration": str(ROOT), "tool_configuration": str(archived.TOOL),
        "parent_lock_configuration": str(archived.PARENT_LOCK), "dependency_source_sha256s_before": before,
        "observation_policy_function_binding": "qualification_admission_policy_v2",
        "observation_policy": observed["qualification_admission_policy"], "applied_admission_policy": applied,
        "original_diagnostic_summary": file_pin(original_summary), "original_recipe": file_pin(recipe_path),
        "provider_called": False, "model_qualification_inherited": False}
    write_json(output / "archived-execution-start.json", execution)
    with exact_observation_policy(observed["qualification_admission_policy"]):
        natural = archived.qualify_natural_references(recipe_path, output / "archived-natural-reference-controls",
            {task: kinds["reference"] for task, kinds in qualifications.items()})
    after = _source_inventory()
    _require(before == after, "producer dependency source changed during archived natural controls")
    natural_streams = _document(natural["natural_reference_streams"])
    _require(natural_streams.get("instrumenter_source_sha256") == observed["instrumenter_source_sha256"]
        and natural_streams.get("qualification_admission_policy") == observed["qualification_admission_policy"]
        and natural_streams.get("instrument_junit") is False and natural_streams.get("inherited_junit_environment") is False
        and natural_streams.get("instrumentation_scope") == "none" and natural_streams.get("junit_counts") == [],
        "natural observer/policy/argv context differs from the original exact observation")
    _require(set(natural["natural_reference_qualifications"]) == set(qualifications), "all exact natural references required")
    for task, reference in natural["natural_reference_qualifications"].items():
        actual = _document(reference)
        prior = _document(qualifications[task]["reference"])
        request = _document({"path": reference["path"].rsplit("/", 1)[0] + "/request.json", "sha256": actual["request_sha256"]})
        prior_request = _document({"path": qualifications[task]["reference"]["path"].rsplit("/", 1)[0] + "/request.json",
                                   "sha256": prior["request_sha256"]})
        _require(natural_result_valid(actual, prior, request, prior_request, core["scenario_id"]),
                 "natural reference target/R/request/snapshot/lifecycle does not match original measurements")
    count_rows = [row for row in observed["junit_counts"] if row["kind"] == "reference"]
    actual_streams = natural_streams.get("streams", [])
    _require(len(actual_streams) == len(count_rows), "complete actual natural process witnesses required")
    for ordinal, (row, count) in enumerate(zip(actual_streams, count_rows), start=1):
        _require(row.get("ordinal") == row.get("invocation_ordinal") == ordinal
            and type(row.get("process_exit_code")) is int
            and row["process_exit_code"] == (1 if count["failures"] > 0 else 0)
            and row.get("docker_logs_exit_code") == 0, "actual natural exit does not match measured reference T/R context")
    result = deepcopy(original)
    result.update(status="READY", eligible_task_count=len(qualifications),
        applied_policy=applied, environment_manifest=file_pin(output / "environment-manifest.json"),
        original_diagnostic_summary=file_pin(original_summary), natural_reference_status="PASS",
        natural_reference_count=len(qualifications), natural_reference_qualifications=natural["natural_reference_qualifications"],
        natural_reference_streams=natural["natural_reference_streams"],
        archived_natural_legacy_gate_status=natural["natural_reference_status"],
        archived_natural_legacy_summary=file_pin(output / "archived-natural-reference-controls/natural-reference-summary.json"),
        archived_observer_execution=file_pin(output / "archived-execution-start.json"))
    for task in qualifications:
        result["tasks"][task]["eligible"] = True
    result["reference_regression_metrics"] = {task: {"status": result["tasks"][task]["reference"]["partition_statuses"]["regression"],
        **{key: sum(row[key] for row in count_rows if row["task_id"] == task and row["partition"] == "regression")
           for key in ("executed", "passed", "failures", "errors", "skipped")}} for task in qualifications}
    write_json(output / "aggregate-summary.json", result)
    write_json(output / "archived-execution-close.json", {"schema": execution["schema"], "dependency_source_unchanged": True,
        "dependency_source_sha256s_after": after, "aggregate_summary": file_pin(output / "aggregate-summary.json"),
        "old_records_rewritten": False, "provider_called": False, "model_qualification_inherited": False})
    return result
