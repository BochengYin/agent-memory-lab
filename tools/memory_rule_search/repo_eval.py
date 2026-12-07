"""Compare two frozen selectors on two public repository regression cases."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import signal
import tempfile
import time

import yaml

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.execution.new_five_public_links import scope_from_core
from tools.rsi_memory_study.five_repo_inventory import load_extension
from tools.rsi_memory_study.multirepo_inventory import ROOT, SCENARIO_ROOT, repo_spec, verify_repo_files
from tools.rsi_memory_study.prepare_multirepo_codex import _public_candidate
from tools.rsi_memory_study.run_sequence import choose_memory

from .loop import digest
from .native_eval import (
    _ACTIVE_PROCESSES, _interrupted, _kill_owned, _role_prompt, _run, _sha,
    _terminal, _write,
)
from .policy import BASE_POLICY, packets, select
from .replay_eval import _encoder


STUDY = ROOT / "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001"
EXTENSION = STUDY / "continuation-005/environment-extension-001.json"
EXTENSION_SHA256 = "3995e29f29941fa7db2755506fec11ff860fff772bd7f5eac130b18ec0ba6731"
DEVELOPMENT = ROOT / "artifacts/memory-rule-search/multidimensional-20261120-001"
ADOPTED = DEVELOPMENT / "native-confirmation-002/adopted-policy.json"
ADOPTED_SHA256 = "7a90b559899db5fcb9b470c017474571be854f26cd864ae0f48d1ef8ba2f8730"
SOLVER = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
MODEL = "gpt-6.2-sol"
EFFORT = "medium"
SOLVER_SECONDS = 900
REVIEW_RESERVE_SECONDS = 240
TEST_SECONDS = 180
CASES = (("pylint", "seq-6506"), ("astropy", "seq-14365"))


def _case(repo, task):
    """Bind the issue and source revision to the sealed public inventory."""
    spec = repo_spec(repo)
    inventory = verify_repo_files(spec)
    scenario = ROOT / SCENARIO_ROOT / spec.scenario_id
    manifest = yaml.safe_load((scenario / "scenario.yaml").read_bytes())
    row = next(row for row in manifest["coding_tasks"] if row["coding_task_id"] == task)
    task_text = (scenario / row["specification_path"]).read_bytes()
    if _sha(task_text) != inventory["public_tasks"][task]:
        raise ValueError("public issue digest differs from the repository inventory")
    source = row["repository_source"]
    if _sha((scenario / source["bundle_path"]).read_bytes()) != source["content_sha256"]:
        raise ValueError("public source bundle digest differs")
    return spec, task_text.decode("utf-8"), {
        "repository": repo,
        "task_id": task,
        "scenario_id": spec.scenario_id,
        "position": row["position"],
        "repository_revision": source["revision"],
        "upstream_revision": source["upstream_revision"],
        "public_bundle_sha256": source["content_sha256"],
        "task_sha256": _sha(task_text),
        "evaluator_image": spec.image_content_id,
        "task_environment_sha256": spec.task_environment_manifest_sha256,
    }


def _checkout(spec, task, path):
    _public_candidate(spec, task, path)
    # Only this fresh checkout is modified. Keep all source files and strip the
    # clone's local object database and origin reference before solver access.
    shutil.rmtree(path / ".git")
    return _tree_sha(spec, path)


def _tree_sha(spec, path):
    core_bytes = (ROOT / spec.task_environment_manifest_path).read_bytes()
    if _sha(core_bytes) != spec.task_environment_manifest_sha256:
        raise ValueError("qualified task environment changed")
    scope = scope_from_core(json.loads(core_bytes))
    return candidate_tree_sha256(path, public_repository_link_scope=scope)


def _new_output(path):
    path = path.absolute()
    study_root = ROOT / "artifacts/memory-rule-search"
    if not path.is_relative_to(study_root) or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("new ordinary output within memory rule search artifacts required")
    path.mkdir(parents=True, exist_ok=False)
    return path


def _run_checks(spec, task, candidate, output):
    from .repo_checks import run_checks

    return run_checks(spec.repo_id, task, candidate, output,
                      extension_manifest=EXTENSION, extension_sha256=EXTENSION_SHA256,
                      evaluation_timeout_seconds=TEST_SECONDS)


def controls(output):
    """Run original target/regression checks on fresh untouched public bases."""
    output = _new_output(output)
    rows = []
    for repo, task in CASES:
        spec, _, info = _case(repo, task)
        with tempfile.TemporaryDirectory(prefix="rsi-public-baseline-") as scratch:
            candidate = Path(scratch) / "repository"
            base_sha = _checkout(spec, task, candidate)
            checks = _run_checks(spec, task, candidate, output / repo)
            if _tree_sha(spec, candidate) != base_sha:
                raise ValueError("untouched base changed during control tests")
        rows.append({**info, "base_tree_sha256": base_sha, "checks": checks})
    receipt = {"rows": rows, "provider_called": False}
    _write(output / "receipt.json", receipt)
    return receipt


def _bindings():
    raw = ADOPTED.read_bytes()
    if _sha(raw) != ADOPTED_SHA256:
        raise ValueError("adopted policy file digest differs")
    winner = json.loads(raw)
    if winner["sha256"] != digest(winner["policy"]):
        raise ValueError("candidate policy binding differs")
    return {"incumbent": {"policy": BASE_POLICY, "sha256": digest(BASE_POLICY)}, "candidate": winner}


def _codec():
    return _encoder({
        "path": "artifacts/memory-probe-v2/tokenizer/tokenizer.lock.json",
        "sha256": "5b192fc96f8b9bde05e0ff5381f6b04e24266adafdb88c29b8153f6638d96971",
    })


def _choose(task_text, bank, bindings):
    encode = _codec()
    selections = {arm: select(binding["policy"], bank, task_text, encode)
                  for arm, binding in bindings.items()}
    old_cards, old_text, _ = choose_memory([{"card": card} for card in bank], task_text, encode)
    old = selections["incumbent"]
    if (old_cards, old_text) != (old.cards, old.body):
        raise ValueError("incumbent payload differs from the historical v2 selector")
    return selections


def _metadata(selection):
    return {
        "cards": [{"id": card.memory_id, "source_task_id": card.source_task_id,
                   "sha256": card.content_sha256} for card in selection.cards],
        "body_sha256": _sha(selection.body.encode("utf-8")),
        "bytes": len(selection.body.encode("utf-8")),
    }


def scope(load_history, bindings):
    """Compute the exact selected card metadata before any native execution."""
    prepared = []
    for repo, task in CASES:
        spec, task_text, info = _case(repo, task)
        cards, lineage = load_history(repo, task)
        choices = _choose(task_text, cards, bindings)
        prepared.append((spec, task_text, {
            **info, "bank": lineage,
            "selection": {arm: _metadata(picked) for arm, picked in choices.items()},
        }, choices))
    return prepared


def _permission_options():
    name = "rsi-public-repo"
    paths = '{":minimal"="read", ":workspace_roots"="write", ' + json.dumps(str(ROOT)) + '="deny"}'
    return [
        "-c", "default_permissions=" + json.dumps(name),
        "-c", f"permissions.{name}.filesystem={paths}",
        "-c", f"permissions.{name}.network.enabled=false",
        "-c", 'web_search="disabled"',
    ]


def _cli(workspace, task_text, role, memory, seconds):
    if not SOLVER.is_file() or not seconds > 0:
        raise ValueError("bundled Codex or role time budget unavailable")
    prompt = _role_prompt(task_text, role, memory).encode("utf-8")
    # The CLI authenticates outside the tool sandbox. Only its tools receive
    # the permission profile, which excludes study evidence and test assets.
    arguments = [
        str(SOLVER), "--ask-for-approval", "never", *_permission_options(), "exec",
        "--json", "--strict-config", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
        "--model", MODEL, "-c", "model_reasoning_effort=" + json.dumps(EFFORT),
        "--", "-",
    ]
    result = _run(arguments, cwd=workspace, stdin=prompt, seconds=seconds)
    terminal = _terminal(result)
    terminal.update(role=role, stdin_submitted=result["stdin_bytes_written"] == len(prompt),
                    stdin_sha256=_sha(prompt), memory_sha256=_sha(memory.encode("utf-8")))
    return terminal


def _arm(output, spec, case, task_text, binding, selection, base_sha):
    output.mkdir()
    _write(output / "request.json", {
        "case": case, "policy": binding, "selection": _metadata(selection), "base_tree_sha256": base_sha,
    })
    task = case["task_id"]
    started = time.monotonic()
    roles = []
    checks = None
    candidate_sha = None
    with tempfile.TemporaryDirectory(prefix="rsi-public-solver-") as scratch:
        workspace = Path(scratch) / "repository"
        if _checkout(spec, task, workspace) != base_sha:
            raise ValueError("solver received a different tree than the control")
        memory = packets(binding["policy"], selection)
        for role in ("implementation", "review"):
            remaining = SOLVER_SECONDS - (time.monotonic() - started)
            cap = SOLVER_SECONDS - REVIEW_RESERVE_SECONDS if role == "implementation" else SOLVER_SECONDS
            if remaining <= 0:
                break
            terminal = _cli(workspace, task_text, role, memory[role], min(remaining, cap))
            roles.append(terminal)
            if not all(terminal[k] for k in ("completed", "stdin_submitted", "owned_process_group_absent")):
                break
        if len(roles) == 2 and all(all(r[k] for k in (
            "completed", "stdin_submitted", "owned_process_group_absent",
        )) for r in roles):
            candidate_sha = _tree_sha(spec, workspace)
            checks = _run_checks(spec, task, workspace, output / "evaluation")
            if _tree_sha(spec, workspace) != candidate_sha:
                raise ValueError("candidate changed after both native roles ended")
    tokens = sum(r["tokens"] for r in roles) if len(roles) == 2 and all(
        type(r["tokens"]) is int for r in roles
    ) else None
    result = {"repository": spec.repo_id, "task_id": task, "policy_sha256": binding["sha256"],
              "selection": _metadata(selection), "roles": roles, "checks": checks,
              "base_tree_sha256": base_sha, "candidate_tree_sha256": candidate_sha,
              "tokens": tokens, "elapsed_seconds": time.monotonic() - started}
    _write(output / "result.json", result)
    return result


def run(output, control_file, control_sha, prepared, bindings, expected_scope_sha):
    control_bytes = control_file.read_bytes()
    if _sha(control_bytes) != control_sha:
        raise ValueError("control receipt changed")
    controls_receipt = json.loads(control_bytes)
    if controls_receipt["provider_called"] is not False or len(controls_receipt["rows"]) != len(CASES):
        raise ValueError("exact provider-free control receipt required")
    controls_by_task = {row["task_id"]: row for row in controls_receipt["rows"]}
    if expected_scope_sha != digest([definition for _, _, definition, _ in prepared]):
        raise ValueError("authorized prompt/card scope changed")
    for _, _, case, _ in prepared:
        recorded = controls_by_task[case["task_id"]]
        if (recorded["checks"].get("target") is not False
                or recorded["checks"].get("regression") is not True
                or not recorded["checks"]["lifecycle"]
                or not all(v is True for v in recorded["checks"]["lifecycle"].values())
                or any(recorded[key] != case[key] for key in (
                    "repository_revision", "task_sha256", "evaluator_image", "task_environment_sha256",
                ))):
            raise ValueError("actual base target FAIL and regression PASS are required")
    output = _new_output(output)
    source_files = ("repo_eval.py", "repo_checks.py", "repo_history.py", "native_eval.py", "policy.py")
    source_dir = Path(__file__).resolve().parent
    source_pins = {name: _sha((source_dir / name).read_bytes()) for name in source_files}

    def require_source():
        if any(_sha((source_dir / name).read_bytes()) != pin for name, pin in source_pins.items()):
            raise ValueError("paired runner source changed")

    _write(output / "request.json", {
        "public_scope_sha256": expected_scope_sha, "control_sha256": control_sha,
        "cases": [case for _, _, case, _ in prepared], "bindings": bindings,
        "model": MODEL, "effort": EFFORT, "solver_seconds": SOLVER_SECONDS,
        "new_source_pins": source_pins,
    })
    rows = []
    for index, (spec, task_text, case, selections) in enumerate(prepared):
        directory = output / spec.repo_id
        directory.mkdir()
        order = ("incumbent", "candidate") if index % 2 == 0 else ("candidate", "incumbent")
        for arm in order:
            require_source()
            result = _arm(directory / arm, spec, case, task_text, bindings[arm], selections[arm],
                          controls_by_task[case["task_id"]]["base_tree_sha256"])
            require_source()
            if result["checks"] and result["checks"]["adapter_sha256"] != source_pins["repo_checks.py"]:
                raise ValueError("actual checker adapter differs from the paired source pin")
            rows.append({"arm": arm, **result})
            if not result["checks"] or any(
                type(result["checks"].get(k)) is not bool for k in ("target", "regression")
            ):
                receipt = {"status": "incomplete", "rows": rows}
                _write(output / "receipt.json", receipt)
                return receipt
    receipt = {"status": "completed", "rows": rows}
    _write(output / "receipt.json", receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("scope")
    sub.add_parser("controls").add_argument("--output", required=True, type=Path)
    native = sub.add_parser("run")
    native.add_argument("--output", required=True, type=Path)
    native.add_argument("--control-receipt", required=True, type=Path)
    native.add_argument("--control-sha256", required=True)
    native.add_argument("--scope-sha256", required=True)
    args = parser.parse_args()
    load_extension(EXTENSION, EXTENSION_SHA256)
    if args.command == "controls":
        result = controls(args.output)
    else:
        from .repo_history import load_history

        bindings = _bindings()
        prepared = scope(load_history, bindings)
        if args.command == "scope":
            cases = [case for _, _, case, _ in prepared]
            result = {"cases": cases, "scope_sha256": digest(cases), "provider_called": False}
        else:
            for kind in (signal.SIGTERM, signal.SIGINT):
                signal.signal(kind, _interrupted)
            try:
                result = run(args.output, args.control_receipt, args.control_sha256,
                             prepared, bindings, args.scope_sha256)
            finally:
                for process in tuple(_ACTIVE_PROCESSES):
                    _kill_owned(process)
    # Progress/credentials/raw output remain within their originating channels.
    print(json.dumps({"status": result.get("status", "complete"), "metadata": result}, sort_keys=True))
    return int(result.get("status") == "incomplete")


if __name__ == "__main__":
    raise SystemExit(main())
