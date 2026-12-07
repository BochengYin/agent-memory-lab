"""Evaluate memory selection on pinned public tasks and historical card banks."""

from __future__ import annotations

import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    read_transferable_memory_card,
)

from .loop import SUITE_SCHEMA, digest, parse_json
from .policy import packets, select, writeback


def _read_pin(path, sha256):
    content = Path(path).read_bytes()
    if hashlib.sha256(content).hexdigest() != sha256:
        raise ValueError(f"input digest differs: {path}")
    return content


def _encoder(ref):
    lock = parse_json(_read_pin(**ref))
    if version(lock["package"]) != lock["version"]:
        raise ValueError("tokenizer version differs")
    cache = Path(ref["path"]).resolve().parent / "encoding-cache"
    for file in lock["cache_files"]:
        if len(_read_pin(cache / file["filename"], file["sha256"])) != file["bytes"]:
            raise ValueError("tokenizer cache size differs")
    os.environ["TIKTOKEN_CACHE_DIR"] = str(cache)
    import tiktoken

    encoding = tiktoken.get_encoding(lock["encoding"])
    if encoding.n_vocab != lock["n_vocab"]:
        raise ValueError("tokenizer vocabulary differs")
    return encoding.encode_ordinary


def _card(record, card_id):
    root = Path(record["run_dir"]).absolute()
    raw = _read_pin(root / record["relative_path"], record["sha256"])
    if not raw:
        raise ValueError("empty memory card")
    card = read_transferable_memory_card(root, record["relative_path"])
    if card.memory_id != card_id or card.content_sha256 != record["content_sha256"]:
        raise ValueError(f"card identity differs: {card_id}")
    return card


def _observe(policy, available, task_text, applicable, encode):
    bank = ()
    for card in available:
        bank = writeback(policy, bank, card, target_passed=True, regression_passed=True, cleanup_proven=True)
    selection = select(policy, bank, task_text, encode)
    chosen_ids = tuple(card.memory_id for card in selection.cards)
    chosen = set(chosen_ids)
    context = packets(policy, selection)
    token_counts = {role: len(encode(body)) for role, body in context.items()}
    passes_target = bool(applicable & chosen) if applicable else not chosen
    passes_regression = chosen <= applicable
    reasons = {
        "misses": len(applicable - chosen),
        "irrelevant": len(chosen - applicable),
        "budget": int(len(encode(selection.body)) >= 0.9 * policy["proxy_token_budget"]),
        "redundant": len(selection.cards) - len({card.source_task_id for card in selection.cards}),
        "writeback": len(applicable - {card.memory_id for card in bank}),
    }
    return {"target": passes_target, "regression": passes_regression, "tokens": sum(token_counts.values())}, {
        "selected_card_ids": chosen_ids, "packet_tokens": token_counts, "counts": reasons,
    }


def evaluate(proposal):
    request, sha = proposal["request"], proposal["request_sha256"]
    setup = request["setup"]
    cases_requested = request["case_ids"]
    suite = {"schema": SUITE_SCHEMA, "case_ids": cases_requested, "setup": setup}
    if request["stage"] != "development" or digest(request) != sha or digest(suite) != request["suite_sha256"]:
        raise ValueError("development request identity differs")
    if setup.get("kind") != "historical-card-applicability":
        raise ValueError("wrong evaluation kind")
    panel = parse_json(_read_pin(**setup["panel"]))
    labels = parse_json(_read_pin(**setup["labels"]))["cases"]
    cases = {case["id"]: case for case in panel["cases"]}
    if set(cases) != set(labels) or list(cases_requested) != [
        case_id for case_id in cases if not labels[case_id]["uncertain_card_ids"]
    ]:
        raise ValueError("development case labels differ")
    cards = {card_id: _card(ref, card_id) for card_id, ref in panel["cards"].items()}
    encode = _encoder(setup["tokenizer"])
    rows = []
    feedback = {arm: {"cases": {}} for arm in ("incumbent", "candidate")}
    for case_id in cases_requested:
        case = cases[case_id]
        task = _read_pin(**case["task"]).decode("utf-8")
        applicable = set(labels[case_id]["applicable_card_ids"])
        if not applicable <= set(case["card_ids"]):
            raise ValueError(f"invalid label for {case_id}")
        available = tuple(cards[card_id] for card_id in case["card_ids"])
        row = {"case_id": case_id}
        for arm, arm_feedback in feedback.items():
            policy = request[arm]
            if digest(policy["policy"]) != policy["sha256"]:
                raise ValueError(f"invalid policy binding for {arm}")
            scores, trace = _observe(policy["policy"], available, task, applicable, encode)
            row[arm] = {
                **scores, "policy_sha256": policy["sha256"],
                "run_id": f"replay-{sha}-{case_id}-{arm}", "elapsed_seconds": None,
            }
            arm_feedback["cases"][case_id] = {"applicable_card_ids": sorted(applicable), **trace}
            for key, count in trace["counts"].items():
                arm_feedback[key] = arm_feedback.get(key, 0) + count
        rows.append(row)
    return {
        "results": {"schema": "memory-rule-search.results/v1", "request_sha256": sha, "rows": rows},
        "feedback": feedback,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(parse_json(sys.stdin.buffer.read())), ensure_ascii=False, allow_nan=False))
