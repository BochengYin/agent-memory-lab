"""Evo v2 plus the Astropy-7336 scoped legacy pytest outcome adapter."""

from dataclasses import replace
import json
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from tarfile import TarError

from . import clbench_checks as local
from . import evoagentbench_astropy_legacy as legacy_pytest
from . import evoagentbench_checks as controls
from . import evoagentbench_runtime as foundation
from . import evoagentbench_runtime_v2 as prior


V2_SOURCE_SHA256 = "ff333b94d45cb0fd216ac47c75f9c58ccd39346a8f68741869a162a42504d035"
PROVENANCE = "preflight/operator-qualifications-012/astropy__astropy-7336"
INPUT_PINS = {
    "qualification.json": "b75417474da3ff0d48b4e65bd811fee45215fd0211350d1b514bf9dbb0fcc557",
    "independent-closure-001.json": "fca9cd68ecef2bb4518472173f881a7a2ce791afcebc72ccc5ec20cfac78f7a8",
    "stock-activation-diagnosis-001/diagnosis-sanitized-001.json":
        "cd3e428f0d6bb84643d5853e98d1cc400aa9fd2bfe47bc28ba50e4478e5a9114",
    "stock-activation-diagnosis-001/scope-disclosure-001.json":
        "48499342fd2fc0627537eeeef7bb391276b344fff4fab6c4a4136ae56e0b2dd1",
    "stock-activation-diagnosis-001/independent-closure-001.json":
        "670dfe73680e415a8bcb672467453d1621dd846ce1cb298aca26381664c0c863",
}


def _verify_scoped_stock(case, container, patch):
    from swebench.harness.constants import END_TEST_OUTPUT, START_TEST_OUTPUT
    from swebench.harness.grading import get_eval_report, get_logs_eval

    execution = local._docker(
        "exec", "-i", "-w", local.WORKDIR, container.name,
        "/bin/bash", "-lc", "exec /bin/bash -s 2>&1", data=case.eval_script.encode(), timeout=controls.EVAL_TIMEOUT,
    )
    raw = execution.stdout or b""
    result = {"official_shell_exit": execution.returncode, "official_log_sha256": foundation._sha(raw)}
    if len(raw) > legacy_pytest.MAX_LOG_BYTES:
        return {**result, "official_parser_completed": False, "target": None, "regression": None,
                "reason": "evo_scoped_log_too_large"}
    text = raw.decode("utf-8", errors="replace")
    with TemporaryDirectory(prefix="aml-evo-evaluator-only-") as directory:
        log = Path(directory) / "official.log"
        log.write_text(text, encoding="utf-8")
        stock, parsed = get_logs_eval(case.test_spec, str(log))
        official = get_eval_report(
            case.test_spec, {"instance_id": case.instance_id, "model_patch": patch.decode("utf-8", errors="replace")},
            str(log), include_tests_status=False,
        )[case.instance_id]
    exact, metadata = legacy_pytest.recover_exact_suffixes(
        text, [*case.test_spec.FAIL_TO_PASS, *case.test_spec.PASS_TO_PASS], stock,
        stock_parsed=parsed and execution.returncode == 0,
        start_marker=START_TEST_OUTPUT, end_marker=END_TEST_OUTPUT,
    )
    result.update(official_parser_completed=parsed, official_resolved=official["resolved"] if parsed else None,
                  scoped_legacy_parser_counts=metadata)
    for key, selectors in (("target", case.test_spec.FAIL_TO_PASS), ("regression", case.test_spec.PASS_TO_PASS)):
        score, counts = controls._partition_score(exact, selectors)
        result[key] = score
        result[f"{key}_counts"] = counts
        result[f"{key}_selectors_sha256"] = foundation._sha(json.dumps(selectors).encode())
    return result


class Runtime(prior.Runtime):
    @classmethod
    def load(cls, root: Path):
        foundation._pinned_file(Path(prior.__file__), V2_SOURCE_SHA256)
        stock = prior.Runtime.load(root)
        task = legacy_pytest.TASK_ID
        case = stock._cases[task]
        legacy_pytest.require_scope(case)
        for path, digest in INPUT_PINS.items():
            foundation._pinned_file(root / PROVENANCE / path, digest)
        scope = {"schema": "personal-memory/evo-astropy-legacy-pytest/v1", "instance_id": task,
                 "stock_evaluator_spec_sha256": legacy_pytest.STOCK_BINDING_SHA256,
                 "official_exec_script_sha256": legacy_pytest.STOCK_EVAL_SHA256,
                 "stock_parser_source_sha256": legacy_pytest.STOCK_PARSER_SHA256,
                 "adapter_source_sha256": foundation._sha(Path(legacy_pytest.__file__).read_bytes()),
                 "scoped_runtime_source_sha256": foundation._sha(Path(__file__).read_bytes()),
                 "prior_evidence_sha256_by_relative_path": INPUT_PINS}
        binding = {**case.metadata, "evaluator_scoped_parser": scope}
        cases = {**stock._cases, task: replace(case, metadata=binding,
                                                evaluator_spec_sha256=foundation._payload_sha(binding))}
        return cls(stock._public, cases, stock._fixture)

    def evaluate(self, task_id, candidate, output, *, reference=False):
        if task_id != legacy_pytest.TASK_ID:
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
                  "evaluator_scoped_parser": case.metadata["evaluator_scoped_parser"],
                  "image_id": None, "target": None, "regression": None}
        try:
            with foundation._container(case, output / "container-request.json", audit) as (item, image_id):
                result["image_id"] = image_id
                patch = case.reference_patch if reference else b""
                if candidate is not None:
                    result["candidate_tree_sha256"] = self.tree_sha256(candidate)
                    protected = set(case.protected_paths) | foundation._unexported_paths(item, case)
                    patch, ignored = local._candidate_patch(item, candidate, protected)
                    result["ignored_protected_file_count"] = ignored
                local._apply(item, patch, "evo_patch_apply_failed")
                result["patch_sha256"] = foundation._sha(patch)
                result.update(_verify_scoped_stock(case, item, patch))
                if result["official_shell_exit"] != 0:
                    result.update(target=None, regression=None, reason="evo_official_script_exit_unverified")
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
