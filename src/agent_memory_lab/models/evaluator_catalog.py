"""Immutable exact evaluator-image routing declarations."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent_memory_lab.models.memory import validate_stable_identifier

_IMAGE_REFERENCE = re.compile(r"[a-z0-9][^@\s]*@sha256:[0-9a-f]{64}\Z")
_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_GIT_REVISION = re.compile(r"[0-9a-f]{40}\Z")


@dataclass(frozen=True)
class EvaluatorResourceProfile:
    """Bounded Docker resources for one evaluator revision family."""

    memory: str = "512m"
    tmpfs_size: str = "64m"
    pids_limit: int = 128

    def __post_init__(self) -> None:
        for name in ("memory", "tmpfs_size"):
            value = getattr(self, name)
            if (
                not isinstance(value, str)
                or len(value) < 2
                or value[-1] not in "bkmg"
                or not value[:-1].isdigit()
                or int(value[:-1]) <= 0
            ):
                raise ValueError(f"{name} must be a positive canonical Docker byte size")
        if (
            isinstance(self.pids_limit, bool)
            or not isinstance(self.pids_limit, int)
            or self.pids_limit <= 0
        ):
            raise ValueError("pids_limit must be a positive integer")


@dataclass(frozen=True)
class EvaluatorBuildSource:
    kind: str
    reference: str

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator build source kind", self.kind)
        if not isinstance(self.reference, str) or not self.reference.strip():
            raise ValueError("evaluator build source reference must be a non-empty string")


@dataclass(frozen=True)
class EvaluatorDependencyVersion:
    """An exact installed distribution version required by an evaluator binding."""

    name: str
    version: str

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator dependency name", self.name)
        if (
            not isinstance(self.version, str)
            or not self.version
            or any(character in self.version for character in "\r\n\x00")
        ):
            raise ValueError("evaluator dependency version must be a safe exact version")


@dataclass(frozen=True)
class EvaluatorCatalogBinding:
    binding_id: str
    scenario_id: str
    repository_revisions: tuple[str, ...]
    image_reference: str
    image_content_id: str
    platform: str
    python_version: str
    node_version: str | None
    dependencies: tuple[EvaluatorDependencyVersion, ...]
    resources: EvaluatorResourceProfile
    build_sources: tuple[EvaluatorBuildSource, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator binding_id", self.binding_id)
        validate_stable_identifier("evaluator scenario_id", self.scenario_id)
        if (
            type(self.repository_revisions) is not tuple
            or not self.repository_revisions
            or any(_GIT_REVISION.fullmatch(value) is None for value in self.repository_revisions)
            or len(self.repository_revisions) != len(set(self.repository_revisions))
        ):
            raise ValueError("repository_revisions must be unique 40-character Git object ids")
        if _IMAGE_REFERENCE.fullmatch(self.image_reference) is None:
            raise ValueError("image_reference must be exact name@sha256 content")
        if _CONTENT_ID.fullmatch(self.image_content_id) is None:
            raise ValueError("image_content_id must be sha256:<64 lowercase hex>")
        if not self.image_reference.endswith(self.image_content_id):
            raise ValueError("image_reference must bind image_content_id")
        if self.platform != "linux/arm64":
            raise ValueError("evaluator catalog platform must be linux/arm64")
        for label, value in (
            ("python_version", self.python_version),
            ("node_version", self.node_version),
        ):
            if value is not None and (
                not isinstance(value, str)
                or not value
                or any(character in value for character in "\r\n\x00")
            ):
                raise ValueError(f"{label} must be a safe exact version or None")
        if type(self.resources) is not EvaluatorResourceProfile:
            raise ValueError("resources must be an EvaluatorResourceProfile")
        if type(self.dependencies) is not tuple or any(
            type(value) is not EvaluatorDependencyVersion for value in self.dependencies
        ):
            raise ValueError("dependencies must contain EvaluatorDependencyVersion values")
        dependency_names = tuple(value.name.casefold() for value in self.dependencies)
        if dependency_names != tuple(sorted(set(dependency_names))):
            raise ValueError("dependencies must use canonical unique name order")
        if (
            type(self.build_sources) is not tuple
            or not self.build_sources
            or any(type(value) is not EvaluatorBuildSource for value in self.build_sources)
        ):
            raise ValueError("build_sources must contain exact EvaluatorBuildSource values")


@dataclass(frozen=True)
class EvaluatorCatalog:
    schema_version: int
    catalog_id: str
    content_sha256: str
    suite_id: str
    suite_version: str
    evaluator_id: str
    evaluator_configuration_sha256: str
    bindings: tuple[EvaluatorCatalogBinding, ...]

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("EvaluatorCatalog schema_version must be 1")
        for label, value in (
            ("catalog_id", self.catalog_id),
            ("suite_id", self.suite_id),
            ("evaluator_id", self.evaluator_id),
        ):
            validate_stable_identifier(label, value)
        if not isinstance(self.suite_version, str) or not self.suite_version:
            raise ValueError("suite_version must be a non-empty string")
        for label, value in (
            ("content_sha256", self.content_sha256),
            ("evaluator_configuration_sha256", self.evaluator_configuration_sha256),
        ):
            if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
                raise ValueError(f"{label} must be a lowercase SHA-256 digest")
        if (
            type(self.bindings) is not tuple
            or not self.bindings
            or any(type(value) is not EvaluatorCatalogBinding for value in self.bindings)
        ):
            raise ValueError("bindings must contain EvaluatorCatalogBinding values")
        binding_ids = tuple(value.binding_id for value in self.bindings)
        if binding_ids != tuple(sorted(set(binding_ids))):
            raise ValueError("bindings must use canonical unique binding_id order")
        routes = tuple(
            (binding.scenario_id, revision)
            for binding in self.bindings
            for revision in binding.repository_revisions
        )
        if len(routes) != len(set(routes)):
            raise ValueError("scenario/repository revision evaluator routes must be unique")
