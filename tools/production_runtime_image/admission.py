"""Public, credential-free admission for the pinned production image pair."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
    ContainerDependencyVersion,
    ContainerImageAdmissionRequest,
    ContainerImageRole,
    ContainerToolArtifact,
    inspect_and_admit_container_image,
)
from tools.production_runtime_image.constants import (
    AI_WIKI_COMMIT,
    AI_WIKI_VERSION,
    RAW_TOOL_PATH,
    TARGET_PLATFORM,
)
from tools.production_runtime_image.lock import load_production_image_lock

SCHEMA_VERSION = "agent-memory-lab.production-image-admission/v1"


@dataclass(frozen=True)
class ProductionImageAdmissionEvidence:
    schema_version: str
    agent_image_reference: str
    agent_image_content_id: str
    evaluator_image_reference: str
    evaluator_image_content_id: str
    platform: str
    agent_node_version: str
    evaluator_node_not_installed: bool


def build_production_image_admission_requests() -> tuple[
    ContainerImageAdmissionRequest,
    ContainerImageAdmissionRequest,
]:
    lock = load_production_image_lock()
    artifact_sha256 = lock.ai_wiki_artifact_sha256
    agent_content_id = lock.image_content_id
    evaluator_content_id = lock.evaluator_image_content_id
    agent = ContainerImageAdmissionRequest(
        image_reference=f"agent-memory-lab-runtime@{agent_content_id}",
        expected_platform=TARGET_PLATFORM,
        expected_python_version="3.11.2",
        expected_node_version="v24.15.0",
        expected_cli_versions=(
            ContainerCliVersion(
                "claude",
                PurePosixPath("/usr/local/bin/claude"),
                "2.1.185 (Claude Code)",
            ),
            ContainerCliVersion(
                "codex",
                PurePosixPath("/usr/local/bin/codex"),
                "codex-cli 0.144.1",
            ),
        ),
        expected_dependency_versions=(),
        expected_tools=(
            ContainerToolArtifact(
                executable="aiwiki-toolkit",
                container_path=RAW_TOOL_PATH,
                content_sha256=artifact_sha256,
                version=AI_WIKI_VERSION,
                source_revision=AI_WIKI_COMMIT,
            ),
        ),
        image_role=ContainerImageRole.AGENT,
    )
    evaluator = ContainerImageAdmissionRequest(
        image_reference=f"agent-memory-lab-evaluator@{evaluator_content_id}",
        expected_platform=TARGET_PLATFORM,
        expected_python_version="3.9.25",
        expected_node_version=None,
        expected_cli_versions=(),
        expected_dependency_versions=(
            ContainerDependencyVersion("Flask", "2.3.3"),
            ContainerDependencyVersion("pytest", "6.2.4"),
        ),
        expected_tools=(),
        image_role=ContainerImageRole.EVALUATOR,
    )
    return agent, evaluator


def admit_production_images(client_root: Path) -> ProductionImageAdmissionEvidence:
    agent_request, evaluator_request = build_production_image_admission_requests()
    agent = inspect_and_admit_container_image(
        agent_request,
        docker_client_root=client_root / "agent",
    )
    evaluator = inspect_and_admit_container_image(
        evaluator_request,
        docker_client_root=client_root / "evaluator",
    )
    return ProductionImageAdmissionEvidence(
        schema_version=SCHEMA_VERSION,
        agent_image_reference=agent.image_reference,
        agent_image_content_id=agent.image_content_id,
        evaluator_image_reference=evaluator.image_reference,
        evaluator_image_content_id=evaluator.image_content_id,
        platform=agent.platform,
        agent_node_version=agent.node_version or "",
        evaluator_node_not_installed=evaluator.node_version is None,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--client-root", type=Path, required=True)
    arguments = parser.parse_args()
    evidence = admit_production_images(arguments.client_root)
    print(
        json.dumps(
            asdict(evidence),
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
