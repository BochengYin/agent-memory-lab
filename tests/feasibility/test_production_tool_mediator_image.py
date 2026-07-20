from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import pytest

from tools.production_runtime_image.build import prepare_build_context
from tools.production_runtime_image.check import (
    SCHEMA_VERSION,
    docker_fixture_available,
    run_check,
)
from tools.production_runtime_image.constants import (
    AI_WIKI_ARCHIVE_SHA256,
    DEFAULT_IMAGE_TAG,
    TARGET_PLATFORM,
)

DEFAULT_AI_WIKI_REPOSITORY = Path.home() / "AI Project" / "ai-wiki-toolkit"
AI_WIKI_REPOSITORY = Path(
    os.environ.get("AGENT_MEMORY_LAB_AI_WIKI_REPOSITORY", DEFAULT_AI_WIKI_REPOSITORY)
)


@pytest.mark.skipif(
    not (AI_WIKI_REPOSITORY / ".git").exists(),
    reason="requires the local exact AI Wiki Git object database",
)
def test_build_context_uses_the_exact_git_archive_not_worktree_files(tmp_path: Path) -> None:
    context = tmp_path / "context"

    harness_sha256 = prepare_build_context(
        ai_wiki_repository=AI_WIKI_REPOSITORY,
        output_root=context,
    )

    archive = context / "ai-wiki-toolkit-b6607b0.tar"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == AI_WIKI_ARCHIVE_SHA256
    assert len(harness_sha256) == 64
    assert (context / "harness-source-manifest.json").is_file()
    assert not (context / ".git").exists()


def _real_docker_fixture_available() -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="aml-production-tool-fixture-") as directory:
            return docker_fixture_available(Path(directory), image=DEFAULT_IMAGE_TAG)
    except OSError:
        return False


@pytest.mark.skipif(
    not _real_docker_fixture_available(),
    reason="requires Docker and the locally built pinned production Agent image",
)
def test_real_docker_agent_can_only_reach_ai_wiki_through_exact_mediator_prefixes() -> None:
    with tempfile.TemporaryDirectory(prefix="aml-production-tool-real-") as directory:
        evidence = run_check(Path(directory), image=DEFAULT_IMAGE_TAG)

    assert evidence.schema_version == SCHEMA_VERSION
    assert evidence.image_platform == TARGET_PLATFORM
    assert len(evidence.image_content_id.removeprefix("sha256:")) == 64
    assert all(evidence.checks.values())
