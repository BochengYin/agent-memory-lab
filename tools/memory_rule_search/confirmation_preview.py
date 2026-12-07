"""Local outbound metadata preview; never launches or authorizes confirmation.

Only planned CLI stdin and initial public workspace assets are described. Native
tool results, later edits and the provider's HTTP payload cannot be predicted.
The CLI writes JSON to stdout only; it has no output-directory or run option.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys

from . import native_eval, policy, replay_eval
from .loop import REQUEST_SCHEMA, SUITE_SCHEMA, digest, parse_json, validate_suite
from .outer import OuterSearch

_ROLES = ("implementation", "review")
_READ_LIMIT = 64 * 1024 * 1024
_ROOT = Path(__file__).resolve().parents[2]
_CODE_PATHS = (
    "tools/memory_rule_search/confirmation_preview.py", "tools/memory_rule_search/confirm.py",
    "tools/memory_rule_search/outer.py", "tools/memory_rule_search/native_eval.py",
    "tools/memory_rule_search/policy.py", "tools/memory_rule_search/replay_eval.py",
    "tools/memory_rule_search/loop.py",
    "src/agent_memory_lab/experiment_orchestrator/memory_probe_memory.py",
    "src/agent_memory_lab/experiment_orchestrator/memory_probe_memory_v2.py",
)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _metadata(text):
    raw = text.encode("utf-8")
    return {"sha256": _sha(raw), "bytes": len(raw)}


def _read(path):
    path = Path(path).absolute()
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > _READ_LIMIT:
        raise ValueError("bounded regular metadata input required")
    raw = path.read_bytes()
    after = path.lstat()
    identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    if identity(before) != identity(after) or len(raw) != before.st_size:
        raise ValueError("metadata input changed during read")
    return raw


@contextmanager
def _local_read_only():
    """Fail closed on process/network calls or filesystem writes by dependencies."""
    active = [True]
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
    blocked = {"subprocess.Popen", "os.system", "os.posix_spawn", "os.fork",
        "socket.__new__", "socket.connect", "socket.bind", "socket.getaddrinfo",
        "os.mkdir", "os.remove", "os.rmdir", "os.rename", "os.link", "os.symlink",
        "os.truncate", "os.chmod", "os.chown", "os.utime"}

    def guard(event, args):
        if not active[0]:
            return
        if event in blocked:
            raise ValueError("preview forbids external execution, network and filesystem mutation")
        if event == "open":
            mode, flags = args[1:3]
            if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (type(flags) is int and flags & write_flags):
                raise ValueError("preview forbids filesystem writes")

    old_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.addaudithook(guard)
    try:
        yield
    finally:
        active[0] = False
        sys.dont_write_bytecode = old_bytecode


def _development(path, raw):
    # A closed main-file snapshot avoids opening/mutating a live WAL/SHM ledger.
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("a sealed development ledger without pending journal bytes is required")
    with closing(sqlite3.connect(":memory:")) as db:
        if not hasattr(db, "deserialize"):
            raise ValueError("read-only in-memory ledger snapshots are unavailable")
        db.deserialize(raw)
        db.execute("PRAGMA query_only = ON")
        row = db.execute("SELECT value FROM outer_config WHERE id = 1").fetchone()
        if row is None:
            raise ValueError("development campaign configuration is absent")
        state = OuterSearch(db, parse_json(row[0]), read_only=True).status()
    if state["mode"] != "development_only" or state["pending"] or not state["evaluated_round_count"]:
        raise ValueError("a closed development-only campaign is required")
    baseline = state["rounds"][0]["incumbent_before"]
    winner = state["incumbent"]
    for binding in (baseline, winner):
        if (set(binding) != {"policy", "sha256"} or digest(binding["policy"]) != binding["sha256"]
                or policy.validate_policy(binding["policy"]) != binding["policy"]):
            raise ValueError("development policy binding differs")
    if winner == baseline:
        raise ValueError("development produced no distinct winner")
    return state, baseline, winner


def _preview(development_path, config_path):
    code = [{"code_path": path, "sha256": _sha(raw), "bytes": len(raw)}
        for path in _CODE_PATHS for raw in (_read(_ROOT / path),)]
    state_raw, config_raw = _read(development_path), _read(config_path)
    state, baseline, winner = _development(development_path, state_raw)
    config = native_eval.validate_campaign(parse_json(config_raw))
    config_sha = _sha(config_raw)
    cases = [case["case_id"] for case in config["cases"]]
    previously_scored = {
        row["case_id"] for report in state["rounds"] for trial in report["candidates"]
        for evaluated in (trial["development"],) if evaluated and evaluated["results"]
        for row in evaluated["results"]["rows"]
    }
    if previously_scored.intersection(cases):
        raise ValueError("confirmation reused a development case")
    setup = {**config["setup"], "native_campaign_sha256": config_sha}
    suite = {"schema": SUITE_SCHEMA, "case_ids": cases, "setup": setup}
    validate_suite(suite)
    changes = [{"field": name, "from": baseline["policy"][name], "to": value}
        for name, value in sorted(winner["policy"].items()) if baseline["policy"][name] != value]
    if set(setup.get("unsupported_policy_fields", [])) & {c["field"] for c in changes}:
        raise ValueError("confirmation cannot measure a changed policy field")
    request = {"schema": REQUEST_SCHEMA, "stage": "confirmation", "round": state["evaluated_round_count"],
        "campaign_sha256": state["campaign_sha256"], "suite_sha256": digest(suite), "case_ids": cases,
        "setup": setup, "incumbent": baseline, "candidate": winner, "change": changes,
        "hypothesis": "The frozen development winner improves code outcomes or preserves them at lower cost."}
    verified = []
    for row in config["bank"]:
        card = native_eval._card(row["card"])
        proof = native_eval._read_ref(row["verification"], config_path.parent)
        if (type(proof) is not dict or proof.get("schema") != native_eval.VERIFICATION_SCHEMA
                or proof.get("card_sha256") != card.content_sha256
                or not all(proof.get(k) is True for k in ("target_passed", "regression_passed", "cleanup_proven"))):
            raise ValueError("fixed bank verification is incomplete")
        verified.append(card)
    encode = replay_eval._encoder(setup["tokenizer"]) if "tokenizer" in setup else str.split
    arms = []
    for arm, binding in (("incumbent", baseline), ("candidate", winner)):
        bank = ()
        for card in verified:
            bank = policy.writeback(binding["policy"], bank, card,
                target_passed=True, regression_passed=True, cleanup_proven=True)
        for case in config["cases"]:
            selection = policy.select(binding["policy"], bank, case["task_text"], encode)
            packets = policy.packets(binding["policy"], selection)
            if set(packets) != set(_ROLES):
                raise ValueError("role packet map differs")
            selected = [{"memory_id": card.memory_id, "source_task_id": card.source_task_id,
                "card_content_sha256": card.content_sha256} for card in selection.cards]
            roles = {}
            for role in _ROLES:
                memory = packets[role]
                prompt = native_eval._role_prompt(case["task_text"], role, memory)
                roles[role] = {"planned_cli_stdin": _metadata(prompt),
                    "public_task_component": _metadata(case["task_text"]),
                    "historical_memory_component": _metadata(memory), "memory_proxy_tokens": len(encode(memory)),
                    "historical_card_count": len(selected) if memory else 0,
                    "historical_cards": selected if memory else [],
                    "fixed_checker_full_text_substring_present": any(
                        case[kind + "_check"] in prompt for kind in ("target", "regression")),
                    "data_classes": ["fixed_role_instructions", "public_confirmation_task"]
                        + (["historical_verified_memory_cards_and_application_protocol"] if memory else [])}
            arms.append({"case_id": case["case_id"], "arm": arm, "policy_sha256": binding["sha256"],
                "post_writeback_bank_count": len(bank), "selected_card_count": len(selected), "roles": roles,
                "initial_public_workspace_files": [{"code_path": name, **_metadata(content)}
                    for name, content in sorted(case["files"].items())],
                "not_explicitly_appended_by_role_renderer": {"target_checker": _metadata(case["target_check"]),
                    "regression_checker": _metadata(case["regression_check"])}})
    for row in config["bank"]:
        native_eval._read_ref(row["verification"], config_path.parent)
    if _read(config_path) != config_raw or _read(development_path) != state_raw:
        raise ValueError("preview input changed during calculation")
    if any(_sha(_read(_ROOT / ref["code_path"])) != ref["sha256"] for ref in code):
        raise ValueError("preview code changed during calculation")
    return {"schema": "memory-rule-search.confirmation-outbound-scope-preview/v1",
        "preview_only": True, "execution_authorized": False,
        "development_state": {"sha256": _sha(state_raw), "bytes": len(state_raw),
            "campaign_sha256": state["campaign_sha256"], "evaluated_round_count": state["evaluated_round_count"]},
        "native_config": {"sha256": config_sha, "bytes": len(config_raw)},
        "planned_confirmation_request_sha256": digest(request), "case_ids": cases, "case_count": len(cases),
        "maximum_planned_role_invocations": 2 * 2 * len(cases),
        "planned_roles_assume_no_early_native_stop": True,
        "input_verified_historical_card_count": len(verified),
        "capture_executed": False, "fixed_bank_sources_reexecuted": False,
        "tokenizer_code_path": "replay_eval._encoder" if "tokenizer" in setup else "native_eval.str.split_fallback",
        "policy_sha256s": {"incumbent": baseline["sha256"], "candidate": winner["sha256"]}, "cases": arms,
        "scope_limits": {"provider_http_payload_observed": False,
            "native_tools_can_read_initial_public_workspace_files": True,
            "review_workspace_after_implementation_known": False,
            "generated_code_and_tool_results_not_predicted": True,
            "host_read_confidentiality_proven_by_preview": False},
        "data_classes_not_explicitly_appended_by_role_renderer": ["fixed_target_and_regression_checker_source",
            "verification_documents", "development_feedback_and_verdicts"],
        "historical_memory_is_source_derived_not_current_public_task": True,
        "source_validation_does_not_establish_public_data_classification": True,
        "code_bindings": code,
        "code_paths": ["tools/memory_rule_search/confirm.py:confirm",
            "tools/memory_rule_search/outer.py:OuterSearch.status", "tools/memory_rule_search/native_eval.py:validate_campaign",
            "tools/memory_rule_search/native_eval.py:_card/_read_ref/_role_prompt",
            "tools/memory_rule_search/replay_eval.py:_encoder", "tools/memory_rule_search/policy.py:writeback/select/packets"],
        "models_started": 0, "network_permitted": False, "filesystem_writes_permitted": False}


def preview(development_state: Path, config: Path) -> dict:
    """Return metadata only, with the actual adapter's selection/rendering path."""
    development_state, config = Path(development_state).absolute(), Path(config).absolute()
    old_cache = os.environ.get("TIKTOKEN_CACHE_DIR")
    try:
        with _local_read_only():
            return _preview(development_state, config)
    finally:
        if old_cache is None:
            os.environ.pop("TIKTOKEN_CACHE_DIR", None)
        else:
            os.environ["TIKTOKEN_CACHE_DIR"] = old_cache


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--development-state", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = preview(args.development_state, args.config)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        parser.exit(2, "confirmation preview rejected: metadata validation failed\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
