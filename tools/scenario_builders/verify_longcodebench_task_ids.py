#!/usr/bin/env python3
"""Re-derive LongCodeBench per-tier task commitments from a pinned ZIP."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from agent_memory_lab._filesystem_safety import copy_verified_regular_file  # noqa: E402
from agent_memory_lab.context_pressure.artifact import (  # noqa: E402
    verify_context_pressure_artifact,
)
from agent_memory_lab.context_pressure.reporting import (  # noqa: E402
    calculate_task_identity_sha256,
)
from agent_memory_lab.context_pressure.validation import (  # noqa: E402
    load_context_pressure_diagnostic,
)


class LongCodeBenchCommitmentError(RuntimeError):
    """The optional authoring dependency or task identity data is invalid."""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnostic", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        import pyarrow as pa
    except ImportError as error:
        raise LongCodeBenchCommitmentError(
            "pyarrow is required only for this offline authoring check"
        ) from error

    diagnostic = load_context_pressure_diagnostic(arguments.diagnostic)
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-longcodebench-author-") as raw:
        sealed = Path(raw) / diagnostic.artifact
        copy_verified_regular_file(
            arguments.artifact,
            sealed,
            expected_sha256=diagnostic.artifact_sha256,
        )
        verify_context_pressure_artifact(diagnostic, sealed)
        derived: list[dict[str, object]] = []
        with zipfile.ZipFile(sealed) as archive:
            for tier in diagnostic.tiers:
                prefix = str(tier.dataset_path)
                state = json.loads(archive.read(f"{prefix}/state.json"))
                identities: list[tuple[str, int]] = []
                for data_file in state["_data_files"]:
                    content = archive.read(f"{prefix}/{data_file['filename']}")
                    table = pa.ipc.open_stream(pa.py_buffer(content)).read_all()
                    instance_ids = table.column("instance_id").to_pylist()
                    file_counts = table.column("num_files").to_pylist()
                    identities.extend(
                        (instance_id, file_count)
                        for instance_id, file_count in zip(
                            instance_ids,
                            file_counts,
                            strict=True,
                        )
                    )
                if len(identities) != diagnostic.tasks_per_tier:
                    raise LongCodeBenchCommitmentError(
                        f"tier {tier.context_tokens} has the wrong row count"
                    )
                if len(set(identities)) != len(identities):
                    raise LongCodeBenchCommitmentError(
                        f"tier {tier.context_tokens} has duplicate row identities"
                    )
                digest = calculate_task_identity_sha256(identities)
                if digest != tier.task_identity_sha256:
                    raise LongCodeBenchCommitmentError(
                        f"tier {tier.context_tokens} task commitment mismatch"
                    )
                derived.append(
                    {
                        "context_tokens": tier.context_tokens,
                        "tasks": len(identities),
                        "task_identity_sha256": digest,
                    }
                )
    print(json.dumps(derived, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
