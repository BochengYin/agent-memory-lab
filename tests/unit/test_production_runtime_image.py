from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from tools.production_runtime_image import build
from tools.production_runtime_image.admission import (
    build_production_image_admission_requests,
)
from tools.production_runtime_image.constants import (
    AI_WIKI_ARCHIVE_SHA256,
    AI_WIKI_COMMIT,
    ALLOWED_ARGV_PREFIXES,
    CURRENT_RUNTIME_IMAGE_CONTENT_ID,
    DEFAULT_EVALUATOR_IMAGE_TAG,
    DEFAULT_IMAGE_TAG,
    DERIVATIVE_ROOTFS_DIFF_ID,
    HARNESS_SOURCE_FILE_COUNT,
    HARNESS_SOURCE_PATH_SET_SHA256,
    PARENT_HARNESS_SOURCE_SHA256,
    PARENT_RUNTIME_IMAGE_CONTENT_ID,
    PARENT_RUNTIME_PARENT_IMAGE_CONTENT_ID,
    PARENT_RUNTIME_ROOTFS_DIFF_IDS,
    PROVIDER_BASE_IMAGE,
    PROVIDER_BASE_ROOTFS_DIFF_IDS,
    PYTHON_BUILDER_IMAGE,
    RAW_TOOL_PATH,
    SOURCE_DATE_EPOCH,
    TARGET_PLATFORM,
)
from tools.production_runtime_image.deterministic_zipapp import (
    build_deterministic_zipapp,
)
from tools.production_runtime_image.hook_check import (
    CODING_TASK_ID,
    _DisposableHookProbe,
    build_hook_check_manifest,
)
from tools.production_runtime_image.lock import (
    HarnessSourceOverlayEntry,
    load_production_image_lock,
)
from tools.production_runtime_image.runtime import (
    aiwiki_toolkit_client,
    hook_dispatch_client,
)
from tools.production_runtime_image.runtime.aiwiki_toolkit_mediator_server import (
    _receive_request,
)

TOOL_ROOT = Path(build.__file__).resolve().parent


def _source_tree(root: Path) -> Path:
    source = root / "source"
    package = source / "ai_wiki_toolkit"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('__version__ = "0.1.40"\n', encoding="utf-8")
    (package / "cli.py").write_text("app = lambda: None\n", encoding="utf-8")
    (source / "dependency.py").write_text("VALUE = 1\n", encoding="utf-8")
    return source


def _build_zipapp(source: Path, root: Path, name: str) -> tuple[Path, Path, str]:
    artifact = root / f"{name}.pyz"
    contract = root / f"{name}.json"
    digest = build_deterministic_zipapp(
        source,
        artifact,
        contract,
        source_revision=AI_WIKI_COMMIT,
        source_archive_sha256=AI_WIKI_ARCHIVE_SHA256,
        version="0.1.40",
    )
    return artifact, contract, digest


def test_deterministic_zipapp_is_byte_identical_despite_source_mtime_changes(
    tmp_path: Path,
) -> None:
    source = _source_tree(tmp_path)

    first, first_contract, digest = _build_zipapp(source, tmp_path, "first")
    for path in source.rglob("*"):
        os.utime(path, (1_900_000_000, 1_900_000_000))
    second, second_contract, second_digest = _build_zipapp(source, tmp_path, "second")

    assert first.read_bytes() == second.read_bytes()
    assert first_contract.read_bytes() == second_contract.read_bytes()
    assert digest == second_digest == hashlib.sha256(first.read_bytes()).hexdigest()
    assert first.read_bytes().startswith(b"#!/usr/bin/env python3\nPK")
    contract = json.loads(first_contract.read_bytes())
    assert contract["source_revision"] == AI_WIKI_COMMIT
    assert contract["source_archive_sha256"] == AI_WIKI_ARCHIVE_SHA256
    assert contract["artifact_path"] == str(RAW_TOOL_PATH)
    assert tuple(tuple(prefix) for prefix in contract["allowed_argv_prefixes"]) == (
        ALLOWED_ARGV_PREFIXES
    )


def test_deterministic_zipapp_rejects_source_symlinks(tmp_path: Path) -> None:
    source = _source_tree(tmp_path)
    (source / "escape.py").symlink_to(source / "dependency.py")

    with pytest.raises(ValueError, match="symbolic link"):
        _build_zipapp(source, tmp_path, "artifact")


def test_deterministic_zipapp_rejects_an_entrypoint_override(tmp_path: Path) -> None:
    source = _source_tree(tmp_path)
    (source / "__main__.py").write_text("raise SystemExit(99)\n", encoding="utf-8")

    with pytest.raises(ValueError, match="fixed zipapp entrypoint"):
        _build_zipapp(source, tmp_path, "artifact")


