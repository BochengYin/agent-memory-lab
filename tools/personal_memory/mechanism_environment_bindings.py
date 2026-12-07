"""A new epoch's common Python environment and trusted public validation journal.

The prior four-cell runner, role prompts, card and formal scoring adapter remain
unchanged on disk.  Only this epoch adds the same operational equipment to all
four cells.  No model call occurs when this module is imported.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

from tools.memory_rule_search import repo_matrix, repo_matrix_solvers, repo_pair
from tools.memory_rule_search import repo_failure_diagnostics_full as full_diagnostics
from tools.memory_rule_search.native_eval import _sha
from tools.memory_rule_search.repo_eval import ROOT, TEST_SECONDS, _permission_options

from . import full_validation_projection
from . import mechanism_native, mechanism_native_verify
from .mechanism_protocol_bindings import ProtocolBindings, _bound
from .validation_evidence_v2 import ValidationSession


SCHEMA = "personal-memory/environment-protocol-binding/v1"
FORMAL_ADAPTER_SHA256 = "e6a29f82b493f20f98d4d4c88e62bcaf0bc2c1fdb65830eb89faf6cc4ea3af07"


def _local_record(path):
    """Read this epoch's complete, bounded local records without old summary caps."""
    path = Path(path).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("ordinary local evidence required")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 64 * 1024 * 1024:
        raise ValueError("unsafe or over-budget local evidence")
    raw = path.read_bytes()
    return json.loads(raw), _sha(raw)


def _read_manifest(path):
    path = Path(path).absolute()
    if path.is_symlink():
        raise ValueError("ordinary environment manifest required")
    value = json.loads(path.read_text())
    if value.get("schema") != "personal-memory/xarray-solver-environment/v1":
        raise ValueError("unknown pinned solver environment")
    return value


def verify_environment(value):
    """Check public runtime file pins, without importing task or library code."""
    pins = {**value["file_pins"], **value.get("check_sandbox_prefix_absolute_file_pins", {})}
    for path, expected in pins.items():
        if _sha(Path(path).read_bytes()) != expected:
            raise ValueError("pinned Python runtime or public dependency changed")
    capsule = Path(value["capsule_path"])
    expected_files = {Path(path) for path in value["file_pins"] if Path(path).is_relative_to(capsule)}
    actual_files = {path for path in capsule.rglob("*") if path.is_file()}
    if actual_files != expected_files or any(path.is_symlink() for path in capsule.rglob("*")):
        raise ValueError("public dependency capsule inventory changed")
    return True


def operational_instructions(environment):
    python = environment["python_path"]
    return (
        "A configured Python environment is available for real repository checks. "
        f"Use the absolute interpreter {python}; NumPy, pandas and pytest are available. "
        "Do not replace the library with stubs or install dependencies.\n"
        "Verification evidence is recorded by a local public-code checker. Put your check "
        "script under .lab_validation/checks/ and use "
        f"{python} .lab_validation/client.py register CHECK_ID SCRIPT --expected 'EXPECTED BEHAVIOR' "
        "[--mode python|pytest] to freeze and immediately run it. "
        f"Use {python} .lab_validation/client.py run CHECK_ID to run the same frozen check again. "
        "Register and run a useful check before changing repository source, then rerun it "
        "after your change. The checker records complete scripts, expected behavior, actual "
        "stdout/stderr, exit status and source snapshots; its before/after labels depend on "
        "the observed source, not your own label. Checks are public development checks, not "
        "the formal evaluator. A failed assertion is evidence to inspect. If validation is "
        "unavailable, report that limitation. Do not modify the checker or its journal. "
        "The implementation and review roles have separate journals.\n"
        "These environment and recording instructions apply identically with and without "
        "memory and under both verification protocols."
    )


