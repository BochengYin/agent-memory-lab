"""Fail closed unless the reproducible artifact matches the committed image lock."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--first-artifact", type=Path, required=True)
    parser.add_argument("--second-artifact", type=Path, required=True)
    parser.add_argument("--first-contract", type=Path, required=True)
    parser.add_argument("--second-contract", type=Path, required=True)
    parser.add_argument("--lock", type=Path, required=True)
    arguments = parser.parse_args()

    first = arguments.first_artifact.read_bytes()
    second = arguments.second_artifact.read_bytes()
    first_contract = arguments.first_contract.read_bytes()
    second_contract = arguments.second_contract.read_bytes()
    if first != second or first_contract != second_contract:
        raise SystemExit("AI Wiki artifact construction is not byte-reproducible")
    lock = json.loads(arguments.lock.read_bytes())
    contract = json.loads(first_contract)
    observed = hashlib.sha256(first).hexdigest()
    if (
        lock.get("schema_version") != "agent-memory-lab.production-image-lock/v2"
        or lock.get("ai_wiki_artifact_sha256") != observed
        or contract.get("content_sha256") != observed
        or contract.get("source_revision") != lock.get("ai_wiki_commit")
        or contract.get("source_archive_sha256") != lock.get("ai_wiki_archive_sha256")
        or contract.get("version") != lock.get("ai_wiki_version")
    ):
        raise SystemExit("AI Wiki artifact differs from the committed image lock")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
