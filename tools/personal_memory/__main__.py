"""Command-line entry point for scoped personal coding memory."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .delivery_rsi import propose_delivery
from .ranking import RecallPolicy, recall_ranked
from .retrieval import TaskContext, recall, retrieve
from .store import MemoryRecord, PersonalMemoryStore

_MAX_INPUT_BYTES = 1024 * 1024


def _read_json(path: Path) -> object:
    with path.open("rb") as stream:
        data = stream.read(_MAX_INPUT_BYTES + 1)
    if len(data) > _MAX_INPUT_BYTES:
        raise ValueError("JSON input exceeds one MiB")
    return json.loads(data.decode("utf-8"))


def _encoded(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _write_audit(path: Path, value: object) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(_encoded(value))


def _import_v2(path: Path, repository: str, scope: str) -> MemoryRecord:
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
        read_transferable_memory_card,
    )
    from .v2 import from_card

    card = read_transferable_memory_card(path.parent.resolve(strict=True), path.name)
    return from_card(card, repository, scope)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.personal_memory",
        description="Store backed memory and select applicable records for a coding task.",
    )
    parser.add_argument("--store", type=Path, required=True, help="explicit local SQLite file")
    commands = parser.add_subparsers(dest="command", required=True)

    remember = commands.add_parser("remember", help="write a scoped, sourced record")
    remember.add_argument("--record", type=Path, required=True)

    ingest = commands.add_parser("import-v2", help="import a previously admitted, hash-checked card")
    ingest.add_argument("--card", type=Path, required=True)
    ingest.add_argument(
        "--repository", required=True, help="stable ID of the card's source repository"
    )
    ingest.add_argument("--scope", choices=("repository", "transferable"), default="repository")

    candidates = commands.add_parser(
        "candidates", help="produce input for the applicability assessor"
    )
    deliver = commands.add_parser("retrieve", help="emit only cards supported by the assessment")
    for command in (candidates, deliver):
        command.add_argument("--context", type=Path, required=True)
        command.add_argument("--candidate-limit", type=int)
        command.add_argument("--recall-policy", type=Path, help="optional calibrated ranking policy")
        command.add_argument("--mechanism-policy", type=Path,
                             help="explicit policy for ranking, applicability and delivery")
    deliver.add_argument("--assessments", type=Path)
    deliver.add_argument("--limit", type=int, help="maximum delivered records (default 1)")
    deliver.add_argument("--audit", type=Path, help="write details to a separate new file")
    deliver.add_argument("--delivery-proposals", type=Path, help="write RSI limit proposals separately")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    store = PersonalMemoryStore(arguments.store)
    try:
        if arguments.command == "remember":
            record = MemoryRecord.from_dict(_read_json(arguments.record))
            result = {"memory_id": store.remember(record)}
        elif arguments.command == "import-v2":
            record = _import_v2(arguments.card, arguments.repository, arguments.scope)
            result = {"memory_id": store.remember(record)}
        else:
            context = TaskContext.from_dict(_read_json(arguments.context))
            records = store.records()
            supplied_limit = getattr(arguments, "limit", None)
            delivery_limit = supplied_limit if supplied_limit is not None else 1
            if arguments.mechanism_policy:
                from .mechanism_rsi import MechanismPolicy

                if (arguments.recall_policy or arguments.candidate_limit is not None
                        or getattr(arguments, "limit", None) is not None):
                    raise ValueError("mechanism-policy already fixes ranking and limits; omit overrides")
                mechanism = MechanismPolicy.from_dict(_read_json(arguments.mechanism_policy))
                request = mechanism.request(records, context)
                delivery_limit = mechanism.delivery_limit
            elif arguments.recall_policy:
                policy = RecallPolicy.from_dict(_read_json(arguments.recall_policy))
                request = recall_ranked(records, context, policy=policy,
                                        limit=arguments.candidate_limit if arguments.candidate_limit is not None else 8)
            else:
                request = recall(records, context,
                                 limit=arguments.candidate_limit if arguments.candidate_limit is not None else 8)
            if arguments.command == "candidates":
                result = request.judge_input()
            else:
                assessments = _read_json(arguments.assessments) if arguments.assessments else None
                result = retrieve(request, assessments, limit=delivery_limit)
                audit = {"request_sha256": result["request_sha256"], "decisions": result.pop("audit")}
                if arguments.audit:
                    _write_audit(arguments.audit, audit)
                if arguments.delivery_proposals:
                    proposals = propose_delivery(((request, assessments),), current_limit=delivery_limit)
                    _write_audit(arguments.delivery_proposals, proposals)
        sys.stdout.write(_encoded(result))
        return 0
    except (OSError, ValueError) as error:
        sys.stderr.write(f"error: {error}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
