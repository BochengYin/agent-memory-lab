"""Admission for the independently pinned dependency-ready probe solver image."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re

from agent_memory_lab.execution.container_image_admission import (
    ContainerDependencyVersion, ContainerImageAdmissionRequest,
    TrustedContainerImageAdmission, inspect_and_admit_container_image,
)
from tools.production_runtime_image.admission import build_production_image_admission_requests

DEFAULT_PROBE_SOLVER_LOCK = (Path(__file__).resolve().parents[3]
                           / "tools/memory_probe_solver_image/solver-image.lock.json")


def probe_solver_admission_request(lock_path: Path = DEFAULT_PROBE_SOLVER_LOCK) -> ContainerImageAdmissionRequest:
    lock = json.loads(lock_path.read_bytes())
    if lock.get("schema_version") != "memory-probe-v2.solver-image-lock/v1":
        raise ValueError("unsupported probe solver lock schema")
    parent, _ = build_production_image_admission_requests()
    if lock.get("parent_image_content_id") != parent.image_reference.split("@", 1)[1]:
        raise ValueError("probe solver parent differs from frozen agent runtime")
    image_id = lock.get("image_content_id")
    if not isinstance(image_id, str) or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None:
        raise ValueError("probe solver image must be content pinned")
    reference = f"agent-memory-lab-memory-probe-solver@{image_id}"
    if lock.get("image_reference") != reference or lock.get("platform") != parent.expected_platform:
        raise ValueError("probe solver identity differs from its lock")
    dependencies = tuple(ContainerDependencyVersion(**row) for row in lock["dependency_versions"])
    names = {re.sub(r"[-_.]+", "-", d.name).lower() for d in dependencies}
    if names & {"sympy", "sphinx", "pandas"}:
        raise ValueError("probe solver must import project code from the candidate")
    if not {"pytest", "mpmath", "jinja2", "docutils"}.issubset(names):
        raise ValueError("probe solver lacks required public testing dependencies")
    if lock.get("derivative_kind") == "pandas-offline-native-overlay":
        from tools.memory_probe_pandas_solver_image.build import EVALUATOR, PARENT, REVISION
        from tools.memory_probe_pandas_solver_image.extract_runtime import DEPENDENCIES

        if (lock.get("parent_solver_image_content_id") != PARENT
                or lock.get("pandas_native_evaluator_image_content_id") != EVALUATOR
                or lock.get("pandas_native_upstream_revision") != REVISION
                or lock.get("pandas_native_module_count") != 44):
            raise ValueError("Pandas native runtime provenance differs from frozen evaluator")
        observed = {d.name.lower(): d.version for d in dependencies}
        if any(observed.get(name) != version for name, version in DEPENDENCIES.items()):
            raise ValueError("Pandas solver lacks exact offline runtime dependencies")
        if re.fullmatch(r"[a-f0-9]{64}", lock.get("pandas_extracted_files_sha256", "")) is None:
            raise ValueError("Pandas native runtime requires its extraction evidence hash")
    return replace(parent, image_reference=reference, expected_dependency_versions=dependencies)


def admit_probe_solver_image(client_root: Path, *, lock_path: Path = DEFAULT_PROBE_SOLVER_LOCK) -> TrustedContainerImageAdmission:
    """Freshly verify dependencies, unchanged CLIs and tools; return exact admission."""
    return inspect_and_admit_container_image(probe_solver_admission_request(lock_path),
                                            docker_client_root=client_root)
