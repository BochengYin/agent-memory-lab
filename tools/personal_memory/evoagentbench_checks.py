"""Provider-free EvoAgentBench SWE controls using the official SWE-bench v3 parser."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from importlib import metadata
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from typing import Any, Iterator
from uuid import uuid4

from agent_memory_lab.repository_scenario.test_patch import repository_test_patch_targets

from . import clbench_checks as local

RUNNER_SHA256 = "a45b1fe4e2f0c8390b2b2938ac83e92ed5979000856808f3679c07812e9e6dcd"
ENRICHED_SHA256 = "030cfd7f2a704c4c0226e7f104c725a3b41230b1d3517f9c915ad7ea5be3fa25"
EVALUATOR_VERSION = "3.0.0"
LEGACY_ACTIVATION = "source /opt/miniconda3/bin/activate"
PROFILE_ACTIVATION = "source /opt/miniconda3/etc/profile.d/conda.sh"
EVAL_TIMEOUT = 600
ARMS = ("base", "reference")
CONTROL_IMAGES = {
    "matplotlib__matplotlib-22871": (
        "train", "a7b7260bf06c20d408215d95ce20a1a01c12e5b1",
        "swebench/sweb.eval.x86_64.matplotlib_1776_matplotlib-22871:latest",
        "sha256:0b50468d5fab27e15ed1d19f001d357534872b4392b71683e400923881c258aa",
    ),
    "mwaskom__seaborn-3187": (
        "test", "22cdfb0c93f8ec78492d87edb810f10cb7f57a31",
        "swebench/sweb.eval.x86_64.mwaskom_1776_seaborn-3187:latest",
        "sha256:6c0cd3296b90a84889796531ab87a0ed8779015b2bbd2e8d99adbdef95397b03",
    ),
}


@dataclass(frozen=True)
class EvoCase:
    """An evaluator-owned instance specification. It contains sealed inputs."""

    instance_id: str
    split: str
    base_commit: str
    image_tag: str
    platform_digest: str
    platform_image: str
    repo: str
    test_spec: Any
    eval_script: str
    source_script_sha256: str
    activation_replacements: int
    reference_patch: bytes
    protected_paths: frozenset[str]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pinned_rows(path: Path, expected_sha: str, columns: list[str]) -> dict[str, dict]:
    import pyarrow.parquet as pq

    raw = path.read_bytes()
    if _sha(raw) != expected_sha:
        raise ValueError("official Evo input differs from its byte pin")
    parquet = pq.ParquetFile(io.BytesIO(raw))
    table = parquet.read(columns=columns, use_threads=False)
    parquet.close()
    selected = [row for row in table.to_pylist() if row["instance_id"] in CONTROL_IMAGES]
    rows = {row["instance_id"]: row for row in selected}
    if len(selected) != len(CONTROL_IMAGES) or rows.keys() != CONTROL_IMAGES.keys():
        raise ValueError("unexpected Evo control instance membership")
    return rows


def _selectors(row: dict, key: str) -> list[str]:
    value = row[key]
    values = json.loads(value) if isinstance(value, str) else value
    if (not isinstance(values, list) or any(not isinstance(item, str) or not item for item in values)
            or len(set(values)) != len(values)):
        raise ValueError("invalid official Evo selectors")
    return values


def _adapt_activation(source_script: str) -> tuple[str, int]:
    lines = source_script.splitlines(keepends=True)
    selected = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == LEGACY_ACTIVATION]
    if len(selected) != 2:
        raise ValueError("unexpected activation instructions in official Evo evaluator")
    for i in selected:
        lines[i] = PROFILE_ACTIVATION + lines[i][len(LEGACY_ACTIVATION):]
    return "".join(lines), len(selected)


def load_controls(runner: Path, enriched: Path) -> dict[str, EvoCase]:
    """Build the official v3 Python evaluator using frozen data bytes and no network."""
    from swebench.harness.constants import MAP_REPO_VERSION_TO_SPECS
    from swebench.harness.test_spec.python import make_eval_script_list_py
    from swebench.harness.test_spec.test_spec import TestSpec

    if metadata.version("swebench") != EVALUATOR_VERSION:
        raise ValueError("expected the EvoAgentBench SWE-bench version pin")
    common = ["instance_id", "repo", "version", "base_commit", "test_patch", "patch",
              *local.PARTITIONS.values()]
    source = _pinned_rows(runner, RUNNER_SHA256, common)
    checked = _pinned_rows(enriched, ENRICHED_SHA256, [*common, "image", "eval_script"])
    cases = {}
    for instance, (split, base, image, digest) in CONTROL_IMAGES.items():
        row, other = source[instance], checked[instance]
        for key in common:
            if key in local.PARTITIONS.values():
                same = _selectors(row, key) == _selectors(other, key)
            else:
                same = row[key] == other[key]
            if not same:
                raise ValueError("official Evo control input versions disagree")
        if row["base_commit"] != base or other["image"] != image:
            raise ValueError("Evo control does not match pinned environment")
        options = MAP_REPO_VERSION_TO_SPECS[row["repo"]][row["version"]]
        eval_list = make_eval_script_list_py(
            row, options, "testbed", local.WORKDIR, base, row["test_patch"],
        )
        test_spec = TestSpec(
            instance_id=instance, repo=row["repo"], version=row["version"], arch="x86_64",
            repo_script_list=[], env_script_list=[], eval_script_list=eval_list, language="py",
            docker_specs=options.get("docker_specs", {}), namespace="swebench",
            FAIL_TO_PASS=_selectors(row, "FAIL_TO_PASS"), PASS_TO_PASS=_selectors(row, "PASS_TO_PASS"),
        )
        source_script = test_spec.eval_script
        eval_script, count = _adapt_activation(source_script)
        if _adapt_activation(other["eval_script"])[1] != count:
            raise ValueError("activation compatibility differs from enriched official release")
        protected = {path.as_posix() for path in repository_test_patch_targets(row["test_patch"])}
        protected.update(node.split("::", 1)[0] for node in test_spec.FAIL_TO_PASS + test_spec.PASS_TO_PASS
                         if "::" in node)
        cases[instance] = EvoCase(
            instance, split, base, image, digest, image.removesuffix(":latest") + "@" + digest,
            row["repo"], test_spec, eval_script, _sha(source_script.encode()), count,
            row["patch"].encode(), frozenset(protected),
        )
    return cases


def _valid_case(case: EvoCase) -> None:
    expected = CONTROL_IMAGES.get(case.instance_id)
    if expected != (case.split, case.base_commit, case.image_tag, case.platform_digest):
        raise ValueError("unregistered Evo control")
    if case.platform_image != case.image_tag.removesuffix(":latest") + "@" + case.platform_digest:
        raise ValueError("unpinned Evo control image")


@contextmanager
def _container(case: EvoCase, request: Path, cleanup: Path) -> Iterator[local._Container]:
    _valid_case(case)
    container = local._Container(name="aml-evo-" + uuid4().hex)
    local._save(request, {"instance_id": case.instance_id, "platform_image": case.platform_image,
                           "base_commit": case.base_commit, "name": container.name,
                           "token": container.token, "network": "none"})
    try:
        inspected = local._require(local._docker(
            "image", "inspect", "--format", "{{.Os}}/{{.Architecture}} {{.Id}}", case.platform_image,
        ), "evo_image_unavailable").decode("ascii").strip()
        if inspected != "linux/amd64 " + case.platform_digest:
            raise local.CLBenchEvaluationError("evo_local_platform_image_mismatch")
        local._require(local._docker(
            "create", "--pull=never", "--platform=linux/amd64", "--network=none", "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true", "--pids-limit", "256", "--name", container.name,
            "--label", f"{local.OWNER_LABEL}={container.token}", "-w", local.WORKDIR,
            "--entrypoint", "/bin/sleep", case.platform_digest, "7200",
        ), "evo_container_create_failed")
        local._require(local._docker("start", container.name), "evo_container_start_failed")
        git = ("git", "-c", f"safe.directory={local.WORKDIR}")
        local._require(container.execute(*git, "checkout", "--detach", "--force", case.base_commit),
                       "evo_base_checkout_failed")
        head = local._require(container.execute(*git, "rev-parse", "HEAD"), "evo_head_missing")
        if head.decode("ascii").strip() != case.base_commit:
            raise local.CLBenchEvaluationError("evo_base_commit_mismatch")
        local._require(container.execute(*git, "clean", "-fd"), "evo_clean_failed")
        yield container
    finally:
        try:
            closure = container.cleanup()
        except (local.CLBenchEvaluationError, OSError, subprocess.TimeoutExpired):
            closure = {"name": container.name, "absent": False, "reason": "cleanup_unverified"}
        local._save(cleanup, closure)


def checkout(case: EvoCase, dest: Path, audit: Path) -> str:
    """Export only the verified base Git commit's files, without Git metadata."""
    if dest.exists() or dest.is_symlink() or audit.exists() or audit.is_symlink():
        raise ValueError("Evo checkout workspace and audit must be exclusive")
    request = audit.with_name(audit.stem + "-request.json")
    with _container(case, request, audit) as container:
        archive = local._require(container.execute(
            "git", "-c", f"safe.directory={local.WORKDIR}", "archive", "--format=tar", case.base_commit,
        ), "evo_base_archive_failed")
        dest.mkdir(parents=True, mode=0o700)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
            members = source.getmembers()
            if any(".git" in PurePosixPath(member.name).parts for member in members):
                raise local.CLBenchEvaluationError("evo_solver_archive_contains_git_metadata")
            source.extractall(dest, members=members, filter="data")
    if json.loads(audit.read_text())["absent"] is not True:
        raise local.CLBenchEvaluationError("evo_checkout_cleanup_unverified")
    return local.tree_sha256(dest)