class EnvironmentBindings(ProtocolBindings):
    def __init__(self, protocol_text, evidence_root, *, environment_manifest, credit_root=None,
                 secret_filter=None):
        super().__init__(protocol_text, evidence_root, credit_root=credit_root,
                         secret_filter=secret_filter)
        self.environment_manifest = Path(environment_manifest).absolute()
        self.environment = _read_manifest(self.environment_manifest)

    def role_prompt(self, task, role, memory):
        prompt = super().role_prompt(task, role, memory)
        boundary = "\n\nPublic task:\n"
        if prompt.count(boundary) < 1:
            raise ValueError("public role framing changed")
        prefix, public = prompt.split(boundary, 1)
        return prefix + "\n\nCommon execution equipment:\n" + operational_instructions(
            self.environment) + boundary + public

    def _configured_run(self, arguments, *, cwd, environment=None, **kwargs):
        old = _permission_options()
        arguments = list(arguments)
        if arguments[3:3 + len(old)] != old:
            raise ValueError("native restricted permission framing changed")
        arguments[3:3 + len(old)] = self.environment["native_permission_options"]
        child_environment = dict(environment or {})
        child_environment.update(self.environment["environment_variables"])
        child_environment["PYTHONPATH"] = str(cwd) + os.pathsep + self.environment["capsule_path"]
        return repo_matrix_solvers._run(arguments, cwd=cwd, environment=child_environment, **kwargs)

    def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
        # macOS /var and /private/var aliases must bind the same sandbox root,
        # import path and validation snapshot identity.
        workspace = Path(workspace).resolve(strict=True)
        verify_environment(self.environment)
        journal_root = self.evidence_root.parent / "verification" / role
        journal_root.parent.mkdir(mode=0o700, exist_ok=True)
        prefix = [str(workspace) if value == "{workspace}" else value
                  for value in self.environment["check_sandbox_prefix"]]
        session = ValidationSession(
            workspace, journal_root, self.environment["python_path"], prefix, role,
            secret_filter=self.secret_filter, check_timeout_seconds=45,
            environment_override={**self.environment["environment_variables"],
                                  **self.environment.get("check_environment_variables", {}),
                                  "PYTHONPATH": str(workspace) + os.pathsep
                                  + self.environment["capsule_path"]},
        )
        finalized = None

        def project(raw, secret_filter):
            nonlocal finalized
            finalized = session.finalize()
            projection = full_validation_projection.project_validation(raw, secret_filter=secret_filter)
            return {**projection,
                    "truncated": not projection["observed_event_projection_complete"],
                    "limits": {"commands": None, "field_bytes": None,
                               "underlying_cli_streams_complete": False},
                    "trusted_verification": finalized,
                    "environment_manifest_sha256": _sha(self.environment_manifest.read_bytes())}

        session.start()
        try:
            role_runner = _bound(ProtocolBindings.run_role,
                                 _OWNED_RUN=self._configured_run,
                                 _validation=project,
                                 VALIDATION_SCHEMA=full_validation_projection.SCHEMA)
            terminal = role_runner(self, provider, workspace, public_task_text, role, memory_text, seconds)
            if finalized is None:
                raise ValueError("trusted verification journal failed to finalize")
            verify_environment(self.environment)
            return terminal
        finally:
            if finalized is None:
                session.finalize()
            session.cleanup_workspace()

    def _checks(self, spec, case, candidate, output):
        receipt = full_diagnostics.run_checks_with_diagnostics(
            spec.repo_id, case["task_id"], candidate, output,
            adapter_sha256=FORMAL_ADAPTER_SHA256,
            expected_candidate_sha256=repo_matrix._tree(spec, candidate),
            local_research_only=True, extension_manifest=repo_matrix.EXTENSION,
            extension_sha256=repo_matrix.EXTENSION_SHA256,
            evaluation_timeout_seconds=TEST_SECONDS, target_only_evidence=True,
            secret_filter=self.secret_filter,
        )
        score, score_sha = mechanism_native_verify._read(output / "result.json")
        if receipt["score_receipt_sha256"] != score_sha:
            raise ValueError("complete diagnostics detached from unchanged formal score")
        return score

    def audit_arm(self, parent, plan, case, arm, result, selection, question, **kwargs):
        verifier = SimpleNamespace(audit_arm=mechanism_native_verify.audit_arm, _read=_local_record)
        audit = _bound(ProtocolBindings.audit_arm,
                       VALIDATION_SCHEMA=full_validation_projection.SCHEMA,
                       mechanism_native_verify=verifier,
                       DIAGNOSTICS_SHA256=_sha(Path(full_diagnostics.__file__).read_bytes()),
                       diagnostics=SimpleNamespace(SCHEMA=full_diagnostics.SCHEMA))
        value = audit(self, parent, plan, case, arm, result, selection, question, **kwargs)
        for terminal in result["roles"]:
            role = terminal["role"]
            document, _ = _local_record(self.evidence_root / f"{role}-validation.json")
            trusted = document["trusted_verification"]
            manifest, manifest_sha = _local_record(Path(trusted["manifest_path"]))
            if manifest_sha != trusted["manifest_sha256"]:
                raise ValueError("trusted validation manifest changed")
            value["validation"][role]["trusted_verification"] = trusted
            value["validation"][role]["environment_manifest_sha256"] = _sha(
                self.environment_manifest.read_bytes())
        return value