def test_image_definition_pins_both_parent_images_and_the_only_public_surface() -> None:
    dockerfile = (TOOL_ROOT / "Dockerfile").read_text(encoding="utf-8")
    lock = json.loads((TOOL_ROOT / "production-image.lock.json").read_bytes())
    requirements = (TOOL_ROOT / "requirements.lock").read_text(encoding="utf-8")

    assert PROVIDER_BASE_IMAGE in dockerfile
    assert PYTHON_BUILDER_IMAGE in dockerfile
    assert lock["provider_base_image"] == PROVIDER_BASE_IMAGE
    assert len(PROVIDER_BASE_ROOTFS_DIFF_IDS) == 10
    assert PROVIDER_BASE_ROOTFS_DIFF_IDS[0] == (
        "sha256:9e84b632d8db8e0ba167a35224ad6b8968e8ee3957d81f46d6f923e5a041c34e"
    )
    assert PROVIDER_BASE_ROOTFS_DIFF_IDS[-1] == (
        "sha256:a93a517a45e16b51b6e0cb7f3ac3109168df0f503d266b9af9389619489054a0"
    )
    assert lock["python_builder_image"] == PYTHON_BUILDER_IMAGE
    assert lock["target_platform"] == TARGET_PLATFORM
    assert lock["source_date_epoch"] == SOURCE_DATE_EPOCH
    assert lock["ai_wiki_commit"] == AI_WIKI_COMMIT
    assert lock["ai_wiki_archive_sha256"] == AI_WIKI_ARCHIVE_SHA256
    assert lock["ai_wiki_artifact_sha256"] != "0" * 64
    assert len(lock["harness_source_sha256"]) == 64
    assert lock["parent_runtime_image_content_id"] == PARENT_RUNTIME_IMAGE_CONTENT_ID
    assert lock["image_content_id"] == CURRENT_RUNTIME_IMAGE_CONTENT_ID
    assert lock["evaluator_image_content_id"] == (
        "sha256:9ad3bb0e7fbb290c64f7a84a14f918f2155166200e4fb8941405ed34fdc08b10"
    )
    assert "--require-hashes" in dockerfile
    assert '"--provenance=false"' in Path(build.__file__).read_text(encoding="utf-8")
    assert "SOURCE_DATE_EPOCH" in Path(build.__file__).read_text(encoding="utf-8")
    assert requirements.count("--hash=sha256:") == 8
    assert "record-reuse,record-reuse-check" in dockerfile
    assert " route" not in dockerfile
    assert " doctor" not in dockerfile
    assert "ln -s /usr/bin/python3 /usr/local/bin/python" in dockerfile
    assert "FROM scratch AS unpinned-artifact-export" in dockerfile
    assert "FROM artifact-builder AS verified-artifact-builder" in dockerfile
    assert "/opt/agent-memory-lab/bin/hook-dispatch-relay" in dockerfile
    assert "/opt/agent-memory-lab/runtime/hook_dispatch_mediator_server.py" in dockerfile
    assert (
        (TOOL_ROOT / "runtime" / "hook_dispatch_client.py")
        .read_bytes()
        .startswith(b"#!/usr/bin/python3\n")
    )
    assert set(build._RUNTIME_SOURCE_FILES) == {
        "aiwiki_toolkit_client.py",
        "aiwiki_toolkit_mediator_server.py",
        "hook_dispatch_client.py",
        "hook_dispatch_mediator_server.py",
    }


def test_harness_source_digest_seam_matches_the_production_image_lock() -> None:
    lock = json.loads((TOOL_ROOT / "production-image.lock.json").read_bytes())

    assert build.compute_harness_source_sha256() == lock["harness_source_sha256"]


def test_derivative_lock_v2_binds_parent_current_and_single_file_overlay() -> None:
    lock = load_production_image_lock()

    assert lock.schema_version == "agent-memory-lab.production-image-lock/v2"
    assert lock.parent_runtime_image_content_id == PARENT_RUNTIME_IMAGE_CONTENT_ID
    assert PARENT_RUNTIME_IMAGE_CONTENT_ID == (
        "sha256:962fd586896fcc75292619fa8df07e1bca3c25944547a3722103e99f5e23f9dd"
    )
    assert lock.parent_harness_source_sha256 == PARENT_HARNESS_SOURCE_SHA256
    assert PARENT_HARNESS_SOURCE_SHA256 == (
        "f6e198e794e11a630105c27664932bb710561ac1af384e48ae302e04e5c4231c"
    )
    assert lock.parent_harness_source_path_set_sha256 == HARNESS_SOURCE_PATH_SET_SHA256
    assert lock.harness_source_path_set_sha256 == HARNESS_SOURCE_PATH_SET_SHA256
    assert lock.parent_harness_source_file_count == HARNESS_SOURCE_FILE_COUNT == 24
    assert lock.harness_source_file_count == HARNESS_SOURCE_FILE_COUNT
    assert lock.image_content_id == CURRENT_RUNTIME_IMAGE_CONTENT_ID
    assert lock.harness_source_overlay == (
        HarnessSourceOverlayEntry(
            path="agent_memory_lab/execution/host_deadline.py",
            parent_content_sha256=(
                "e240fe9ce627b8e5ee3aca779c310a384fb237a3d9597d7ba6435d97607dda1c"
            ),
            content_sha256=("5421a47564c3646e3cc63a15ab558e01ebb478ff32daf57fa8c7222a72c01587"),
        ),
    )


def test_derivative_lock_v2_rejects_a_shape_valid_evaluator_identity_drift(
    tmp_path: Path,
) -> None:
    payload = json.loads((TOOL_ROOT / "production-image.lock.json").read_bytes())
    payload["evaluator_image_content_id"] = "sha256:" + "0" * 64
    path = tmp_path / "drifted-production-image.lock.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(RuntimeError, match="immutable build inputs"):
        load_production_image_lock(path)


def test_derivative_lock_v2_rejects_a_shape_valid_artifact_drift(
    tmp_path: Path,
) -> None:
    payload = json.loads((TOOL_ROOT / "production-image.lock.json").read_bytes())
    payload["ai_wiki_artifact_sha256"] = "0" * 64
    path = tmp_path / "drifted-production-image.lock.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(RuntimeError, match="immutable build inputs"):
        load_production_image_lock(path)