def _partition_score(statuses: dict[str, str], selectors: list[str]) -> tuple[bool | None, dict]:
    values = [statuses.get(node) for node in selectors]
    passed = values.count("PASSED")
    failed = values.count("FAILED")
    unknown = len(values) - passed - failed
    score = not failed if values and not unknown else None
    return score, {"declared": len(values), "passed": passed, "failed": failed, "unknown": unknown}


def _verify(case: EvoCase, container: local._Container, patch: bytes) -> dict:
    from swebench.harness.grading import get_eval_report, get_logs_eval

    # The upstream evaluator prints test boundaries through shell xtrace on stderr.
    execution = local._docker(
        "exec", "-i", "-w", local.WORKDIR, container.name, "/bin/bash", "-lc",
        "exec /bin/bash -s 2>&1", data=case.eval_script.encode(), timeout=EVAL_TIMEOUT,
    )
    raw_log = execution.stdout or b""
    with TemporaryDirectory(prefix="aml-evo-evaluator-only-") as name:
        path = Path(name) / "official.log"
        path.write_text(raw_log.decode("utf-8", errors="replace"), encoding="utf-8")
        statuses, parsed = get_logs_eval(case.test_spec, str(path))
        if not parsed:
            statuses = {}
        report = get_eval_report(
            case.test_spec,
            {"instance_id": case.instance_id, "model_patch": patch.decode("utf-8", errors="replace")},
            str(path), include_tests_status=True,
        )[case.instance_id]
    result = {"official_shell_exit": execution.returncode, "official_log_sha256": _sha(raw_log),
              "official_parser_completed": parsed, "official_resolved": report["resolved"] if parsed else None}
    for key, selectors in (("target", case.test_spec.FAIL_TO_PASS), ("regression", case.test_spec.PASS_TO_PASS)):
        score, counts = _partition_score(statuses, selectors)
        result[key] = score
        result[f"{key}_counts"] = counts
        result[f"{key}_selectors_sha256"] = _sha(json.dumps(selectors).encode())
    return result


