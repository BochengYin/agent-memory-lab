from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

import agent_memory_lab.experiment_orchestrator.learning_closed_loop_application as application
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_authorization import (
    build_learning_closed_loop_authorization,
    encode_learning_closed_loop_authorization,
)
from tests.unit.test_learning_production_admission import _admitted_manifest


def _authorization() -> tuple[bytes, str]:
    encoded = encode_learning_closed_loop_authorization(
        build_learning_closed_loop_authorization(
            _admitted_manifest(),
            authorization_id="learning-v1-closed-loop-application-test",
        )
    )
    return encoded, hashlib.sha256(encoded).hexdigest()


def test_production_cycle_rejects_bad_outer_grant_before_runtime_or_filesystem(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authorization_bytes, _authorization_sha256 = _authorization()
    runtime_loaded = False

    def load_runtime_forbidden():
        nonlocal runtime_loaded
        runtime_loaded = True
        raise AssertionError("runtime must not load before outer authorization")

    monkeypatch.setattr(
        application,
        "load_frozen_learning_runtime",
        load_runtime_forbidden,
    )
    journal = (tmp_path / "journal").resolve()
    public = (tmp_path / "public").resolve()
    private = (tmp_path / "private").resolve()

    with pytest.raises(ValueError, match="closed-loop authorization is absent"):
        application.run_learning_closed_loop_production_cycle(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256="0" * 64,
            journal_root=journal,
            artifact_cycle_root=public,
            private_cycle_root=private,
        )

    assert runtime_loaded is False
    assert not journal.exists()
    assert not public.exists()
    assert not private.exists()


def test_production_cycle_rejects_overlapping_control_and_private_roots_before_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    monkeypatch.setattr(
        application,
        "load_frozen_learning_runtime",
        lambda: (_ for _ in ()).throw(
            AssertionError("runtime must not load for invalid root topology")
        ),
    )
    shared = (tmp_path / "shared").resolve()

    with pytest.raises(ValueError, match="roots must differ"):
        application.run_learning_closed_loop_production_cycle(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorization_sha256,
            journal_root=shared,
            artifact_cycle_root=shared,
            private_cycle_root=(tmp_path / "private").resolve(),
        )

    assert not shared.exists()


def test_production_cycle_rejects_roots_outside_repository_before_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    monkeypatch.setattr(
        application,
        "load_frozen_learning_runtime",
        lambda: (_ for _ in ()).throw(
            AssertionError("runtime must not load for out-of-repository roots")
        ),
    )

    with pytest.raises(ValueError, match="exact repository root"):
        application.run_learning_closed_loop_production_cycle(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorization_sha256,
            journal_root=(tmp_path / "journal").resolve(),
            artifact_cycle_root=(tmp_path / "public").resolve(),
            private_cycle_root=(tmp_path / "private").resolve(),
        )
