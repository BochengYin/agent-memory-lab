"""Finite public specs reject Python's bool/int equality ambiguity."""
from dataclasses import replace
import os
from pathlib import Path

import pytest

from tools.rsi_memory_study import multirepo_inventory as inventory
from tools.rsi_memory_study.multirepo_inventory import (
    REPO_SPECS, QUALIFICATION_SPEC, validate_repo_spec, verify_repo_files,
)


ALL_SPECS = (*REPO_SPECS, QUALIFICATION_SPEC)


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.repo_id)
def test_registered_bool_specs_and_public_file_pins_remain_valid(spec, monkeypatch):
    assert validate_repo_spec(spec) is spec
    archive = os.environ.get("AML_PUBLIC_METADATA_ROOT")
    if archive is None:
        paths = (spec.solver_lock_path, spec.task_environment_manifest_path)
        if any(path and path.startswith("artifacts/") and not (inventory.ROOT / path).is_file()
               for path in paths):
            pytest.skip("Historical solver metadata is unavailable. Set AML_PUBLIC_METADATA_ROOT to its archive.")
    else:
        monkeypatch.setattr(inventory, "ROOT", Path(archive).resolve())
    observed = verify_repo_files(spec)
    assert observed["repo_spec"] == spec.metadata()
    assert set(observed["public_tasks"]) == set(spec.task_ids)
    assert observed["qualification_or_image_availability_claimed"] is False


@pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.repo_id)
def test_integer_qualification_cannot_borrow_equal_registered_bool(spec):
    forged = replace(spec, qualification=int(spec.qualification))
    # Dataclass equality alone considers these objects equal in Python.
    assert forged == spec
    with pytest.raises(ValueError, match="exact finite"):
        validate_repo_spec(forged)
    with pytest.raises(ValueError, match="exact finite"):
        verify_repo_files(forged)
