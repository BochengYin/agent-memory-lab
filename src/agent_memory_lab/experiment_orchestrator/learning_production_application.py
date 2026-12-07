"""Composition root for exact learning-v1 production preparation and dispatch."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.cli.build_application import (
    ExecutionEvaluatorCatalogBinding,
    FormalRuntimeBindings,
)
from agent_memory_lab.cli.production_runtime import (
    load_learning_production_runtime_metadata_base,
)
from agent_memory_lab.experiment_orchestrator.learning_production_admission import (
    LearningProductionManifest,
    build_learning_production_manifest,
    encode_learning_production_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_authorization import (
    authorize_learning_production_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_production_dispatcher import (
    LearningProductionDispatchResult,
    LearningProductionDispatcher,
)
from agent_memory_lab.experiment_orchestrator.learning_production_planner import (
    build_exact_learning_production_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
    build_learning_runtime_bindings,
    canonical_learning_agent_adapter_bindings,
    canonical_learning_evaluator_adapter_binding,
    canonical_learning_execution_adapter_binding,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    encode_learning_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import plan_experiment
from agent_memory_lab.models.benchmark import ExpandedBenchmarkSuite
from agent_memory_lab.models.learning_production import (
    decode_learning_fresh_runtime_evidence,
)
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.repository_scenario.evaluator_catalog import load_evaluator_catalog


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
BENCHMARK_ROOT = REPOSITORY_ROOT / "benchmarks/coding_agent_memory_continuity"
LEARNING_SUITE_PATH = BENCHMARK_ROOT / "suites/learning-v1/suite.yaml"
LONG_SUITE_PATH = BENCHMARK_ROOT / "suites/long-v1/suite.yaml"
SCENARIO_STORE_PATH = BENCHMARK_ROOT / "repository_scenarios"
EVALUATOR_CATALOG_PATH = BENCHMARK_ROOT / "suites/long-v1/evaluator-catalog.yaml"
LONG_RUNTIME_PLAN_PATH = (
    REPOSITORY_ROOT / "experiment_plans/long-v1/batch-1-preflight-proposal.yaml"
)
LEARNING_PRODUCTION_PLAN_ID = "learning-v1-production-20260803"
LEARNING_PRODUCTION_RANDOMIZATION_SEED = 731
_MAX_EVIDENCE_BYTES = 64 * 1024
_FROZEN_STATIC_RUNTIME_SIDECAR_SHA256 = (
    "c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933"
)


@dataclass(frozen=True)
class PreparedLearningProduction:
    suite_bytes: bytes
    expanded_suite: ExpandedBenchmarkSuite
    runtime: FormalRuntimeBindings
    manifest: LearningProductionManifest
    manifest_bytes: bytes
    manifest_sha256: str

    def __post_init__(self) -> None:
        if hashlib.sha256(self.manifest_bytes).hexdigest() != self.manifest_sha256:
            raise ValueError("prepared production manifest seal drifted")
        if encode_learning_production_manifest(self.manifest) != self.manifest_bytes:
            raise ValueError("prepared production manifest bytes drifted")

    def dispatch(
        self,
        *,
        authorized_manifest_sha256: str,
        artifact_root: Path,
        transient_root: Path,
        now_utc: datetime,
        pause_signal=None,
    ) -> LearningProductionDispatchResult:
        return LearningProductionDispatcher(
            production_manifest_bytes=self.manifest_bytes,
            suite_bytes=self.suite_bytes,
            expanded_suite=self.expanded_suite,
            runtime=self.runtime,
            artifact_root=artifact_root,
            transient_root=transient_root,
            authorized_manifest_sha256=authorized_manifest_sha256,
            now_utc=now_utc,
            pause_signal=pause_signal,
        ).execute()

    def dispatch_under_closed_loop_authorization(
        self,
        *,
        authorization_bytes: bytes,
        authorized_authorization_sha256: str,
        artifact_root: Path,
        transient_root: Path,
        now_utc: datetime,
        pause_signal=None,
    ) -> LearningProductionDispatchResult:
        """Derive the exact inner SHA from one immutable standing scope grant."""

        exact_manifest_sha256 = authorize_learning_production_manifest(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorized_authorization_sha256,
            production_manifest_bytes=self.manifest_bytes,
            now_utc=now_utc,
        )
        return self.dispatch(
            authorized_manifest_sha256=exact_manifest_sha256,
            artifact_root=artifact_root,
            transient_root=transient_root,
            now_utc=now_utc,
            pause_signal=pause_signal,
        )


def load_frozen_learning_runtime() -> FormalRuntimeBindings:
    """Load frozen static pins plus current sidecar for fresh learning probes.

    No suite is planned or expanded here, and no scenario assets are read.
    Catalog metadata remains bound to its exact frozen bytes. The historical
    formal sidecar admission is not transferred to the current sidecar. Fresh
    selected-task validation, phase evidence and dispatch admission remain
    required by their existing callers.
    """

    return load_learning_production_runtime_metadata_base(
        historical_gateway_sidecar_source_sha256=(
            _FROZEN_STATIC_RUNTIME_SIDECAR_SHA256
        ),
    )


def prepare_learning_production(
    *,
    fresh_runtime_evidence_bytes: tuple[bytes, ...],
    created_at_utc: datetime,
    now_utc: datetime,
    runtime: FormalRuntimeBindings | None = None,
    plan_id: str = LEARNING_PRODUCTION_PLAN_ID,
    randomization_seed: int = LEARNING_PRODUCTION_RANDOMIZATION_SEED,
) -> PreparedLearningProduction:
    """Build exact bytes only after all four current live phase seals exist."""

    if type(fresh_runtime_evidence_bytes) is not tuple:
        raise TypeError("fresh_runtime_evidence_bytes must be a tuple")
    evidence = tuple(
        decode_learning_fresh_runtime_evidence(item)
        for item in fresh_runtime_evidence_bytes
    )
    expected_keys = tuple(
        (agent, phase)
        for agent in ("claude-code", "codex")
        for phase in LearningWorkPhase
    )
    if tuple((item.coding_agent_id, item.phase) for item in evidence) != expected_keys:
        raise ValueError("fresh runtime evidence must exactly cover Claude/Codex phases")
    selected_runtime = load_frozen_learning_runtime() if runtime is None else runtime
    if type(selected_runtime) is not FormalRuntimeBindings:
        raise ValueError("runtime must be exact FormalRuntimeBindings")
    suite_bytes = LEARNING_SUITE_PATH.read_bytes()
    expanded = expand_benchmark_suite(LEARNING_SUITE_PATH, SCENARIO_STORE_PATH)
    long_expanded = expand_benchmark_suite(LONG_SUITE_PATH, SCENARIO_STORE_PATH)
    evaluator_catalog = load_evaluator_catalog(
        EVALUATOR_CATALOG_PATH,
        expanded_suite=long_expanded,
    )
    construction = selected_runtime.execution_environment_runtime.construction_spec
    evaluator = construction.evaluator
    if type(evaluator) is not ExecutionEvaluatorCatalogBinding:
        raise ValueError("learning-v1 requires the frozen evaluator catalog")
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        evaluator_catalog=evaluator_catalog,
        runtime_bindings=build_learning_runtime_bindings(
            fresh_runtime_evidence_bytes=fresh_runtime_evidence_bytes,
            construction_spec=construction,
        ),
        plan_id=plan_id,
        randomization_seed=randomization_seed,
    )
    protocol_bytes = encode_learning_protocol_manifest(protocol)
    manifest = build_learning_production_manifest(
        protocol_manifest_bytes=protocol_bytes,
        agent_adapters=canonical_learning_agent_adapter_bindings(),
        evaluator_adapter=canonical_learning_evaluator_adapter_binding(construction),
        execution_adapter=canonical_learning_execution_adapter_binding(),
        fresh_runtime_evidence_bytes=fresh_runtime_evidence_bytes,
        created_at_utc=created_at_utc,
        now_utc=now_utc,
    )
    encoded = encode_learning_production_manifest(manifest)
    return PreparedLearningProduction(
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=selected_runtime,
        manifest=manifest,
        manifest_bytes=encoded,
        manifest_sha256=hashlib.sha256(encoded).hexdigest(),
    )


def load_learning_runtime_evidence_directory(directory: Path) -> tuple[bytes, ...]:
    """Read the four canonical safe evidence files, never provider payloads."""

    if not isinstance(directory, Path) or not directory.is_dir() or directory.is_symlink():
        raise ValueError("evidence directory must be an exact real directory")
    encoded = []
    for agent in ("claude-code", "codex"):
        for phase in LearningWorkPhase:
            path = directory / f"{agent}-{phase.value}.json"
            if not path.is_file() or path.is_symlink():
                raise ValueError("fresh runtime evidence file is unavailable")
            value = path.read_bytes()
            if not value or len(value) > _MAX_EVIDENCE_BYTES:
                raise ValueError("fresh runtime evidence file size is invalid")
            evidence = decode_learning_fresh_runtime_evidence(value)
            if evidence.coding_agent_id != agent or evidence.phase is not phase:
                raise ValueError("fresh runtime evidence file identity drifted")
            encoded.append(value)
    return tuple(encoded)


def write_learning_production_manifest(
    prepared: PreparedLearningProduction,
    *,
    destination: Path,
) -> None:
    """Exclusively create one exact manifest; never overwrite authorization bytes."""

    if type(prepared) is not PreparedLearningProduction:
        raise TypeError("prepared must be PreparedLearningProduction")
    if not isinstance(destination, Path) or destination.exists() or destination.is_symlink():
        raise ValueError("destination must be a new exact Path")
    destination.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(destination, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(prepared.manifest_bytes)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(descriptor)
