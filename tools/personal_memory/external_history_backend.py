"""Connect the external history controller to isolated repository evaluators."""

from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from tools.memory_rule_search.loop import digest
from tools.memory_rule_search.native_eval import _write
from tools.memory_rule_search.repo_pair_absence import _observe_docker

from .clbench_checks import tree_sha256
from .external_codex_roles import CodexRoles
from .external_history_run import Checkout, Environment, FormalEvaluation


SCHEMA = "personal-memory/external-history-local-qualification/v1"
OWNED_NAME = re.compile(r"aml-(?:vibe|evo)-[a-f0-9]{32}\Z")
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}\Z")


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _metadata(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError("expected a regular evaluation receipt")
    raw = path.read_bytes()
    return json.loads(raw), _sha(raw)


def _image(receipt):
    image = receipt.get("image_id") or receipt.get("local_platform_config_id")
    if not IMAGE_ID.fullmatch(image or ""):
        raise ValueError("evaluation receipt lacks an immutable local image ID")
    return image


class ExternalHistoryBackend:
    """Use the approved runtime for this manifest and expose only public workspaces to Codex."""

    tree_sha256 = staticmethod(tree_sha256)

    def __init__(self, benchmark, runtime, manifest, qualifications):
        if benchmark not in ("vibemembench", "evoagentbench") or manifest["benchmark"] != benchmark:
            raise ValueError("unsupported benchmark or different manifest")
        self.benchmark = benchmark
        self.runtime = runtime
        self.rows = {row["instance_id"]: row for row in manifest["rows"]}
        self.qualifications = qualifications
        self._roles = None

    @property
    def roles(self):
        if self._roles is None:
            self._roles = CodexRoles()
        return self._roles

    def binding(self, task):
        row = self.rows[task]
        if self.benchmark == "evoagentbench":
            specification = self.runtime.binding(task)
        else:
            from . import vibemembench_runtime

            case = self.runtime.case(task)
            specification = {"instance_id": case.instance_id, "repository": case.repository,
                             "base_commit": case.base_commit, "platform_image": case.platform_image,
                             "parser": case.parser, "command_sha256": case.command_sha256,
                             "test_patch_sha256": _sha(case.test_patch),
                             "target_selectors_sha256": digest(case.target_selectors),
                             "regression_selectors_sha256": digest(case.regression_selectors),
                             "runtime_sha256": _sha(Path(vibemembench_runtime.__file__).read_bytes())}
            specification["evaluator_spec_sha256"] = digest(specification)
        if any(specification[key] != row[key] for key in ("instance_id", "repository", "base_commit")):
            raise ValueError("runtime identity differs from the frozen public task")
        return specification

    def _runtime_task(self, task):
        return task if self.benchmark == "evoagentbench" else self.runtime.case(task)

    def _check_receipt(self, task, path, mode):
        receipt, receipt_sha = _metadata(path)
        spec = self.binding(task)
        if (receipt["instance_id"] != task or receipt["mode"] != mode or receipt["provider_called"] is not False
                or receipt.get("owned_absence_verified") is not True
                or any(receipt[key] != spec[key] for key in ("platform_image", "base_commit"))
                or receipt.get("evaluator_spec_sha256", spec["evaluator_spec_sha256"]) != spec["evaluator_spec_sha256"]
                or any(receipt[key] is not None and type(receipt[key]) is not bool for key in ("target", "regression"))):
            raise ValueError("evaluated results differ from the isolated runtime binding")
        _image(receipt)
        return receipt, receipt_sha

    def _checkout(self, task, workspace, audit):
        tree = self.runtime.checkout(self._runtime_task(task), workspace, audit)
        if ((workspace / ".git").exists() or self.tree_sha256(workspace) != tree
                or _metadata(audit)[0].get("absent") is not True):
            raise ValueError("public checkout or its container closure is not verified")
        return tree

    def qualify(self, task):
        """Verify the exact base and reference test results with zero model calls."""
        output = self.qualifications / task
        output.mkdir(parents=True, mode=0o700, exist_ok=False)
        with TemporaryDirectory(prefix="external-history-control-") as temporary:
            tree = self._checkout(task, Path(temporary) / "repository", output / "checkout.json")
        self.runtime.evaluate(self._runtime_task(task), None, output / "base")
        self._check_receipt(task, output / "base/receipt.json", "base")
        self.runtime.evaluate(self._runtime_task(task), None, output / "reference", reference=True)
        return self._seal_controls(task, output, tree)

    def _seal_controls(self, task, output, tree):
        binding = self.binding(task)
        if _metadata(output / "checkout.json")[0].get("absent") is not True:
            raise ValueError("public checkout cleanup was not verified")
        receipts = [self._check_receipt(task, output / mode / "receipt.json", mode)
                    for mode in ("base", "reference")]
        names = []
        for request in ("checkout-request.json", "base/container-request.json", "reference/container-request.json"):
            entry, _ = _metadata(output / request)
            if (entry["instance_id"] != task or entry["network"] != "none"
                    or entry["base_commit"] != binding["base_commit"] or entry["platform_image"] != binding["platform_image"]
                    or not OWNED_NAME.fullmatch(entry["name"])):
                raise ValueError("evaluator resource is outside the registered isolated scope")
            names.append(entry["name"])
        if len(set(names)) != len(names):
            raise ValueError("duplicate evaluator resource identity in controls")
        absence = _observe_docker(names)
        base, reference = (receipt for receipt, _ in receipts)
        image = _image(base)
        verified = (absence["status"] == "absent" and image == _image(reference)
                    and base["target"] is False and reference["target"] is True)
        _write(output / "qualification.json", {
            "schema": SCHEMA, "instance_id": task, "binding": binding, "image_id": image,
            "base_tree_sha256": tree, "base_target": base["target"], "baseline_regression": base["regression"],
            "reference_target": reference["target"], "reference_regression": reference["regression"],
            "base_sha256": receipts[0][1], "reference_sha256": receipts[1][1],
            "checkout_sha256": _metadata(output / "checkout.json")[1], "owned_absence": absence,
            "names": names, "verified": verified, "provider_called": False,
        })
        return self.environment(task)

    def environment(self, task, expected=None):
        output = self.qualifications / task
        data, sha = _metadata(output / "qualification.json")
        binding = self.binding(task)
        if (data["schema"] != SCHEMA or data["instance_id"] != task or data["binding"] != binding
                or not data["verified"] or data["provider_called"] is not False
                or data["owned_absence"]["status"] != "absent"):
            raise ValueError("local environment is unqualified for formal dispatch")
        for mode in ("base", "reference"):
            receipt, receipt_sha = self._check_receipt(task, output / mode / "receipt.json", mode)
            if (receipt_sha != data[f"{mode}_sha256"] or _image(receipt) != data["image_id"]
                    or receipt["target"] is not data[f"{mode}_target"]):
                raise ValueError("environment control receipt was changed")
        if _metadata(output / "checkout.json")[1] != data["checkout_sha256"]:
            raise ValueError("environment checkout receipt was changed")
        result = Environment(task, binding["base_commit"], data["image_id"], binding["evaluator_spec_sha256"],
                             data["base_tree_sha256"], sha, data["base_target"], data["reference_target"], True, True)
        if expected is not None and digest(asdict(result)) != expected:
            raise ValueError("environment differs from the dispatch authorization")
        return result

    def checkout(self, environment, destination, journal):
        task = environment.instance_id
        self.environment(task, digest(asdict(environment)))
        tree = self._checkout(task, destination, journal / "checkout.json")
        metadata, _ = _metadata(journal / "checkout-request.json")
        if (metadata["base_commit"] != environment.base_commit or metadata["network"] != "none"
                or metadata["platform_image"] != self.binding(task)["platform_image"]):
            raise ValueError("unbound solver checkout resource")
        if self.benchmark == "vibemembench":
            from .vibemembench_runtime import _local_image_id

            actual_image = _local_image_id(self._runtime_task(task))
        else:
            actual_image = metadata["image_id"]
        repo = self.rows[task]["repository"]
        self.roles.set_public_context(repo, task, environment.base_commit)
        return Checkout(actual_image, environment.base_commit, tree, True, True)

    def evaluate_candidate(self, environment, workspace, journal):
        task = environment.instance_id
        self.runtime.evaluate(self._runtime_task(task), workspace, journal)
        receipt, sha = self._check_receipt(task, journal / "receipt.json", "candidate")
        return FormalEvaluation(task, _image(receipt), self.binding(task)["evaluator_spec_sha256"],
                                receipt["candidate_tree_sha256"], receipt["target"], receipt["regression"], sha,
                                receipt["provider_called"], receipt["owned_absence_verified"], receipt["mode"])

    def select(self, workspace, question, offered, model):
        return self.roles.select(workspace, question, offered, model)

    def solve(self, workspace, question, role, memory, model, seconds):
        return self.roles.solve(workspace, question, role, memory, model, seconds)

    def capture(self, workspace, question, model):
        return self.roles.capture(workspace, question, model)