@pytest.mark.parametrize("corruption", ("duplicate-key", "extra-field", "nonfinite"))
def test_derivative_lock_v2_rejects_non_strict_json(
    corruption: str,
    tmp_path: Path,
) -> None:
    raw = (TOOL_ROOT / "production-image.lock.json").read_text(encoding="utf-8")
    if corruption == "duplicate-key":
        raw = raw.replace(
            f'  "ai_wiki_archive_sha256": "{AI_WIKI_ARCHIVE_SHA256}",',
            (
                f'  "ai_wiki_archive_sha256": "{AI_WIKI_ARCHIVE_SHA256}",\n'
                f'  "ai_wiki_archive_sha256": "{AI_WIKI_ARCHIVE_SHA256}",'
            ),
            1,
        )
    elif corruption == "extra-field":
        raw = raw.replace("{\n", '{\n  "unexpected": null,\n', 1)
    else:
        raw = raw.replace('"source_date_epoch": "0"', '"source_date_epoch": NaN', 1)
    path = tmp_path / "invalid-production-image.lock.json"
    path.write_text(raw, encoding="utf-8")

    with pytest.raises(RuntimeError, match="production image lock is invalid"):
        load_production_image_lock(path)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("harness_source_file_count", 24.0),
        ("harness_source_file_count", True),
        ("parent_harness_source_file_count", 24.0),
        ("parent_harness_source_file_count", True),
    ),
)
def test_derivative_lock_v2_requires_exact_integer_count_types(
    field: str,
    value: object,
    tmp_path: Path,
) -> None:
    payload = json.loads((TOOL_ROOT / "production-image.lock.json").read_bytes())
    payload[field] = value
    path = tmp_path / "invalid-production-image.lock.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(RuntimeError, match="production image lock is invalid"):
        load_production_image_lock(path)


def test_derivative_source_overlay_accepts_only_the_locked_single_change() -> None:
    lock = load_production_image_lock()
    current = build.describe_harness_source_closure(build.read_harness_source_closure())
    parent_files = tuple(
        (
            path,
            (
                lock.harness_source_overlay[0].parent_content_sha256
                if path == lock.harness_source_overlay[0].path
                else content_sha256
            ),
        )
        for path, content_sha256 in current.files
    )
    parent = build.HarnessSourceClosureDescriptor(
        files=parent_files,
        file_count=lock.parent_harness_source_file_count,
        path_set_sha256=lock.parent_harness_source_path_set_sha256,
        source_sha256=lock.parent_harness_source_sha256,
    )

    assert build.validate_harness_source_derivative(
        parent=parent,
        current=current,
        lock=lock,
    ) == (lock.harness_source_overlay[0].path,)

    second_change = build.HarnessSourceClosureDescriptor(
        files=tuple(
            (
                path,
                ("0" * 64 if index == 0 else content_sha256),
            )
            for index, (path, content_sha256) in enumerate(parent.files)
        ),
        file_count=parent.file_count,
        path_set_sha256=parent.path_set_sha256,
        source_sha256=parent.source_sha256,
    )
    with pytest.raises(RuntimeError, match="exactly the locked overlay"):
        build.validate_harness_source_derivative(
            parent=second_change,
            current=current,
            lock=lock,
        )


@pytest.mark.parametrize("mutation", ("add", "remove"))
def test_derivative_source_overlay_rejects_path_set_changes(mutation: str) -> None:
    lock = load_production_image_lock()
    current = build.describe_harness_source_closure(build.read_harness_source_closure())
    files = (
        (*current.files, ("agent_memory_lab/unlocked.py", "0" * 64))
        if mutation == "add"
        else current.files[1:]
    )
    drifted = build.HarnessSourceClosureDescriptor(
        files=files,
        file_count=len(files),
        path_set_sha256="0" * 64,
        source_sha256=current.source_sha256,
    )

    with pytest.raises(RuntimeError, match="path set"):
        build.validate_harness_source_derivative(
            parent=drifted,
            current=current,
            lock=lock,
        )


def test_derivative_dockerfile_is_the_exact_verified_single_file_recipe() -> None:
    assert (TOOL_ROOT / "Derivative.Dockerfile").read_text(encoding="utf-8") == (
        "ARG PARENT_IMAGE\n"
        "FROM ${PARENT_IMAGE}\n"
        "\n"
        "ARG HARNESS_SOURCE_SHA256\n"
        "ARG PARENT_IMAGE_CONTENT_ID\n"
        "ARG SOURCE_DATE_EPOCH\n"
        "\n"
        "USER 0:0\n"
        "COPY --from=current-harness --chmod=0444 \\\n"
        "    agent_memory_lab/execution/host_deadline.py \\\n"
        "    /opt/agent-memory-lab/harness-src/agent_memory_lab/execution/"
        "host_deadline.py\n"
        "\n"
        'LABEL org.agent-memory-lab.harness-source-sha256="${'
        'HARNESS_SOURCE_SHA256}" \\\n'
        '    org.agent-memory-lab.parent-runtime-image-content-id="${'
        'PARENT_IMAGE_CONTENT_ID}"\n'
        "\n"
        "USER 10001:10001\n"
    )


