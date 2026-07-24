"""Credential-free CLI for LongCodeBench artifact verification and result reporting."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from agent_memory_lab.context_pressure.artifact import verify_context_pressure_artifact
from agent_memory_lab.context_pressure.reporting import (
    build_context_pressure_report,
    load_context_pressure_results,
)
from agent_memory_lab.context_pressure.validation import load_context_pressure_diagnostic


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    verify = subparsers.add_parser("verify-artifact")
    verify.add_argument("--diagnostic", type=Path, required=True)
    verify.add_argument("--artifact", type=Path, required=True)
    report = subparsers.add_parser("report")
    report.add_argument("--diagnostic", type=Path, required=True)
    report.add_argument("--artifact", type=Path, required=True)
    report.add_argument("--results", type=Path, required=True)
    arguments = parser.parse_args(argv)
    diagnostic = load_context_pressure_diagnostic(arguments.diagnostic)
    if arguments.command == "verify-artifact":
        inspection = verify_context_pressure_artifact(diagnostic, arguments.artifact)
        payload = {
            "diagnostic_id": inspection.diagnostic_id,
            "artifact_sha256": inspection.artifact_sha256,
            "compressed_bytes": inspection.compressed_bytes,
            "verified_tier_fingerprints": [
                {"context_tokens": tokens, "dataset_fingerprint": fingerprint}
                for tokens, fingerprint in inspection.verified_tier_fingerprints
            ],
        }
    else:
        verify_context_pressure_artifact(diagnostic, arguments.artifact)
        results = load_context_pressure_results(arguments.results, diagnostic)
        payload = build_context_pressure_report(diagnostic, results).to_dict()
    print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
