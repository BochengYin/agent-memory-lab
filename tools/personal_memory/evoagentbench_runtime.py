"""Provider-free execution for the frozen EvoAgentBench SWE intake."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
from importlib import import_module, metadata
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from typing import Any, Iterator
from uuid import uuid4

from . import clbench_checks as local
from . import evoagentbench_checks as controls

INTAKE_SHA256 = "9f95ae456c5b247c87e82705ae60e4e693ef2a5e36766fa4af41fa643315d5ae"
PROJECTION_SHA256 = "87e3b2875599f90bf20114996659b8896c9c617018d36dc230c28ee0f91f5b44"
REGISTRY_SHA256 = "967e947a2fbc5b67c1edf766a55f199f384f5cb6848ca912ac567527c9b31137"
PUBLIC_FIELDS = {"problem_statement", "base_commit", "image_name"}
MAX_EXPECTED = {"FAIL_TO_PASS": 128, "PASS_TO_PASS": 1024}
MAX_SELECTOR_BYTES = 512
MAX_SCRIPT_BYTES = 65536
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
SWE_MODULES = (
    "swebench.harness.constants", "swebench.harness.constants.python",
    "swebench.harness.grading", "swebench.harness.log_parsers", "swebench.harness.log_parsers.python",
    "swebench.harness.test_spec.python", "swebench.harness.test_spec.test_spec", "swebench.harness.utils",
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _payload_sha(value: Any) -> str:
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def _pinned_file(path: Path, digest: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected an ordinary Evo intake file")
    raw = path.read_bytes()
    if _sha(raw) != digest:
        raise ValueError("Evo intake input changed")
    return raw


def _official_code_pins() -> dict[str, str]:
    if metadata.version("swebench") != controls.EVALUATOR_VERSION:
        raise ValueError("expected SWE-bench 3.0.0")
    return {name: _sha(Path(import_module(name).__file__).read_bytes()) for name in SWE_MODULES}


def _rows(raw: bytes, columns: list[str], wanted: set[str]) -> dict[str, dict]:
    import pyarrow.parquet as pq

    dataset = pq.ParquetFile(io.BytesIO(raw))
    table = dataset.read(columns=columns, use_threads=False)
    dataset.close()
    rows = [row for row in table.to_pylist() if row["instance_id"] in wanted]
    parsed = {row["instance_id"]: row for row in rows}
    if len(rows) != len(wanted) or parsed.keys() != wanted:
        raise ValueError("Evo evaluator rows do not match the projection")
    return parsed


def _safe_repo_path(path: str) -> PurePosixPath:
    normalized = PurePosixPath(path)
    if (normalized.is_absolute() or not normalized.parts or normalized.as_posix() != path
            or any(part in ("..", ".git") for part in normalized.parts)):
        raise ValueError("unsafe Evo repository path")
    return normalized


def _protected_paths(test_patch: str, spec: Any) -> frozenset[str]:
    # Some official test patches also own a documentation or fixture path.
    paths = set()
    for header in re.findall(r"^diff --git ([^\r\n]+)$", test_patch, re.MULTILINE):
        match = re.fullmatch(r"a/(\S+) b/(\S+)", header)
        if not match:
            raise ValueError("unexpected Evo official test patch header")
        paths.update(_safe_repo_path(path).as_posix() for path in match.groups())
    if not paths:
        raise ValueError("official test patch has no protected paths")
    paths.update(_safe_repo_path(test.split("::", 1)[0]).as_posix()
                 for test in spec.FAIL_TO_PASS + spec.PASS_TO_PASS if "::" in test)
    return frozenset(paths)


@dataclass(frozen=True)
class _Case:
    instance_id: str
    repository: str
    base_commit: str
    platform_image: str
    platform_digest: str
    evaluator_spec_sha256: str
    metadata: dict = field(repr=False)
    test_spec: Any = field(repr=False)
    eval_script: str = field(repr=False)
    protected_paths: frozenset[str] = field(repr=False)
    reference_patch: bytes = field(repr=False)


def _compile(row: dict, enriched: dict, declared: dict, image: dict,
             code_pins: dict, implementation_pins: dict) -> _Case:
    from swebench.harness.constants import MAP_REPO_VERSION_TO_SPECS
    from swebench.harness.log_parsers import MAP_REPO_TO_PARSER, get_eval_type
    from swebench.harness.test_spec.python import make_eval_script_list_py
    from swebench.harness.test_spec.test_spec import TestSpec

    task, repo, base = row["instance_id"], row["repo"], row["base_commit"]
    options = MAP_REPO_VERSION_TO_SPECS[repo][row["version"]]
    selectors = {}
    for key, suffix in (("FAIL_TO_PASS", "target"), ("PASS_TO_PASS", "regression")):
        items = controls._selectors(row, key)
        if (items != controls._selectors(enriched, key) or len(items) > MAX_EXPECTED[key]
                or len(items) != declared[f"declared_{suffix}_nodes"]
                or any(len(node.encode()) > MAX_SELECTOR_BYTES or "\n" in node for node in items)):
            raise ValueError("unexpected Evo test partition")
        selectors[key] = items
    if not selectors["FAIL_TO_PASS"]:
        raise ValueError("missing official Evo target partition")
    eval_list = make_eval_script_list_py(row, options, "testbed", local.WORKDIR, base, row["test_patch"])
    spec = TestSpec(instance_id=task, repo=repo, version=row["version"], arch="x86_64", language="py",
                    repo_script_list=[], env_script_list=[], eval_script_list=eval_list,
                    docker_specs=options.get("docker_specs", {}), namespace="swebench", **selectors)
    script, replacements = controls._adapt_activation(spec.eval_script)
    enriched_script = enriched["eval_script"].encode()
    if (len(script.encode()) > MAX_SCRIPT_BYTES or len(enriched_script) > MAX_SCRIPT_BYTES
            or declared["evaluation_script_sha256"] != _sha(enriched_script)
            or declared["log_parser"] != enriched["log_parser"]
            or declared["evaluation_type"] != enriched["eval_type"]):
        raise ValueError("Enriched official Evo evaluator differs from its intake")

    protected = _protected_paths(row["test_patch"], spec)
    capabilities = {
        "schema": "personal-memory/evo-swe-evaluator-binding/v1", "instance_id": task,
        "repository": repo, "base_commit": base, "platform_image": image["immutable_image_name"],
        "swebench_version": controls.EVALUATOR_VERSION, "swebench_source_sha256": code_pins,
        "local_implementation_sha256": implementation_pins,
        "upstream_eval_sha256": _sha(spec.eval_script.encode()), "executed_eval_sha256": _sha(script.encode()),
        "activation_line_replacements": replacements,
        "parser": MAP_REPO_TO_PARSER[repo].__name__, "eval_type": get_eval_type(spec).value,
        "enriched_eval_sha256": _sha(enriched_script), "enriched_parser": enriched["log_parser"],
        "target_selectors_sha256": _payload_sha(selectors["FAIL_TO_PASS"]),
        "regression_selectors_sha256": _payload_sha(selectors["PASS_TO_PASS"]),
        "target_count": len(selectors["FAIL_TO_PASS"]), "regression_count": len(selectors["PASS_TO_PASS"]),
        "evaluator_owned_paths_sha256": _payload_sha(sorted(protected)),
        "test_patch_sha256": _sha(row["test_patch"].encode()), "reference_patch_sha256": _sha(row["patch"].encode()),
    }
    return _Case(task, repo, base, image["immutable_image_name"], image["platform_manifest_digest"],
                 _payload_sha(capabilities), capabilities, spec, script, protected, row["patch"].encode())


def _load(root: Path) -> tuple[dict[str, dict], dict[str, _Case]]:
    preflight = root / "preflight"
    intake = preflight / "intake-003"
    receipt = json.loads(_pinned_file(intake / "receipt.json", INTAKE_SHA256))
    if receipt["projection_files"]["solver-input-projection.json"] != PROJECTION_SHA256:
        raise ValueError("unexpected Evo solver projection binding")
    public = json.loads(_pinned_file(intake / "solver-input-projection.json", PROJECTION_SHA256))["tasks"]
    available = json.loads(_pinned_file(intake / "evaluator-availability.json",
                             receipt["projection_files"]["evaluator-availability.json"]))["test_specs"]
    registry = json.loads(_pinned_file(preflight / "image-pins-001/image-pins.json", REGISTRY_SHA256))
    images = {row["instance_id"]: row for row in registry["rows"]}
    if (len(public) != 128 or len(images) != len(registry["rows"])
            or public.keys() != available.keys() or public.keys() != images.keys()
            or registry["projection_sha256"] != PROJECTION_SHA256 or registry["dispatch_allowed"] is not False):
        raise ValueError("Evo public, evaluator and registry scope mismatch")
    directory = root / "evaluator-inputs"
    common = ["instance_id", "repo", "version", "base_commit", "test_patch", "patch", *MAX_EXPECTED]
    rows = _rows(_pinned_file(directory / "verified-evo-runner.parquet", controls.RUNNER_SHA256), common, set(public))
    enriched = _rows(_pinned_file(directory / "verified-enriched.parquet", controls.ENRICHED_SHA256),
                     [*common, "image", "eval_script", "log_parser", "eval_type"], set(public))
    code_pins = _official_code_pins()
    implementation_pins = {
        Path(file).name: _sha(Path(file).read_bytes())
        for file in (__file__, local.__file__, controls.__file__)
    }
    cases = {}
    for task, visible in public.items():
        row, other, declared, image = rows[task], enriched[task], available[task], images[task]
        tag, base = visible["image_name"], visible["base_commit"]
        if (set(visible) != PUBLIC_FIELDS or not visible["problem_statement"].strip()
                or not local.COMMIT.fullmatch(base) or row["base_commit"] != base
                or any(row[key] != other[key] for key in common if key not in MAX_EXPECTED)
                or not tag.startswith("swebench/sweb.eval.x86_64.") or not tag.endswith(":latest")
                or not tag == other["image"] == declared["image_name"] == image["image_name"]
                or declared["repository"] != row["repo"] or image["status"] != "pinned"
                or image["platform"] != "linux/amd64" or not local.IMAGE_ID.fullmatch(image["platform_manifest_digest"])
                or image["immutable_image_name"] != "docker.io/" + tag.removesuffix(":latest")
                + "@" + image["platform_manifest_digest"]):
            raise ValueError("Evo sealed row binding mismatch")
        cases[task] = _compile(row, other, declared, image, code_pins, implementation_pins)
    return public, cases


def _inspect_image(case: _Case) -> str | None:
    inspected = local._docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}} {{.Id}}", case.platform_image)
    if inspected.returncode:
        return None
    values = inspected.stdout.decode("ascii").split()
    if len(values) != 2 or values[0] != "linux/amd64" or not local.IMAGE_ID.fullmatch(values[1]):
        raise local.CLBenchEvaluationError("evo_cached_image_platform_unverified")
    return values[1]


@contextmanager
def _container(case: _Case, request: Path, cleanup: Path) -> Iterator[tuple[local._Container, str]]:
    image_id = _inspect_image(case)
    if image_id is None:
        raise local.CLBenchEvaluationError("evo_pinned_image_not_provisioned")
    item = local._Container(name="aml-evo-" + uuid4().hex)
    local._save(request, {"instance_id": case.instance_id, "base_commit": case.base_commit, "image_id": image_id,
                           "platform_image": case.platform_image, "evaluator_spec_sha256": case.evaluator_spec_sha256,
                           "name": item.name, "token": item.token, "network": "none"})
    try:
        local._require(local._docker(
            "create", "--pull=never", "--platform=linux/amd64", "--network=none", "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true", "--pids-limit", "256", "--name", item.name,
            "--label", f"{local.OWNER_LABEL}={item.token}", "-w", local.WORKDIR,
            "--entrypoint", "/bin/sleep", image_id, "7200",
        ), "evo_create_failed")
        local._require(local._docker("start", item.name), "evo_start_failed")
        git = ("git", "-c", f"safe.directory={local.WORKDIR}")
        local._require(item.execute(*git, "checkout", "--detach", "--force", case.base_commit), "evo_checkout_failed")
        head = local._require(item.execute(*git, "rev-parse", "HEAD"), "evo_head_missing")
        if head.decode("ascii").strip() != case.base_commit:
            raise local.CLBenchEvaluationError("evo_head_mismatch")
        local._require(item.execute(*git, "clean", "-fd"), "evo_clean_failed")
        yield item, image_id
    finally:
        try:
            closed = item.cleanup()
        except (local.CLBenchEvaluationError, OSError, subprocess.TimeoutExpired):
            closed = {"name": item.name, "absent": False, "reason": "cleanup_unverified"}
        local._save(cleanup, closed)


def _archive(item: local._Container, case: _Case) -> bytes:
    data = local._require(item.execute("git", "-c", f"safe.directory={local.WORKDIR}",
                          "archive", "--format=tar", case.base_commit), "evo_base_archive_failed")
    if len(data) > MAX_ARCHIVE_BYTES:
        raise local.CLBenchEvaluationError("evo_public_archive_too_large")
    return data


def _archive_members(source: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = source.getmembers()
    for member in members:
        _safe_repo_path(member.name)
    return members


def _unexported_paths(item: local._Container, case: _Case) -> set[str]:
    with tarfile.open(fileobj=io.BytesIO(_archive(item, case)), mode="r:") as source:
        exported = {member.name for member in _archive_members(source) if not member.isdir()}
    names = local._require(item.execute("git", "-c", f"safe.directory={local.WORKDIR}",
                          "ls-tree", "-r", "-z", "--name-only", case.base_commit), "evo_track_list_failed")
    return {name.decode("utf-8") for name in names.split(b"\0") if name} - exported


class Runtime:
    """Host-only bridge. Loading and all public accessors make no external calls."""

    def __init__(self, public: dict[str, dict], cases: dict[str, _Case]):
        self._public = public
        self._cases = cases

    @classmethod
    def load(cls, root: Path) -> Runtime:
        return cls(*_load(root))

    def task_ids(self) -> tuple[str, ...]:
        return tuple(self._public)

    def public_input(self, task_id: str) -> dict:
        return {"instance_id": task_id, **self._public[task_id]}

    def binding(self, task_id: str) -> dict:
        case = self._cases[task_id]
        return {"evaluator_spec_sha256": case.evaluator_spec_sha256, **deepcopy(case.metadata)}

    @staticmethod
    def tree_sha256(path: Path) -> str:
        return local.tree_sha256(path)

    def verify_cached(self, task_id: str) -> str | None:
        return _inspect_image(self._cases[task_id])

    def pull(self, task_id: str, audit: Path, *, timeout: int = 1800) -> str:
        """Fetch a single public digest through the local daemon, without Docker credentials."""
        case = self._cases[task_id]
        if audit.exists() or audit.is_symlink() or not 30 <= timeout <= 3600:
            raise ValueError("expected an exclusive bounded Evo pull audit")
        cached = _inspect_image(case)
        code = None
        if cached is None:
            socket = local._require(local._docker(
                "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}',
            ), "evo_local_docker_endpoint_unavailable").decode("ascii").strip()
            if not socket.startswith("unix://"):
                raise ValueError("Evo image provisioning requires a local Docker daemon")
            with TemporaryDirectory(prefix="aml-evo-public-pull-") as config:
                # An explicit empty Hub entry prevents Docker's default credential-store discovery.
                local._save(Path(config) / "config.json", {"auths": {"https://index.docker.io/v1/": {}}})
                try:
                    code = local._docker("--config", config, "--host", socket, "pull", "--platform=linux/amd64",
                                         case.platform_image, timeout=timeout, quiet=True).returncode
                except subprocess.TimeoutExpired:
                    code = "timeout"
        image = cached or (_inspect_image(case) if code == 0 else None)
        local._save(audit, {"instance_id": task_id, "platform_image": case.platform_image, "image_id": image,
                           "cached_before": cached is not None, "pull_exit": code, "provider_called": False})
        if image is None:
            raise local.CLBenchEvaluationError("evo_pinned_image_provision_failed")
        return image

    def checkout(self, task_id: str, dest: Path, audit: Path) -> str:
        case = self._cases[task_id]
        if dest.exists() or dest.is_symlink() or audit.exists() or audit.is_symlink():
            raise ValueError("Evo checkout workspace and audit must be exclusive")
        with _container(case, audit.with_name(audit.stem + "-request.json"), audit) as (item, _):
            archive = _archive(item, case)
            dest.mkdir(parents=True, mode=0o700)
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
                source.extractall(dest, members=_archive_members(source), filter="data")
        if json.loads(audit.read_text())["absent"] is not True:
            raise local.CLBenchEvaluationError("evo_checkout_cleanup_unverified")
        return self.tree_sha256(dest)

    def evaluate(self, task_id: str, candidate: Path | None, output: Path, *, reference: bool = False) -> dict:
        case = self._cases[task_id]
        if reference and candidate is not None:
            raise ValueError("candidate and reference modes are mutually exclusive")
        output.mkdir(parents=True, exist_ok=False, mode=0o700)
        audit = output / "container-cleanup.json"
        result = {"schema": "personal-memory/evo-swe-evaluator-receipt/v1", "instance_id": task_id,
                  "mode": "reference" if reference else "candidate" if candidate is not None else "base",
                  "provider_called": False, "evaluator_spec_sha256": case.evaluator_spec_sha256,
                  "platform_image": case.platform_image, "base_commit": case.base_commit,
                  "image_id": None, "target": None, "regression": None}
        try:
            with _container(case, output / "container-request.json", audit) as (item, image_id):
                result["image_id"] = image_id
                patch = case.reference_patch if reference else b""
                if candidate is not None:
                    result["candidate_tree_sha256"] = self.tree_sha256(candidate)
                    protected = set(case.protected_paths) | _unexported_paths(item, case)
                    patch, ignored = local._candidate_patch(item, candidate, protected)
                    result["ignored_protected_file_count"] = ignored
                local._apply(item, patch, "evo_patch_apply_failed")
                result["patch_sha256"] = _sha(patch)
                result.update(controls._verify(case, item, patch))
                if result["official_shell_exit"] != 0:
                    result.update(target=None, regression=None, reason="evo_official_script_exit_unverified")
                if candidate is not None and self.tree_sha256(candidate) != result["candidate_tree_sha256"]:
                    result.update(target=None, regression=None, reason="evo_candidate_tree_changed")
        except local.CLBenchEvaluationError as exc:
            result.update(target=None, regression=None, reason=str(exc))
        except subprocess.TimeoutExpired:
            result.update(target=None, regression=None, reason="evo_evaluation_timeout")
        except (OSError, ValueError, tarfile.TarError):
            result.update(target=None, regression=None, reason="evo_evaluation_input_or_evidence_unavailable")
        cleanup = json.loads(audit.read_text()) if audit.is_file() else {"absent": False}
        absent = cleanup["absent"] is True
        result["owned_absence_verified"] = absent
        result["owned_evaluator_cleanup"] = [cleanup]
        if not absent:
            result.update(target=None, regression=None)
            result.setdefault("reason", "evo_evaluator_cleanup_unverified")
        local._save(output / "receipt.json", result)
        return result

    def qualify(self, task_id: str, output: Path) -> dict:
        """Check the exact stage and base/reference test outcomes with no provider."""
        output.mkdir(parents=True, mode=0o700, exist_ok=False)
        case = self._cases[task_id]
        local._save(output / "binding.json", self.binding(task_id))
        with TemporaryDirectory(prefix="aml-evo-checkout-control-") as directory:
            tree = self.checkout(task_id, Path(directory) / "public", output / "checkout.json")
        base = self.evaluate(task_id, None, output / "base")
        if base["owned_absence_verified"]:
            repaired = self.evaluate(task_id, None, output / "reference", reference=True)
            reference_sha = _sha((output / "reference/receipt.json").read_bytes())
        else:
            repaired = {"image_id": None, "target": None, "regression": None, "owned_absence_verified": False}
            reference_sha = None
        checkout_request = json.loads((output / "checkout-request.json").read_text())
        same_image = checkout_request["image_id"] == base["image_id"] == repaired["image_id"]
        absent = base["owned_absence_verified"] and repaired["owned_absence_verified"]
        verified = same_image and absent and base["target"] is False and repaired["target"] is True
        receipt = {"schema": "personal-memory/evo-swe-controls/v1", "instance_id": task_id,
                   "base_commit": case.base_commit, "image_id": checkout_request["image_id"],
                   "platform_image": case.platform_image, "evaluator_spec_sha256": case.evaluator_spec_sha256,
                   "base_tree_sha256": tree, "base_target": base["target"], "base_regression": base["regression"],
                   "reference_target": repaired["target"], "reference_regression": repaired["regression"],
                   "isolated_controls": True, "owned_controls_absent": absent, "control_pass": verified,
                   "provider_called": False, "same_image_verified": same_image,
                   "base_receipt_sha256": _sha((output / "base/receipt.json").read_bytes()),
                   "reference_receipt_sha256": reference_sha,
                   "checkout_sha256": _sha((output / "checkout.json").read_bytes())}
        local._save(output / "receipt.json", receipt)
        return receipt