def test_parent_and_derivative_inspection_require_exact_full_layer_closure() -> None:
    lock = load_production_image_lock()
    assert len(PARENT_RUNTIME_ROOTFS_DIFF_IDS) == 23
    assert PARENT_RUNTIME_ROOTFS_DIFF_IDS[-1] == (
        "sha256:7a017773fbfb1b28d65e22b492ddee49c6d4659bb58adcb9838e06358758274e"
    )
    assert PARENT_RUNTIME_PARENT_IMAGE_CONTENT_ID == (
        "sha256:5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65"
    )
    parent_labels = build.expected_parent_runtime_labels(lock)
    derivative_labels = build.expected_derivative_runtime_labels(lock)
    assert parent_labels["org.agent-memory-lab.parent-runtime-image-content-id"] == (
        PARENT_RUNTIME_PARENT_IMAGE_CONTENT_ID
    )
    assert derivative_labels["org.agent-memory-lab.parent-runtime-image-content-id"] == (
        PARENT_RUNTIME_IMAGE_CONTENT_ID
    )
    parent = {
        "Architecture": "arm64",
        "Config": {"Labels": parent_labels},
        "Id": PARENT_RUNTIME_IMAGE_CONTENT_ID,
        "Os": "linux",
        "RootFS": {"Layers": list(PARENT_RUNTIME_ROOTFS_DIFF_IDS)},
    }
    derivative = {
        "Architecture": "arm64",
        "Config": {"Labels": derivative_labels},
        "Id": CURRENT_RUNTIME_IMAGE_CONTENT_ID,
        "Os": "linux",
        "RootFS": {
            "Layers": [
                *PARENT_RUNTIME_ROOTFS_DIFF_IDS,
                DERIVATIVE_ROOTFS_DIFF_ID,
            ]
        },
    }

    build.validate_parent_runtime_image_inspection(parent, lock)
    build.validate_derivative_runtime_image_inspection(derivative, lock)

    parent["RootFS"]["Layers"][10] = "sha256:" + "0" * 64
    with pytest.raises(RuntimeError, match="full rootfs"):
        build.validate_parent_runtime_image_inspection(parent, lock)
    parent["RootFS"]["Layers"] = list(PARENT_RUNTIME_ROOTFS_DIFF_IDS)
    del parent["Config"]["Labels"]["org.agent-memory-lab.parent-runtime-image-content-id"]
    with pytest.raises(RuntimeError, match="labels"):
        build.validate_parent_runtime_image_inspection(parent, lock)
    derivative["Config"]["Labels"]["org.agent-memory-lab.harness-source-sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="labels"):
        build.validate_derivative_runtime_image_inspection(derivative, lock)


def test_parent_oci_config_binds_platform_labels_and_uncompressed_rootfs() -> None:
    lock = load_production_image_lock()
    config = {
        "architecture": "arm64",
        "config": {"Labels": build.expected_parent_runtime_labels(lock)},
        "os": "linux",
        "rootfs": {
            "diff_ids": list(PARENT_RUNTIME_ROOTFS_DIFF_IDS),
            "type": "layers",
        },
    }

    build._validate_parent_oci_config(config, lock)

    for field, mutation in (
        ("architecture", "amd64"),
        ("config", {"Labels": {}}),
        (
            "rootfs",
            {
                "diff_ids": [*PARENT_RUNTIME_ROOTFS_DIFF_IDS[:-1], "sha256:" + "0" * 64],
                "type": "layers",
            },
        ),
    ):
        drifted = {**config, field: mutation}
        with pytest.raises(RuntimeError, match="parent OCI config"):
            build._validate_parent_oci_config(drifted, lock)


@pytest.mark.parametrize("value", (2.0, True, "2", None))
def test_parent_oci_schema_version_requires_the_exact_integer_two(
    value: object,
) -> None:
    assert not build._is_oci_schema_version_two(value)
    assert build._is_oci_schema_version_two(2)


@pytest.mark.parametrize(
    "unsafe_name",
    (
        "../index.json",
        "blobs//sha256/" + "0" * 64,
    ),
)
def test_parent_oci_archive_rejects_unsafe_or_noncanonical_members(
    unsafe_name: str,
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "parent.tar"
    with tarfile.open(archive_path, "w") as archive:
        member = tarfile.TarInfo(unsafe_name)
        member.size = 1
        archive.addfile(member, io.BytesIO(b"x"))

    with pytest.raises(RuntimeError, match="unsafe member"):
        build._extract_and_validate_parent_oci_archive(
            archive_path=archive_path,
            layout_root=tmp_path / "layout",
            lock=load_production_image_lock(),
        )


def test_derivative_build_command_is_offline_uncached_and_reproducible(
    tmp_path: Path,
) -> None:
    lock = load_production_image_lock()

    arguments = build.derivative_build_command(
        build_context=tmp_path / "context",
        current_harness_context=tmp_path / "current",
        image_archive=tmp_path / "image.tar",
        image_tag="aml-build-one:temporary",
        parent_oci_layout=tmp_path / "parent-oci",
        lock=lock,
    )

    assert arguments[:2] == ["docker", "build"]
    assert "--network=none" in arguments
    assert "--no-cache" in arguments
    assert "--pull=false" in arguments
    assert "--provenance=false" in arguments
    assert (
        f"--output=type=docker,dest={tmp_path / 'image.tar'},rewrite-timestamp=true"
    ) in arguments
    assert ["--build-context", f"current-harness={tmp_path / 'current'}"] == (
        arguments[arguments.index("--build-context") : arguments.index("--build-context") + 2]
    )
    second_context = arguments.index("--build-context", arguments.index("--build-context") + 1)
    assert arguments[second_context : second_context + 2] == [
        "--build-context",
        (
            f"verified-parent=oci-layout://{tmp_path / 'parent-oci'}"
            f"@{PARENT_RUNTIME_IMAGE_CONTENT_ID}"
        ),
    ]
    assert "PARENT_IMAGE=verified-parent" in arguments
    assert f"SOURCE_DATE_EPOCH={SOURCE_DATE_EPOCH}" in arguments
    assert "production-evaluator" not in arguments


class _DerivativeBuildRunner:
    def __init__(
        self,
        *,
        fail_build_number: int | None = None,
        timeout_load_number: int | None = None,
        rebind_temporary_tag_after_load_timeout: bool = False,
        final_tag_timeout_mode: str | None = None,
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.build_count = 0
        self.load_count = 0
        self.fail_build_number = fail_build_number
        self.timeout_load_number = timeout_load_number
        self.rebind_temporary_tag_after_load_timeout = rebind_temporary_tag_after_load_timeout
        self.final_tag_timeout_mode = final_tag_timeout_mode
        self.built_tags: list[str] = []
        self.active_temporary_tags: dict[str, str] = {}
        self.final_tag_content_id = PARENT_RUNTIME_IMAGE_CONTENT_ID
        self.lock = load_production_image_lock()
        current = build.describe_harness_source_closure(build.read_harness_source_closure())
        overlay = self.lock.harness_source_overlay[0]
        self.parent_descriptor = build.HarnessSourceClosureDescriptor(
            files=tuple(
                (
                    path,
                    (overlay.parent_content_sha256 if path == overlay.path else content_sha256),
                )
                for path, content_sha256 in current.files
            ),
            file_count=self.lock.parent_harness_source_file_count,
            path_set_sha256=self.lock.parent_harness_source_path_set_sha256,
            source_sha256=self.lock.parent_harness_source_sha256,
        )

    def __call__(
        self,
        arguments: list[str],
        **_: object,
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(arguments)
        self.calls.append(command)
        if command[:2] == ("docker", "build"):
            self.build_count += 1
            if self.build_count == self.fail_build_number:
                raise subprocess.CalledProcessError(1, arguments)
            self.built_tags.append(command[command.index("--tag") + 1])
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if command[:3] == ("docker", "image", "tag"):
            source, target = command[-2:]
            content_id = (
                self.lock.parent_runtime_image_content_id
                if source == self.lock.parent_runtime_image_content_id
                else self.lock.image_content_id
            )
            if target == DEFAULT_IMAGE_TAG:
                mode = self.final_tag_timeout_mode
                self.final_tag_timeout_mode = None
                if mode == "after_expected_mutation":
                    self.final_tag_content_id = self.lock.image_content_id
                    raise subprocess.TimeoutExpired(arguments, timeout=15)
                if mode == "without_mutation":
                    raise subprocess.TimeoutExpired(arguments, timeout=15)
                if mode == "after_unknown_mutation":
                    self.final_tag_content_id = "sha256:" + "0" * 64
                    raise subprocess.TimeoutExpired(arguments, timeout=15)
                if mode == "after_expected_called_process_error":
                    self.final_tag_content_id = self.lock.image_content_id
                    raise subprocess.CalledProcessError(1, arguments)
                if mode == "without_mutation_os_error":
                    raise OSError("client transport failed before confirmation")
                if mode == "after_unknown_called_process_error":
                    self.final_tag_content_id = "sha256:" + "0" * 64
                    raise subprocess.CalledProcessError(1, arguments)
                self.final_tag_content_id = content_id
            else:
                self.active_temporary_tags[target] = content_id
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if command[:3] == ("docker", "image", "load"):
            self.load_count += 1
            tag = self.built_tags[self.load_count - 1]
            self.active_temporary_tags[tag] = self.lock.image_content_id
            if self.load_count == self.timeout_load_number:
                if self.rebind_temporary_tag_after_load_timeout:
                    self.active_temporary_tags[tag] = "sha256:" + "0" * 64
                raise subprocess.TimeoutExpired(arguments, timeout=120)
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if command[:4] == ("docker", "image", "inspect", "--format") and command[4] == "{{.Id}}":
            reference = command[-1]
            content_id = self.active_temporary_tags.get(reference)
            if content_id is None:
                return subprocess.CompletedProcess(
                    arguments,
                    1,
                    "",
                    f"Error: No such image: {reference}\n",
                )
            return subprocess.CompletedProcess(arguments, 0, content_id + "\n", "")
        if command[:4] == ("docker", "image", "inspect", "--format"):
            reference = command[-1]
            observed_content_id = (
                self.final_tag_content_id
                if reference == DEFAULT_IMAGE_TAG
                else self.active_temporary_tags.get(reference, reference)
            )
            if observed_content_id == PARENT_RUNTIME_IMAGE_CONTENT_ID:
                payload = {
                    "Architecture": "arm64",
                    "Config": {"Labels": build.expected_parent_runtime_labels(self.lock)},
                    "Id": PARENT_RUNTIME_IMAGE_CONTENT_ID,
                    "Os": "linux",
                    "RootFS": {"Layers": list(PARENT_RUNTIME_ROOTFS_DIFF_IDS)},
                }
            elif reference == DEFAULT_EVALUATOR_IMAGE_TAG:
                payload = {
                    "Architecture": "arm64",
                    "Id": self.lock.evaluator_image_content_id,
                    "Os": "linux",
                }
            else:
                payload = {
                    "Architecture": "arm64",
                    "Config": {"Labels": build.expected_derivative_runtime_labels(self.lock)},
                    "Id": observed_content_id,
                    "Os": "linux",
                    "RootFS": {
                        "Layers": [
                            *PARENT_RUNTIME_ROOTFS_DIFF_IDS,
                            DERIVATIVE_ROOTFS_DIFF_ID,
                        ]
                    },
                }
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
                "",
            )
        if command[:3] == ("docker", "image", "rm"):
            self.active_temporary_tags.pop(command[-1], None)
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if command[:2] == ("docker", "run"):
            payload = {
                "file_count": self.parent_descriptor.file_count,
                "files": [
                    {"path": path, "sha256": content_sha256}
                    for path, content_sha256 in self.parent_descriptor.files
                ],
                "path_set_sha256": self.parent_descriptor.path_set_sha256,
                "source_sha256": self.parent_descriptor.source_sha256,
            }
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
                "",
            )
        return subprocess.CompletedProcess(arguments, 0, "", "")


def _stub_verified_parent_oci_export(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def export(*, output_root: Path, **_: object) -> Path:
        layout = output_root / "layout"
        layout.mkdir(parents=True)
        return layout

    monkeypatch.setattr(
        build,
        "_export_verified_parent_oci_layout",
        export,
    )


def test_derivative_build_promotes_only_after_two_identical_offline_builds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner()

    result = build.build_image(runner=runner)

    assert result["image_content_id"] == CURRENT_RUNTIME_IMAGE_CONTENT_ID
    assert result["evaluator_image_content_id"] == runner.lock.evaluator_image_content_id
    builds = [call for call in runner.calls if call[:2] == ("docker", "build")]
    assert len(builds) == 2
    assert all("--network=none" in call and "--no-cache" in call for call in builds)
    assert not any("production-evaluator" in call for call in builds)
    final_promotion = (
        "docker",
        "image",
        "tag",
        CURRENT_RUNTIME_IMAGE_CONTENT_ID,
        DEFAULT_IMAGE_TAG,
    )
    assert runner.calls.count(final_promotion) == 1
    assert runner.calls.index(final_promotion) > max(
        index for index, call in enumerate(runner.calls) if call[:3] == ("docker", "image", "load")
    )
    removed_tags = {call[-1] for call in runner.calls if call[:3] == ("docker", "image", "rm")}
    assert len(removed_tags) == 2
    assert DEFAULT_IMAGE_TAG not in removed_tags


def test_derivative_build_failure_removes_every_created_temporary_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner(fail_build_number=2)

    with pytest.raises(subprocess.CalledProcessError):
        build.build_image(runner=runner)

    assert (
        "docker",
        "image",
        "tag",
        CURRENT_RUNTIME_IMAGE_CONTENT_ID,
        DEFAULT_IMAGE_TAG,
    ) not in runner.calls
    removed_tags = {call[-1] for call in runner.calls if call[:3] == ("docker", "image", "rm")}
    assert len(runner.built_tags) == 1
    assert runner.built_tags[0] in removed_tags


def test_derivative_load_timeout_after_daemon_mutation_removes_the_created_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner(timeout_load_number=1)

    with pytest.raises(subprocess.TimeoutExpired):
        build.build_image(runner=runner)

    assert runner.active_temporary_tags == {}
    assert (
        "docker",
        "image",
        "tag",
        CURRENT_RUNTIME_IMAGE_CONTENT_ID,
        DEFAULT_IMAGE_TAG,
    ) not in runner.calls


def test_temporary_tag_cleanup_preserves_a_rebound_unknown_identity() -> None:
    runner = _DerivativeBuildRunner()
    scope = "rebound"
    tag = f"agent-memory-lab-derivative-build:{scope}-one"
    unknown_content_id = "sha256:" + "0" * 64
    runner.active_temporary_tags[tag] = unknown_content_id

    failure = build._remove_temporary_image_tags(
        [
            build._TemporaryImageTagIntent(
                scope=scope,
                tag=tag,
                expected_content_id=CURRENT_RUNTIME_IMAGE_CONTENT_ID,
            )
        ],
        runner=runner,
        environment={},
    )

    assert isinstance(failure, RuntimeError)
    assert runner.active_temporary_tags[tag] == unknown_content_id
    assert not any(call[:3] == ("docker", "image", "rm") for call in runner.calls)


def test_load_timeout_cleanup_preserves_rebound_tag_and_chains_the_load_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner(
        timeout_load_number=1,
        rebind_temporary_tag_after_load_timeout=True,
    )

    with pytest.raises(RuntimeError, match="temporary derivative") as failure:
        build.build_image(runner=runner)

    assert isinstance(failure.value.__cause__, subprocess.TimeoutExpired)
    assert runner.active_temporary_tags[runner.built_tags[0]] == "sha256:" + "0" * 64
    assert not any(call[:3] == ("docker", "image", "rm") for call in runner.calls)


def test_derivative_build_never_creates_a_mutable_parent_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner()

    build.build_image(runner=runner)

    assert not any(
        call[:4]
        == (
            "docker",
            "image",
            "tag",
            PARENT_RUNTIME_IMAGE_CONTENT_ID,
        )
        for call in runner.calls
    )
    assert all(
        "verified-parent=oci-layout://" in " ".join(call)
        for call in runner.calls
        if call[:2] == ("docker", "build")
    )


def test_final_promotion_timeout_is_success_when_exact_fc9_is_observed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner(final_tag_timeout_mode="after_expected_mutation")

    result = build.build_image(runner=runner)

    assert result["image_content_id"] == CURRENT_RUNTIME_IMAGE_CONTENT_ID
    assert runner.final_tag_content_id == CURRENT_RUNTIME_IMAGE_CONTENT_ID
    assert runner.active_temporary_tags == {}


def test_final_promotion_reconciles_a_non_timeout_error_after_exact_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner(final_tag_timeout_mode="after_expected_called_process_error")

    result = build.build_image(runner=runner)

    assert result["image_content_id"] == CURRENT_RUNTIME_IMAGE_CONTENT_ID
    assert runner.final_tag_content_id == CURRENT_RUNTIME_IMAGE_CONTENT_ID
    assert runner.active_temporary_tags == {}


@pytest.mark.parametrize(
    ("mode", "expected_error", "expected_content_id"),
    (
        (
            "without_mutation_os_error",
            OSError,
            PARENT_RUNTIME_IMAGE_CONTENT_ID,
        ),
        (
            "after_unknown_called_process_error",
            RuntimeError,
            "sha256:" + "0" * 64,
        ),
    ),
)
def test_final_promotion_non_timeout_error_preserves_the_observed_tag(
    mode: str,
    expected_error: type[Exception],
    expected_content_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner(final_tag_timeout_mode=mode)

    with pytest.raises(expected_error):
        build.build_image(runner=runner)

    assert runner.final_tag_content_id == expected_content_id
    assert runner.active_temporary_tags == {}


@pytest.mark.parametrize("mode", ("without_mutation", "after_unknown_mutation"))
def test_final_promotion_timeout_preserves_the_observed_tag(
    mode: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_verified_parent_oci_export(monkeypatch)
    runner = _DerivativeBuildRunner(final_tag_timeout_mode=mode)

    expected_error = RuntimeError if mode == "after_unknown_mutation" else subprocess.TimeoutExpired
    with pytest.raises(expected_error):
        build.build_image(runner=runner)

    assert runner.final_tag_content_id == (
        "sha256:" + "0" * 64
        if mode == "after_unknown_mutation"
        else PARENT_RUNTIME_IMAGE_CONTENT_ID
    )
    assert runner.active_temporary_tags == {}


def test_harness_source_closure_imports_hook_relay_in_isolation(tmp_path: Path) -> None:
    closure_root = tmp_path / "closure"
    for relative_path, content in build._read_harness_source_closure():
        destination = closure_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)

    isolated_import = f"""
import importlib.util
import sys
from pathlib import Path

closure_root = Path({str(closure_root)!r})
sys.path.insert(0, str(closure_root))
from agent_memory_lab.execution.hook_dispatch_relay import HookDispatchRelay
import agent_memory_lab.execution.tool_mediator

for module_name in (
    "hook_dispatch_mediator_server",
    "aiwiki_toolkit_mediator_server",
):
    module_path = closure_root / "runtime" / f"{{module_name}}.py"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load {{module_name}}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
"""
    completed = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            isolated_import,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env={"PATH": os.environ.get("PATH", os.defpath)},
    )

    assert completed.returncode == 0, completed.stderr


def test_production_image_admission_requests_bind_both_locked_images() -> None:
    lock = json.loads((TOOL_ROOT / "production-image.lock.json").read_bytes())

    agent, evaluator = build_production_image_admission_requests()

    assert agent.image_reference == (f"agent-memory-lab-runtime@{lock['image_content_id']}")
    assert agent.expected_python_version == "3.11.2"
    assert agent.expected_node_version == "v24.15.0"
    assert tuple(value.cli_id for value in agent.expected_cli_versions) == (
        "claude",
        "codex",
    )
    assert tuple(value.executable for value in agent.expected_tools) == ("aiwiki-toolkit",)
    assert evaluator.image_reference == (
        f"agent-memory-lab-evaluator@{lock['evaluator_image_content_id']}"
    )
    assert evaluator.expected_python_version == "3.9.25"
    assert evaluator.expected_node_version is None
    assert tuple(value.name for value in evaluator.expected_dependency_versions) == (
        "Flask",
        "pytest",
    )


def test_production_hook_check_manifest_is_exact_and_context_only() -> None:
    manifest = build_hook_check_manifest(
        source_path="/opt/agent-memory-lab/hook-input/0",
        handler_content_sha256="a" * 64,
    )

    assert manifest["coding_task_id"] == CODING_TASK_ID
    assert manifest["schema_version"] == 1
    handlers = manifest["handlers"]
    assert isinstance(handlers, list)
    assert len(handlers) == 1
    handler = handlers[0]
    assert handler["provider_id"] == "codex"
    assert handler["native_event"] == "SessionStart"
    assert handler["effect_policy"] == "context_only_read_only"
    assert handler["handler_content_sha256"] == "a" * 64
    assert handler["dispatch_policy"]["deduplication_policy"] == (
        "same_dispatch_id_transport_retry_only"
    )


def test_hook_socket_timeout_uses_state_inspection_when_logs_are_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DockerWithoutLogs:
        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        def run(self, *arguments: str, **_: object) -> subprocess.CompletedProcess[str]:
            self.calls.append(arguments)
            if arguments[0] == "logs":
                raise AssertionError("log-driver=none forbids log diagnostics")
            if arguments[0] == "inspect":
                return subprocess.CompletedProcess(arguments, 0, "exited\n", "")
            return subprocess.CompletedProcess(arguments, 1, "", "not ready")

    docker = DockerWithoutLogs()
    clock = iter((0.0, 6.0))
    monkeypatch.setattr(
        "tools.production_runtime_image.hook_check.time.monotonic",
        lambda: next(clock),
    )

    with pytest.raises(RuntimeError, match="container status: exited"):
        _DisposableHookProbe(docker, "sha256:" + "a" * 64)._wait_for_socket("sidecar-1")

    assert not any(call[0] == "logs" for call in docker.calls)


def test_build_refuses_to_use_the_unpinned_bootstrap_artifact() -> None:
    lock = json.loads(build.LOCK_PATH.read_bytes())
    if lock["ai_wiki_artifact_sha256"] == "0" * 64:
        with pytest.raises(RuntimeError, match="exact artifact hash"):
            build._load_lock(require_artifact_pin=True)
    else:
        loaded = build._load_lock(require_artifact_pin=True)
        assert loaded.ai_wiki_artifact_sha256 == lock["ai_wiki_artifact_sha256"]
        assert loaded.image_content_id == lock["image_content_id"]


def test_mediator_protocol_keeps_shell_metacharacters_as_one_argv_token() -> None:
    left, right = socket.socketpair()
    try:
        right.sendall(b'{"argv":["aiwiki-toolkit","record-reuse-check","$(touch /tmp/pwned)"]}\n')
        right.shutdown(socket.SHUT_WR)

        assert _receive_request(left) == (
            "aiwiki-toolkit",
            "record-reuse-check",
            "$(touch /tmp/pwned)",
        )
    finally:
        left.close()
        right.close()


def test_agent_client_sends_only_canonical_public_argv_and_maps_denial(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FakeSocket:
        def __init__(self) -> None:
            self.sent = b""
            self.responses = [b'{"status":"denied"}', b""]

        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def settimeout(self, _: float) -> None:
            return None

        def connect(self, path: str) -> None:
            assert path == aiwiki_toolkit_client.SOCKET_PATH

        def sendall(self, content: bytes) -> None:
            self.sent += content

        def shutdown(self, _: int) -> None:
            return None

        def recv(self, _: int) -> bytes:
            return self.responses.pop(0)

    connection = FakeSocket()
    monkeypatch.setattr(
        aiwiki_toolkit_client.socket,
        "socket",
        lambda *_: connection,
    )
    monkeypatch.setattr(
        aiwiki_toolkit_client.sys,
        "argv",
        ["/untrusted/alias", "route", "--task", "must-not-run"],
    )

    assert aiwiki_toolkit_client.main() == 126
    assert json.loads(connection.sent) == {
        "argv": ["aiwiki-toolkit", "route", "--task", "must-not-run"]
    }
    assert capsys.readouterr().err == "aiwiki-toolkit: request denied by harness mediator\n"


def test_hook_client_sends_only_fixed_identity_and_replays_bounded_handler_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeSocket:
        def __init__(self, *_: object) -> None:
            self.sent = b""
            self.responses = [
                json.dumps(
                    {
                        "dispatch_sequence": 1,
                        "handler_exit_code": 2,
                        "hook_dispatch_id": "hook-dispatch-1",
                        "schema_version": 1,
                        "status": "completed",
                        "stderr_base64": "YmxvY2tlZAo=",
                        "stdout_base64": "",
                        "transport_retry_replayed": False,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
                + b"\n",
                b"",
            ]

        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def settimeout(self, _: float) -> None:
            return None

        def connect(self, path: str) -> None:
            assert path == hook_dispatch_client.SOCKET_PATH

        def sendall(self, content: bytes) -> None:
            self.sent += content

        def shutdown(self, _: int) -> None:
            return None

        def recv(self, _: int) -> bytes:
            return self.responses.pop(0)

    class BinaryStream:
        def __init__(self, content: bytes = b"") -> None:
            self.buffer = io.BytesIO(content)

        def write(self, content: str) -> int:
            return self.buffer.write(content.encode())

    connection = FakeSocket()
    stdin = BinaryStream(b'{"hook_event_name":"Stop","session_id":"session-1"}\n')
    stdout = BinaryStream()
    stderr = BinaryStream()
    monkeypatch.setattr(hook_dispatch_client.socket, "socket", lambda *_: connection)
    monkeypatch.setattr(hook_dispatch_client.sys, "stdin", stdin)
    monkeypatch.setattr(hook_dispatch_client.sys, "stdout", stdout)
    monkeypatch.setattr(hook_dispatch_client.sys, "stderr", stderr)
    monkeypatch.setattr(
        hook_dispatch_client.sys,
        "argv",
        [
            "hook-dispatch-relay",
            "--provider-id",
            "codex",
            "--contribution-id",
            "self-improvement-loop-hooks",
            "--hook-id",
            "context",
        ],
    )

    assert hook_dispatch_client.main() == 2
    request = json.loads(connection.sent)
    assert request == {
        "contribution_id": "self-improvement-loop-hooks",
        "hook_id": "context",
        "provider_id": "codex",
        "provider_payload_base64": (
            "eyJob29rX2V2ZW50X25hbWUiOiJTdG9wIiwic2Vzc2lvbl9pZCI6InNlc3Npb24tMSJ9Cg=="
        ),
        "schema_version": 1,
        "transport_dispatch_id": None,
    }
    assert stdout.buffer.getvalue() == b""
    assert stderr.buffer.getvalue() == b"blocked\n"
