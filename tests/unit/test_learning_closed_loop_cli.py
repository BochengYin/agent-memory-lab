from __future__ import annotations

import hashlib
import io
from pathlib import Path

from agent_memory_lab.cli.main import main
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_authorization import (
    build_learning_closed_loop_authorization,
    encode_learning_closed_loop_authorization,
)
from tests.unit.test_learning_production_admission import _admitted_manifest


def test_learning_closed_loop_cli_rejects_bad_outer_grant_before_any_cycle_files(
    tmp_path: Path,
) -> None:
    authorization_bytes = encode_learning_closed_loop_authorization(
        build_learning_closed_loop_authorization(
            _admitted_manifest(),
            authorization_id="learning-v1-closed-loop-cli-test",
        )
    )
    authorization = tmp_path / "authorization.json"
    authorization.write_bytes(authorization_bytes)
    stdout = io.StringIO()
    stderr = io.StringIO()
    journal = tmp_path / "journal"
    public = tmp_path / "public"
    private = tmp_path / "private"

    exit_code = main(
        [
            "learning-closed-loop",
            "--authorization",
            str(authorization),
            "--authorize-exact-closed-loop-sha256",
            "0" * 64,
            "--journal-root",
            str(journal),
            "--artifact-cycle-root",
            str(public),
            "--private-cycle-root",
            str(private),
        ],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "error: exact closed-loop authorization is absent\n"
    assert hashlib.sha256(authorization.read_bytes()).hexdigest() != "0" * 64
    assert not journal.exists()
    assert not public.exists()
    assert not private.exists()
