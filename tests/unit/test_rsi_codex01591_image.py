from dataclasses import replace
import json

import pytest

from tools.rsi_memory_study import codex01591_image as image


def _lock(tmp_path):
    row = {"schema": image.SCHEMA, "image_content_id": "sha256:" + "a" * 64,
           "image_reference": "agent-memory-lab-codex01591-probe-solver@sha256:" + "a" * 64,
           "platform": "linux/arm64", "parent_solver_image_content_id": image.PARENT_ID,
           "parent_solver_lock_sha256": image.PARENT_LOCK_SHA256,
           "public_package_metadata": dict(image.METADATA),
           "artifact_file_manifest_sha256": "b" * 64, "build_context_sha256": "c" * 64,
           "image_admission_manifest_sha256": "d" * 64}
    path = tmp_path / "overlay.json"
    path.write_text(json.dumps(row))
    return path, row


def test_request_preserves_every_parent_expectation_except_explicit_codex_version(tmp_path):
    path, row = _lock(tmp_path)
    parent = image.probe_solver_admission_request(image.DEFAULT_PROBE_SOLVER_LOCK)
    result = image.codex01591_image_admission_request(path)
    assert result == replace(parent, image_reference=row["image_reference"],
        expected_cli_versions=tuple(replace(v, version="codex-cli 0.159.1")
            if v.cli_id == "codex" else v for v in parent.expected_cli_versions))
    assert result.expected_tools is parent.expected_tools or result.expected_tools == parent.expected_tools
    assert result.expected_dependency_versions == parent.expected_dependency_versions


@pytest.mark.parametrize("field,value", [
    ("platform", "linux/amd64"), ("schema", "unrecognized"),
    ("parent_solver_image_content_id", "sha256:" + "0" * 64),
    ("parent_solver_lock_sha256", "0" * 64),
    ("image_content_id", image.PARENT_ID),
    ("image_reference", "agent-memory-lab-codex01591-probe-solver:latest"),
    ("artifact_file_manifest_sha256", True), ("build_context_sha256", "pending"),
    ("image_admission_manifest_sha256", "e" * 63),
])
def test_identity_or_material_drift_rejected_before_parent_request(tmp_path, monkeypatch, field, value):
    path, row = _lock(tmp_path); row[field] = value; path.write_text(json.dumps(row))
    def unexpected(*_args):
        pytest.fail("parent lookup reached after invalid overlay declaration")
    monkeypatch.setattr(image, "probe_solver_admission_request", unexpected)
    with pytest.raises(ValueError): image.codex01591_image_admission_request(path)


@pytest.mark.parametrize("mutation", ["alias", "integrity", "extra", "duplicate", "nonfinite"])
def test_exact_metadata_and_json_envelope_fail_closed(tmp_path, mutation):
    path, row = _lock(tmp_path)
    if mutation == "alias": row["public_package_metadata"]["native_optional_alias"] = "npm:@openai/codex@0.159.1-linux-x64"
    elif mutation == "integrity": row["public_package_metadata"]["native_integrity"] += "A"
    elif mutation == "extra": row["version_override"] = "latest"
    raw = json.dumps(row)
    if mutation == "duplicate": raw = raw[:-1] + ',"platform":"linux/arm64"}'
    if mutation == "nonfinite": raw = raw.replace('"platform": "linux/arm64"', '"platform": NaN')
    path.write_text(raw)
    with pytest.raises(ValueError): image.codex01591_image_admission_request(path)


def test_inherited_parent_contract_drift_cannot_broaden_cli_admission(tmp_path, monkeypatch):
    path, _ = _lock(tmp_path)
    original = image.probe_solver_admission_request(image.DEFAULT_PROBE_SOLVER_LOCK)
    monkeypatch.setattr(image, "probe_solver_admission_request", lambda *_args:
        replace(original, expected_cli_versions=tuple(replace(v, version="codex-cli 0.167.0")
            if v.cli_id == "codex" else v for v in original.expected_cli_versions)))
    with pytest.raises(ValueError): image.codex01591_image_admission_request(path)
