"""Provider-free controls for two pinned, benign VibeMemBench tasks."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

import pyarrow.parquet as parquet

from . import clbench_checks as local
from .vibemembench_scoring import score_vibemembench_log

WORKSPACE = Path(__file__).resolve().parents[2]
PREFLIGHT = WORKSPACE / "artifacts/memory-rule-search/vibemembench-online-20261124-001/preflight"
WORKDIR = "/flake8-comprehensions"
IMAGE_REPO = "docker.io/swerebenchv2/adamchainz-flake8-comprehensions"
REPO = "adamchainz/flake8-comprehensions"
PATCH_OPTIONS = ("--3way", "--recount", "--ignore-space-change", "--whitespace=nowarn")
_PYTEST_SUMMARY = re.compile(
    rb"^\s*=*\s*[^\r\n]*\d+\s+(?:passed|failed)\b[^\r\n]*"
    rb"\bin\s+\d+(?:\.\d+)?s(?:\s+\([^)]*\))?\s*=*\s*$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class FrozenControl:
    instance_id: str
    dataset_sha256: str
    base_commit: str
    manifest_digest: str
    image_tag: str
    command_sha256: str
    target_count: int
    regression_count: int

    @property
    def image_ref(self) -> str:
        return f"{IMAGE_REPO}@{self.manifest_digest}"


SOURCE = FrozenControl(
    "adamchainz__flake8-comprehensions-143",
    "0e0bf9355f892ad74ae98d4e1c404f39fd6654a8e351ee3e6ab162e4a64cd3ad",
    "50609111046de95930cd96783c1c44dde05bbe0a",
    "sha256:d3f6f7aa4aed5b53efde236ff57b466f9c63f4a82014b371d7f5a9637854fea8",
    IMAGE_REPO + ":143-5060911",
    "b2a88456372bf86bf3ad21760d039b5cc0da14413ba730889c602bf2e68f321e",
    1,
    54,
)
TARGET = FrozenControl(
    "adamchainz__flake8-comprehensions-553",
    "22238743ca143276e3ff4616f569b3921c42945bfee1a6aa8fa376a02feebb98",
    "226a7e0e58b231d8ae47080a4459172b9a29b708",
    "sha256:3d5dff0f161e776a327984dfcba40e99066e58dd9df98bcc28f1a56c525aa1c5",
    IMAGE_REPO + ":553-226a7e0",
    "4353325166bcaf9a5001501ebdc83c380b317f2dddf9482827eee7cf71287a2e",
    1,
    102,
)


@dataclass(frozen=True)
class EvaluatorInput:
    """Keep private inputs in the evaluator. Never render or serialize this record."""

    control: FrozenControl
    reference_patch: bytes
    test_patch: bytes
    target: tuple[str, ...]
    regression: tuple[str, ...]
    command: tuple[str, ...]


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _selectors(value: list[str], count: int) -> tuple[str, ...]:
    if len(value) != count or len(set(value)) != count or not all(value):
        raise ValueError("Pinned Vibe test selector count or uniqueness differs")
    return tuple(value)


def load_control(path: Path, control: FrozenControl) -> EvaluatorInput:
    if path.resolve().is_relative_to(WORKSPACE) or _digest(path) != control.dataset_sha256:
        raise ValueError("Control Parquet is unpinned or resides inside the solver workspace")
    rows = parquet.read_table(
        path,
        columns=[
            "repo",
            "base_commit",
            "image_name",
            "language",
            "patch",
            "test_patch",
            "FAIL_TO_PASS",
            "PASS_TO_PASS",
            "install_config.test_cmd",
            "install_config.log_parser",
        ],
        filters=[("instance_id", "=", control.instance_id)],
    ).to_pylist()
    if len(rows) != 1:
        raise ValueError("Pinned evaluator input does not contain exactly one task")
    row = rows[0]
    observed = (
        row["repo"],
        row["base_commit"],
        row["image_name"],
        row["language"],
        row["log_parser"],
    )
    expected = (REPO, control.base_commit, control.image_tag, "python", "parse_log_pytest")
    if observed != expected or _sha(row["test_cmd"].encode()) != control.command_sha256:
        raise ValueError("Control task identity or command does not match the committed pins")
    argv = tuple(shlex.split(row["test_cmd"]))
    if (
        not argv
        or argv[0] != "pytest"
        or "\n" in row["test_cmd"]
        or any(token in {";", "&&", "||", "|", ">", "<"} for token in argv)
        or not row["patch"]
        or not row["test_patch"]
    ):
        raise ValueError("The sample requires a single pinned pytest command and both patches")
    return EvaluatorInput(
        control,
        row["patch"].encode(),
        row["test_patch"].encode(),
        _selectors(row["FAIL_TO_PASS"], control.target_count),
        _selectors(row["PASS_TO_PASS"], control.regression_count),
        argv,
    )


def _image_id(control: FrozenControl) -> str:
    result = local._require(
        local._docker(
            "image",
            "inspect",
            "--format",
            "{{.Os}}/{{.Architecture}} {{.Id}}\n{{json .RepoDigests}}",
            control.image_ref,
        ),
        "vibe_image_unavailable",
    ).decode("ascii")
    header, digests = result.strip().splitlines()
    available = {value.removeprefix("docker.io/") for value in json.loads(digests)}
    platform, config_id = header.split()
    if (
        platform != "linux/amd64"
        or not local.IMAGE_ID.fullmatch(config_id)
        or control.image_ref.removeprefix("docker.io/") not in available
    ):
        raise local.CLBenchEvaluationError("vibe_image_identity_mismatch")
    return config_id


@contextmanager
def _container(control: FrozenControl, output: Path):
    container = local._Container(name="aml-vibe-check-" + uuid4().hex)
    local._save(
        output / "request.json",
        {
            "instance_id": control.instance_id,
            "base_commit": control.base_commit,
            "platform_image": control.image_ref,
            "name": container.name,
            "token": container.token,
            "network": "none",
        },
    )
    try:
        config_id = _image_id(control)
        local._require(
            local._docker(
                "create",
                "--pull=never",
                "--platform=linux/amd64",
                "--network=none",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                "--pids-limit",
                "256",
                "--name",
                container.name,
                "--label",
                f"{local.OWNER_LABEL}={container.token}",
                "--workdir",
                WORKDIR,
                "--entrypoint",
                "/bin/sleep",
                config_id,
                "1800",
            ),
            "vibe_container_create_failed",
        )
        inspected = (
            local._require(
                local._docker(
                    "inspect",
                    "--format",
                    "{{.HostConfig.NetworkMode}} {{.Image}} {{json .Mounts}}",
                    container.name,
                ),
                "vibe_container_inspect_failed",
            )
            .decode("ascii")
            .strip()
        )
        net, actual_image, mounts = inspected.split(maxsplit=2)
        if net != "none" or actual_image != config_id or json.loads(mounts):
            raise local.CLBenchEvaluationError("vibe_container_isolation_mismatch")
        local._require(local._docker("start", container.name), "vibe_container_start_failed")
        git = ("git", "-c", f"safe.directory={WORKDIR}")
        local._require(
            container.execute(
                *git,
                "checkout",
                "--detach",
                "--force",
                control.base_commit,
                cwd=WORKDIR,
            ),
            "vibe_checkout_failed",
        )
        actual_head = (
            local._require(
                container.execute(
                    *git,
                    "rev-parse",
                    "HEAD",
                    cwd=WORKDIR,
                ),
                "vibe_head_unavailable",
            )
            .decode("ascii")
            .strip()
        )
        if actual_head != control.base_commit:
            raise local.CLBenchEvaluationError("vibe_checked_out_head_mismatch")
        yield container, actual_head, config_id
    finally:
        try:
            cleanup = container.cleanup()
        except (local.CLBenchEvaluationError, subprocess.TimeoutExpired, OSError):
            cleanup = {"name": container.name, "absent": False, "reason": "cleanup_unverified"}
        local._save(output / "cleanup.json", cleanup)


def _apply(container, patch: bytes, stage: str) -> None:
    local._require(
        container.execute(
            "git",
            "-c",
            f"safe.directory={WORKDIR}",
            "apply",
            *PATCH_OPTIONS,
            "-",
            data=patch,
            cwd=WORKDIR,
        ),
        stage,
    )


def _run_arm(case: EvaluatorInput, arm: str, output: Path) -> dict:
    output.mkdir(parents=True)
    result = {"status": "NOT_EVALUATED", "instance_id": case.control.instance_id, "arm": arm}
    try:
        with _container(case.control, output) as (container, head, config_id):
            if arm == "reference":
                _apply(container, case.reference_patch, "vibe_reference_patch_failed")
            _apply(container, case.test_patch, "vibe_hidden_test_patch_failed")
            execution = container.execute(*case.command, cwd=WORKDIR, timeout=600)
            raw = (execution.stdout or b"") + (execution.stderr or b"")
            execution_proven = execution.returncode in (0, 1) and bool(_PYTEST_SUMMARY.search(raw))
            score = score_vibemembench_log(
                raw,
                parser_name="parse_log_pytest",
                expected_target=case.target,
                expected_regression=case.regression,
                test_execution_proven=execution_proven,
            )
            result.update(
                {
                    "status": score.status,
                    "raw_log_sha256": _sha(raw),
                    "test_command_exit": execution.returncode,
                    "test_execution_proven": execution_proven,
                    "container_image_config_id": config_id,
                    "checked_out_head": head,
                    "score": asdict(score),
                }
            )
    except local.CLBenchEvaluationError as error:
        result["status"] = str(error)
    except subprocess.TimeoutExpired:
        result["status"] = "CONTAINER_TEST_OR_OPERATION_TIMED_OUT"
    closure = json.loads((output / "cleanup.json").read_bytes())
    result["exact_owned_container_absent"] = closure["absent"]
    local._save(output / "receipt.json", result)
    return result


def run_controls(targets_path: Path, sources_path: Path, output: Path) -> dict:
    if output.resolve().parent != PREFLIGHT or output.exists():
        raise ValueError("Controls output must be a new child of the Vibe preflight directory")
    cases = [load_control(sources_path, SOURCE), load_control(targets_path, TARGET)]
    output.mkdir()
    results = []
    for case in cases:
        for arm in ("base", "reference"):
            result = _run_arm(case, arm, output / case.control.instance_id / arm)
            expected_t = "FAIL" if arm == "base" else "PASS"
            score = result.get("score", {})
            results.append(
                {
                    "instance_id": case.control.instance_id,
                    "arm": arm,
                    "status": result["status"],
                    "T": score.get("target", {}).get("verdict"),
                    "R": score.get("regression", {}).get("verdict"),
                    "exact_owned_container_absent": result["exact_owned_container_absent"],
                    "matches_expected": (
                        score.get("target", {}).get("verdict") == expected_t
                        and score.get("regression", {}).get("verdict") == "PASS"
                        and result["exact_owned_container_absent"]
                    ),
                }
            )
            if not result["exact_owned_container_absent"]:
                break
        if not results[-1]["exact_owned_container_absent"]:
            break
    qualified = len(results) == 4 and all(result["matches_expected"] for result in results)
    summary = {
        "status": "VIBE_TWO_CONTROL_TASKS_QUALIFIED" if qualified else "VIBE_CONTROLS_INCOMPLETE",
        "dispatch_allowed": False,
        "zero_model_calls": True,
        "helper_sha256": _digest(Path(__file__)),
        "score_helper_sha256": _digest(Path(__file__).with_name("vibemembench_scoring.py")),
        "reference_patch_present_only_in_reference_control": True,
        "hardening": "Pinned amd64 image, network none, no mounts, exact Git head, serial arms.",
        "controls": results,
    }
    local._save(output / "receipt.json", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets-parquet", type=Path, required=True)
    parser.add_argument("--sources-parquet", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(run_controls(args.targets_parquet, args.sources_parquet, args.output), indent=2)
    )


if __name__ == "__main__":
    main()
