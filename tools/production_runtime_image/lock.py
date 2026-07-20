"""Strict schema for the authoritative production image lock."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from tools.production_runtime_image.constants import (
    AI_WIKI_ARCHIVE_SHA256,
    AI_WIKI_ARTIFACT_SHA256,
    AI_WIKI_COMMIT,
    AI_WIKI_VERSION,
    CURRENT_HARNESS_SOURCE_SHA256,
    CURRENT_RUNTIME_IMAGE_CONTENT_ID,
    DERIVATIVE_OVERLAY_CONTENT_SHA256,
    DERIVATIVE_OVERLAY_PARENT_CONTENT_SHA256,
    DERIVATIVE_OVERLAY_PATH,
    DERIVATIVE_ROOTFS_DIFF_ID,
    EVALUATOR_BASE_IMAGE,
    EVALUATOR_RUNTIME_IMAGE_CONTENT_ID,
    HARNESS_SOURCE_FILE_COUNT,
    HARNESS_SOURCE_OVERLAY_SCHEMA_VERSION,
    HARNESS_SOURCE_PATH_SET_SHA256,
    PARENT_HARNESS_SOURCE_SHA256,
    PARENT_RUNTIME_IMAGE_CONTENT_ID,
    PRODUCTION_IMAGE_LOCK_SCHEMA_VERSION,
    PROVIDER_BASE_IMAGE,
    PYTHON_BUILDER_IMAGE,
    SOURCE_DATE_EPOCH,
    TARGET_PLATFORM,
)

LOCK_PATH = Path(__file__).resolve().parent / "production-image.lock.json"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_LOCK_FIELDS = {
    "ai_wiki_archive_sha256",
    "ai_wiki_artifact_sha256",
    "ai_wiki_commit",
    "ai_wiki_version",
    "derivative_rootfs_diff_id",
    "evaluator_base_image",
    "evaluator_image_content_id",
    "harness_source_file_count",
    "harness_source_overlay",
    "harness_source_path_set_sha256",
    "harness_source_sha256",
    "image_content_id",
    "parent_harness_source_file_count",
    "parent_harness_source_path_set_sha256",
    "parent_harness_source_sha256",
    "parent_runtime_image_content_id",
    "provider_base_image",
    "python_builder_image",
    "schema_version",
    "source_date_epoch",
    "target_platform",
}


@dataclass(frozen=True)
class HarnessSourceOverlayEntry:
    """One exact content replacement; path additions and removals are unsupported."""

    path: str
    parent_content_sha256: str
    content_sha256: str


@dataclass(frozen=True)
class ProductionImageLock:
    """Typed current image identity plus its immutable derivative provenance."""

    schema_version: str
    ai_wiki_archive_sha256: str
    ai_wiki_artifact_sha256: str
    ai_wiki_commit: str
    ai_wiki_version: str
    provider_base_image: str
    python_builder_image: str
    evaluator_base_image: str
    evaluator_image_content_id: str
    source_date_epoch: str
    target_platform: str
    parent_runtime_image_content_id: str
    parent_harness_source_sha256: str
    parent_harness_source_path_set_sha256: str
    parent_harness_source_file_count: int
    harness_source_sha256: str
    harness_source_path_set_sha256: str
    harness_source_file_count: int
    harness_source_overlay: tuple[HarnessSourceOverlayEntry, ...]
    derivative_rootfs_diff_id: str
    image_content_id: str


def load_production_image_lock(path: Path = LOCK_PATH) -> ProductionImageLock:
    """Load the v2 lock, rejecting unknown fields and any immutable-pin drift."""

    try:
        value = json.loads(
            path.read_bytes(),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        raise RuntimeError("production image lock is invalid") from None
    return parse_production_image_lock(value)


def parse_production_image_lock(value: object) -> ProductionImageLock:
    """Parse one already-decoded authoritative v2 lock payload."""

    if type(value) is not dict or set(value) != _LOCK_FIELDS:
        raise RuntimeError("production image lock is invalid")
    if any(
        type(value.get(field)) is not int
        for field in (
            "harness_source_file_count",
            "parent_harness_source_file_count",
        )
    ):
        raise RuntimeError("production image lock is invalid")
    immutable = {
        "ai_wiki_archive_sha256": AI_WIKI_ARCHIVE_SHA256,
        "ai_wiki_artifact_sha256": AI_WIKI_ARTIFACT_SHA256,
        "ai_wiki_commit": AI_WIKI_COMMIT,
        "ai_wiki_version": AI_WIKI_VERSION,
        "derivative_rootfs_diff_id": DERIVATIVE_ROOTFS_DIFF_ID,
        "evaluator_base_image": EVALUATOR_BASE_IMAGE,
        "evaluator_image_content_id": EVALUATOR_RUNTIME_IMAGE_CONTENT_ID,
        "harness_source_file_count": HARNESS_SOURCE_FILE_COUNT,
        "harness_source_path_set_sha256": HARNESS_SOURCE_PATH_SET_SHA256,
        "harness_source_sha256": CURRENT_HARNESS_SOURCE_SHA256,
        "image_content_id": CURRENT_RUNTIME_IMAGE_CONTENT_ID,
        "parent_harness_source_file_count": HARNESS_SOURCE_FILE_COUNT,
        "parent_harness_source_path_set_sha256": HARNESS_SOURCE_PATH_SET_SHA256,
        "parent_harness_source_sha256": PARENT_HARNESS_SOURCE_SHA256,
        "parent_runtime_image_content_id": PARENT_RUNTIME_IMAGE_CONTENT_ID,
        "provider_base_image": PROVIDER_BASE_IMAGE,
        "python_builder_image": PYTHON_BUILDER_IMAGE,
        "schema_version": PRODUCTION_IMAGE_LOCK_SCHEMA_VERSION,
        "source_date_epoch": SOURCE_DATE_EPOCH,
        "target_platform": TARGET_PLATFORM,
    }
    if any(value.get(name) != expected for name, expected in immutable.items()):
        raise RuntimeError("production image lock differs from immutable build inputs")
    if not _is_sha256(value.get("ai_wiki_artifact_sha256")):
        raise RuntimeError("production image lock does not contain an exact artifact hash")
    if not _is_content_id(value.get("evaluator_image_content_id")):
        raise RuntimeError(
            "production image lock does not contain an exact evaluator image content id"
        )
    overlay = _parse_overlay(value.get("harness_source_overlay"))
    expected_overlay = (
        HarnessSourceOverlayEntry(
            path=DERIVATIVE_OVERLAY_PATH,
            parent_content_sha256=DERIVATIVE_OVERLAY_PARENT_CONTENT_SHA256,
            content_sha256=DERIVATIVE_OVERLAY_CONTENT_SHA256,
        ),
    )
    if overlay != expected_overlay:
        raise RuntimeError("production image lock contains an unsupported source overlay")
    return ProductionImageLock(
        schema_version=value["schema_version"],
        ai_wiki_archive_sha256=value["ai_wiki_archive_sha256"],
        ai_wiki_artifact_sha256=value["ai_wiki_artifact_sha256"],
        ai_wiki_commit=value["ai_wiki_commit"],
        ai_wiki_version=value["ai_wiki_version"],
        provider_base_image=value["provider_base_image"],
        python_builder_image=value["python_builder_image"],
        evaluator_base_image=value["evaluator_base_image"],
        evaluator_image_content_id=value["evaluator_image_content_id"],
        source_date_epoch=value["source_date_epoch"],
        target_platform=value["target_platform"],
        parent_runtime_image_content_id=value["parent_runtime_image_content_id"],
        parent_harness_source_sha256=value["parent_harness_source_sha256"],
        parent_harness_source_path_set_sha256=(value["parent_harness_source_path_set_sha256"]),
        parent_harness_source_file_count=value["parent_harness_source_file_count"],
        harness_source_sha256=value["harness_source_sha256"],
        harness_source_path_set_sha256=value["harness_source_path_set_sha256"],
        harness_source_file_count=value["harness_source_file_count"],
        harness_source_overlay=overlay,
        derivative_rootfs_diff_id=value["derivative_rootfs_diff_id"],
        image_content_id=value["image_content_id"],
    )


def _parse_overlay(value: object) -> tuple[HarnessSourceOverlayEntry, ...]:
    if (
        type(value) is not dict
        or set(value) != {"changed_files", "schema_version"}
        or value.get("schema_version") != HARNESS_SOURCE_OVERLAY_SCHEMA_VERSION
        or type(value.get("changed_files")) is not list
    ):
        raise RuntimeError("production image lock contains an invalid source overlay")
    entries: list[HarnessSourceOverlayEntry] = []
    for item in value["changed_files"]:
        if (
            type(item) is not dict
            or set(item) != {"content_sha256", "parent_content_sha256", "path"}
            or type(item["path"]) is not str
            or not item["path"]
            or item["path"].startswith("/")
            or ".." in Path(item["path"]).parts
            or not _is_sha256(item["parent_content_sha256"])
            or not _is_sha256(item["content_sha256"])
        ):
            raise RuntimeError("production image lock contains an invalid source overlay")
        entries.append(
            HarnessSourceOverlayEntry(
                path=item["path"],
                parent_content_sha256=item["parent_content_sha256"],
                content_sha256=item["content_sha256"],
            )
        )
    if tuple(entry.path for entry in entries) != tuple(sorted({entry.path for entry in entries})):
        raise RuntimeError("production image lock source overlay is not canonical")
    return tuple(entries)


def _is_sha256(value: object) -> bool:
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _is_content_id(value: object) -> bool:
    return type(value) is str and _CONTENT_ID.fullmatch(value) is not None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if type(key) is not str or key in value:
            raise ValueError
        value[key] = item
    return value


def _reject_json_constant(_value: str) -> object:
    raise ValueError
