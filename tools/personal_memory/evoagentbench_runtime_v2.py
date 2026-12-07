"""Evo SWE runtime with a loopback fixture for separately qualified Requests cases."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import tarfile

from . import clbench_checks as local
from . import evoagentbench_checks as controls
from . import evoagentbench_httpbin as httpbin
from . import evoagentbench_runtime as legacy


LEGACY_RUNTIME_SHA256 = "faeb63d8c739e647d3c767ebe276a8a3839e839303c40c9ddd013c3115b2cbe3"


def _verify_with_httpbin(case, container, patch):
    from swebench.harness.grading import get_eval_report, get_logs_eval

    execution = local._docker(
        "exec", "-i", "-w", local.WORKDIR, "-e", "HTTPBIN_URL=" + httpbin.URL, container.name,
        "/bin/bash", "-lc", "exec /bin/bash -s 2>&1", data=case.eval_script.encode(), timeout=controls.EVAL_TIMEOUT,
    )
    raw = execution.stdout or b""
    with TemporaryDirectory(prefix="aml-evo-evaluator-only-") as directory:
        log = Path(directory) / "official.log"
        log.write_text(raw.decode("utf-8", errors="replace"), encoding="utf-8")
        statuses, parsed = get_logs_eval(case.test_spec, str(log))
        report = get_eval_report(
            case.test_spec, {"instance_id": case.instance_id, "model_patch": patch.decode("utf-8", errors="replace")},
            str(log), include_tests_status=True,
        )[case.instance_id]
    result = {"official_shell_exit": execution.returncode, "official_log_sha256": legacy._sha(raw),
              "official_parser_completed": parsed, "official_resolved": report["resolved"] if parsed else None}
    for key, selectors in (("target", case.test_spec.FAIL_TO_PASS), ("regression", case.test_spec.PASS_TO_PASS)):
        score, counts = controls._partition_score(statuses if parsed else {}, selectors)
        result[key] = score
        result[f"{key}_counts"] = counts
        result[f"{key}_selectors_sha256"] = legacy._sha(json.dumps(selectors).encode())
    return result


class Runtime(legacy.Runtime):
    """Stage the same public checkouts and bind all receipts to the selected runtime."""

    def __init__(self, public, cases, fixture):
        super().__init__(public, cases)
        self._fixture = fixture

    @classmethod
    def load(cls, root: Path):
        legacy._pinned_file(Path(legacy.__file__), LEGACY_RUNTIME_SHA256)
        fixture = httpbin.HttpbinFixture.load(root)
        public, cases = legacy._load(root)
        version = legacy._sha(Path(__file__).read_bytes())
        rebound = {}
        for task_id, case in cases.items():
            binding = {**case.metadata, "schema": "personal-memory/evo-swe-evaluator-binding/v2",
                "runtime_entrypoint_sha256": version,
                "prior_evaluator_spec_sha256": case.evaluator_spec_sha256}
            if task_id in httpbin.CASES:
                binding["evaluator_fixture"] = fixture.binding(task_id, case.base_commit, binding["executed_eval_sha256"])
            rebound[task_id] = replace(case, metadata=binding, evaluator_spec_sha256=legacy._payload_sha(binding))
        return cls(public, rebound, fixture)

    def evaluate(self, task_id, candidate, output, *, reference=False):
        if task_id not in httpbin.CASES:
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
                  "evaluator_fixture": case.metadata["evaluator_fixture"],
                  "image_id": None, "target": None, "regression": None}
        try:
            with legacy._container(case, output / "container-request.json", audit) as (item, image_id):
                result["image_id"] = image_id
                result["evaluator_fixture_public_base_sha256"] = self._fixture.verify_public_base(item, task_id)
                result["evaluator_fixture_readiness"] = self._fixture.start(item)
                patch = case.reference_patch if reference else b""
                if candidate is not None:
                    result["candidate_tree_sha256"] = self.tree_sha256(candidate)
                    protected = set(case.protected_paths) | legacy._unexported_paths(item, case)
                    patch, ignored = local._candidate_patch(item, candidate, protected)
                    result["ignored_protected_file_count"] = ignored
                local._apply(item, patch, "evo_patch_apply_failed")
                result["patch_sha256"] = legacy._sha(patch)
                result.update(_verify_with_httpbin(case, item, patch))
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
        result["owned_absence_verified"] = cleanup["absent"] is True
        result["owned_evaluator_cleanup"] = [cleanup]
        if not cleanup["absent"]:
            result.update(target=None, regression=None)
            result.setdefault("reason", "evo_evaluator_cleanup_unverified")
        local._save(output / "receipt.json", result)
        return result