def evaluate(case: EvoCase, candidate: Path | None, output: Path, *, reference: bool = False) -> dict:
    """Run a protected Evo evaluation and retain proof without test or patch bodies."""
    _valid_case(case)
    if reference and candidate is not None:
        raise ValueError("Evo reference and candidate evaluation are mutually exclusive")
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    audit = output / "container-cleanup.json"
    result: dict[str, Any] = {
        "instance_id": case.instance_id, "provider_called": False,
        "mode": "reference" if reference else "candidate" if candidate is not None else "base",
        "target": None, "regression": None, "swebench_version": EVALUATOR_VERSION,
        "base_commit": case.base_commit, "platform_image": case.platform_image,
        "source_eval_sha256": case.source_script_sha256,
        "executed_eval_sha256": _sha(case.eval_script.encode()),
        "activation_line_replacements": case.activation_replacements,
    }
    try:
        with _container(case, output / "container-request.json", audit) as container:
            patch = b""
            if reference:
                patch = case.reference_patch
            elif candidate is not None:
                patch, ignored = local._candidate_patch(container, candidate, set(case.protected_paths))
                result["ignored_protected_file_count"] = ignored
            local._apply(container, patch, "evo_patch_apply_failed")
            result["patch_sha256"] = _sha(patch)
            result.update(_verify(case, container, patch))
    except local.CLBenchEvaluationError as exc:
        result["reason"] = str(exc)
    except subprocess.TimeoutExpired:
        result["reason"] = "evo_evaluator_timeout"
    except (OSError, ValueError):
        result["reason"] = "evo_evaluation_input_or_evidence_unavailable"
    cleanup = json.loads(audit.read_text()) if audit.is_file() else {"absent": False}
    absent = cleanup.get("absent") is True
    if not absent:
        result.update({"target": None, "regression": None, "reason": "evo_evaluator_cleanup_unverified"})
    result["owned_evaluator_cleanup"] = [cleanup]
    result["owned_absence_verified"] = absent
    local._save(output / "receipt.json", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--enriched", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--instance", choices=list(CONTROL_IMAGES))
    args = parser.parse_args()
    cases = load_controls(args.runner, args.enriched)
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    rows = []
    source_hashes = {"runner": RUNNER_SHA256, "enriched": ENRICHED_SHA256}
    local._save(args.output / "request.json", {"data_sha256": source_hashes,
                "module_sha256": _sha(Path(__file__).read_bytes()), "provider": None,
                "instance_ids": [args.instance] if args.instance else list(cases)})
    for instance, case in cases.items():
        if args.instance and args.instance != instance:
            continue
        directory = args.output / instance
        directory.mkdir(mode=0o700)
        with TemporaryDirectory(prefix="aml-evo-public-export-") as tmp:
            base_tree_sha = checkout(case, Path(tmp) / "public-source", directory / "checkout.json")
        checks = {arm: evaluate(case, None, directory / arm, reference=arm == "reference") for arm in ARMS}
        good = (all(row["owned_absence_verified"] for row in checks.values())
                and checks["base"]["target"] is False and checks["base"]["regression"] is True
                and checks["reference"]["target"] is True and checks["reference"]["regression"] is True)
        summary = {"instance_id": instance, "base_tree_sha256": base_tree_sha, "control_pass": good,
                   "outcomes": {arm: {key: checks[arm][key] for key in ("target", "regression")} for arm in ARMS}}
        rows.append(summary)
        print(json.dumps(summary), flush=True)
    complete = all(row["control_pass"] for row in rows)
    local._save(args.output / "receipt.json", {"status": "controls_pass" if complete else "controls_incomplete",
                "rows": rows, "provider_calls": 0})
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
