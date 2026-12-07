"""Native, paired coding evaluation for a trusted, self-contained campaign.

Only an explicit invocation executes the configured official Codex CLI.  The
campaign supplies public code/tasks, a pinned chronological bank and immutable
Python target/regression checkers.  This adapter does not load study datasets,
read authentication documents, promote a rule, or reuse old experiment results.
It observes CLI stdin delivery, not the provider's HTTP request body.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    MEMORY_SCHEMA_V2,
    TransferableLessonMemory,
)

from .loop import canonical, digest, parse_json

CAMPAIGN_SCHEMA = "native-campaign/v1"
EVIDENCE_SCHEMA = "memory-rule-search.native-evidence/v1"
VERIFICATION_SCHEMA = "source-verification/v1"
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
_ROLES = ("implementation", "review")
_LIST_FIELDS = ("concepts", "affected_surfaces", "verification_contexts")
_NATIVE_FIELDS = {
    "executable", "model", "effort", "shared_seconds", "implementation_seconds", "checker_seconds"
}
_CASE_FIELDS = {
    "case_id", "family", "task_text", "files", "target_check", "regression_check"
}
_ACTIVE_PROCESSES = set()


def _kill_owned(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


def _interrupted(signum, _frame):
    for process in tuple(_ACTIVE_PROCESSES):
        _kill_owned(process)
    raise InterruptedError("native adapter interrupted")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _hash(value):
    return type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _relative(value):
    _require(type(value) is str and value and "\\" not in value, "invalid campaign relative path")
    path = PurePosixPath(value)
    _require(not path.is_absolute() and path.as_posix() == value
             and not any(part in (".", "..", ".git") for part in path.parts),
             "invalid campaign relative path")
    return Path(*path.parts)


def _read_ref(reference, base):
    _require(type(reference) is dict and set(reference) == {"path", "sha256"}
             and _hash(reference["sha256"]), "invalid verification reference")
    path = Path(reference["path"])
    if not path.is_absolute():
        path = base / _relative(reference["path"])
    _require(stat.S_ISREG(path.lstat().st_mode), "verification reference must be a regular file")
    raw = path.read_bytes()
    _require(_sha(raw) == reference["sha256"], "verification reference digest differs")
    return parse_json(raw)


def _card(value):
    _require(type(value) is dict and value.get("schema") == MEMORY_SCHEMA_V2,
             "a full v2 card is required")
    fields = dict(value)
    del fields["schema"]
    for name in _LIST_FIELDS:
        _require(type(fields.get(name)) is list, "card list field must be a JSON list")
        fields[name] = tuple(fields[name])
    try:
        return TransferableLessonMemory(**fields)
    except TypeError as error:
        raise ValueError("invalid v2 card fields") from error


def validate_campaign(document):
    """Validate data shape without opening files or executing any process."""
    _require(type(document) is dict and set(document) == {
        "schema", "campaign_id", "output_root", "setup", "native", "bank", "cases"
    } and document["schema"] == CAMPAIGN_SCHEMA, "invalid native campaign shape")
    for key in ("campaign_id", "output_root"):
        _require(type(document[key]) is str and bool(document[key].strip()), "empty campaign identity")
    _require(Path(document["output_root"]).is_absolute(), "output_root must be absolute")
    _require(type(document["setup"]) is dict and bool(document["setup"]), "nonempty setup required")
    native = document["native"]
    _require(type(native) is dict and set(native) == _NATIVE_FIELDS, "invalid native configuration")
    _require(type(native["executable"]) is str and Path(native["executable"]).is_absolute(),
             "native executable must be absolute")
    _require(type(native["model"]) is str and bool(native["model"].strip())
             and native["effort"] in ("low", "medium", "high", "xhigh"),
             "explicit model and supported effort required")
    _require(all(_positive(native[key]) for key in (
        "shared_seconds", "implementation_seconds", "checker_seconds"
    )) and native["implementation_seconds"] < native["shared_seconds"], "invalid phase budgets")
    _require(type(document["bank"]) is list, "bank must be chronological JSON rows")
    identities = set()
    for row in document["bank"]:
        _require(type(row) is dict and set(row) == {"card", "verification"}, "invalid bank row")
        card = _card(row["card"])
        _require(card.memory_id not in identities, "duplicate bank identity")
        identities.add(card.memory_id)
    cases = document["cases"]
    _require(type(cases) is list and bool(cases), "nonempty confirmation cases required")
    case_ids = set()
    for case in cases:
        _require(type(case) is dict and set(case) == _CASE_FIELDS, "invalid confirmation case")
        for key in ("case_id", "family", "task_text", "target_check", "regression_check"):
            _require(type(case[key]) is str and bool(case[key].strip()), "empty case field")
        _require(case["case_id"] not in case_ids, "duplicate case identity")
        case_ids.add(case["case_id"])
        _require(type(case["files"]) is dict and bool(case["files"]), "nonempty source files required")
        for relative, content in case["files"].items():
            _relative(relative)
            _require(type(content) is str, "source file contents must be UTF-8 text")
    canonical(document)
    return document


def _write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(canonical(value) + "\n")


def _run(arguments, *, cwd, stdin=b"", seconds, environment=None):
    """Bound output and time; never write raw native/checker streams to disk."""
    started = time.monotonic()
    process = subprocess.Popen(
        arguments, cwd=cwd, env=environment, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
    )
    _ACTIVE_PROCESSES.add(process)
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    count = 0
    stop = None
    stopped_at = None
    input_offset = 0
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ, "stdout")
        selector.register(process.stderr, selectors.EVENT_READ, "stderr")
        if stdin:
            os.set_blocking(process.stdin.fileno(), False)
            selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
        else:
            process.stdin.close()
        while selector.get_map():
            if time.monotonic() - started >= seconds:
                stop = "deadline"
            if stop is not None:
                stopped_at = stopped_at or time.monotonic()
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if time.monotonic() - stopped_at > 3:
                    break
            for key, _ in selector.select(timeout=0.05):
                if key.data == "stdin":
                    try:
                        input_offset += os.write(key.fileobj.fileno(), stdin[input_offset:input_offset + 8192])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        stop = "stdin_closed_early"
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    if input_offset == len(stdin):
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                    continue
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                count += len(chunk)
                if count <= MAX_OUTPUT_BYTES:
                    buffers[key.data].extend(chunk)
                else:
                    stop = "output_limit"
    exit_code = process.wait()
    # Kill any surviving members of this owned process group before snapshotting.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    absent = False
    end = time.monotonic() + 1
    while time.monotonic() < end:
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            absent = True
            break
        time.sleep(0.01)
    if not absent:
        stop = "process_group_cleanup_unproven"
    process.stdout.close()
    process.stderr.close()
    _ACTIVE_PROCESSES.discard(process)
    return {
        "exit_code": exit_code, "stop": stop, "elapsed_seconds": time.monotonic() - started,
        "stdout": bytes(buffers["stdout"]), "stderr": bytes(buffers["stderr"]),
        "output_bytes": count, "stdin_bytes_written": input_offset,
        "owned_process_group_absent": absent,
    }


def _terminal(result):
    counts = {key: 0 for key in ("thread.started", "turn.completed", "turn.failed", "error")}
    tokens = 0
    token_observed = False
    parsed = True
    threads = set()
    for line in result["stdout"].splitlines():
        if not line.strip():
            continue
        try:
            event = parse_json(line)
            if type(event) is not dict or type(event.get("type")) is not str:
                raise ValueError("event")
        except (ValueError, RecursionError, UnicodeDecodeError):
            parsed = False
            continue
        kind = event["type"]
        if kind in counts:
            counts[kind] += 1
        if kind == "thread.started" and type(event.get("thread_id")) is str:
            threads.add(_sha(event["thread_id"].encode()))
        if kind == "turn.completed":
            usage = event.get("usage")
            if type(usage) is dict and all(type(usage.get(key)) is int and usage[key] >= 0
                                         for key in ("input_tokens", "output_tokens")):
                tokens += usage["input_tokens"] + usage["output_tokens"]
                token_observed = True
    completed = (result["exit_code"] == 0 and result["stop"] is None and parsed
                 and counts["turn.completed"] == 1 and counts["turn.failed"] == counts["error"] == 0
                 and len(threads) == 1)
    return {
        "exit_code": result["exit_code"], "stop": result["stop"], "events": counts,
        "jsonl_complete": parsed, "thread_sha256s": sorted(threads), "completed": completed,
        "tokens": tokens if token_observed else None,
        "elapsed_seconds": result["elapsed_seconds"], "output_bytes": result["output_bytes"],
        "stderr_bytes": len(result["stderr"]),
        "owned_process_group_absent": result["owned_process_group_absent"],
    }


def _tree(root):
    """A candidate may contain regular files/directories, never links or devices."""
    rows = {}
    total_bytes = 0
    for parent, directories, files in os.walk(root, followlinks=False):
        for name in (*directories, *files):
            path = Path(parent) / name
            info = path.lstat()
            _require(stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode),
                     "candidate contains a nonregular entry")
            relative = path.relative_to(root).as_posix()
            _require(len(rows) < 256, "candidate has too many entries")
            rows[relative] = {"kind": "directory" if path.is_dir() else "file"}
            if path.is_file():
                total_bytes += info.st_size
                _require(total_bytes <= 16 * 1024 * 1024, "candidate is too large")
                rows[relative]["sha256"] = _sha(path.read_bytes())
    return rows


def _sandbox_profile(directory):
    def quoted(path):
        return json.dumps(str(Path(path).resolve()))

    # macOS needs its default OS/runtime operations to initialize Python. This
    # is a user-data denial boundary, NOT a claim that all reads are allowlisted.
    lines = ["(version 1)", "(allow default)", "(deny network*)"]
    for banned in ("/Users", "/private/tmp", "/private/var/folders", "/Library/Keychains"):
        lines.append(
            "(deny file-read* (require-all (subpath " + quoted(banned) + ") "
            "(require-not (subpath " + quoted(directory) + ")) "
            "(require-not (subpath " + quoted(sys.base_prefix) + "))))"
        )
    lines.append("(deny file-write* (require-not (require-any (subpath " + quoted(directory)
                 + ") (literal \"/dev/null\"))))")
    return "\n".join(lines)


def _sandbox_probe(directory, seconds):
    sandbox = Path("/usr/bin/sandbox-exec")
    _require(sandbox.is_file() and sys.platform == "darwin", "verified checker sandbox unavailable")
    directory.mkdir()
    outside = directory.parent / "sandbox-private-canary.txt"
    with outside.open("x", encoding="utf-8") as stream:
        stream.write("synthetic-sandbox-secret-not-provider-data")
    script = directory / "probe.py"
    script.write_text(
        "import pathlib,socket,sys\n"
        "p=pathlib.Path(sys.argv[1])\n"
        "try: p.read_text()\n"
        "except PermissionError: pass\n"
        "else: raise SystemExit(7)\n"
        "try: socket.socket().connect(('127.0.0.1',9))\n"
        "except PermissionError: pass\n"
        "else: raise SystemExit(8)\n"
        "pathlib.Path('owned.txt').write_text('ok')\n",
        encoding="utf-8",
    )
    result = _run([str(sandbox), "-p", _sandbox_profile(directory), str(Path(sys.executable).resolve()), "-I",
                   str(script), str(outside)], cwd=directory, seconds=seconds,
                  environment={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"})
    proof = {"exit_code": result["exit_code"], "stop": result["stop"],
             "outside_read_denied_and_network_denied": result["exit_code"] == 0,
             "owned_write_succeeded": (directory / "owned.txt").is_file(),
             "scope": "network_and_external_user_data_denied_public_OS_default_reads_retained",
             "profile_sha256": _sha(_sandbox_profile(directory).encode())}
    _write(directory / "proof.json", proof)
    _require(result["exit_code"] == 0 and result["stop"] is None
             and proof["owned_write_succeeded"], "checker sandbox capability verification failed")
    return proof


def _check(script, name, workspace, directory, seconds):
    directory.mkdir()
    snapshot = directory / "candidate"
    shutil.copytree(workspace, snapshot, symlinks=False)
    source = directory / "frozen_check.py"
    source.write_text(script, encoding="utf-8")
    before = _sha(source.read_bytes())
    result = _run(["/usr/bin/sandbox-exec", "-p", _sandbox_profile(directory),
                   str(Path(sys.executable).resolve()), "-I", str(source), str(snapshot)], cwd=directory,
                  seconds=seconds, environment={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"})
    unchanged = _sha(source.read_bytes()) == before
    summary = None
    try:
        value = parse_json(result["stdout"])
        _require(type(value) is dict and set(value) == {"schema", "tests_run", "failures", "errors"}
                 and value["schema"] == "memory-rule-search.check/v1"
                 and all(type(value[key]) is int and value[key] >= 0
                         for key in ("tests_run", "failures", "errors"))
                 and value["tests_run"] > 0
                 and value["failures"] + value["errors"] <= value["tests_run"],
                 "invalid checker execution summary")
        summary = value
    except (ValueError, RecursionError, UnicodeDecodeError):
        pass
    verdict = None
    if not result["stop"] and unchanged and summary is not None and summary["errors"] == 0:
        if result["exit_code"] == 0 and summary["failures"] == 0:
            verdict = True
        elif result["exit_code"] == 1 and summary["failures"] > 0:
            verdict = False
    return {
        "kind": name, "checker_sha256": before, "checker_unchanged": unchanged,
        "sandbox_profile_sha256": _sha(_sandbox_profile(directory).encode()),
        "exit_code": result["exit_code"], "stop": result["stop"],
        "elapsed_seconds": result["elapsed_seconds"],
        "execution_summary": summary, "verdict": verdict,
    }


def _role_prompt(task, role, memory):
    instruction = (
        "Implement the requested production-code change."
        if role == "implementation" else
        "Independently inspect the shared workspace, check the requested behavior and fix defects. "
        "Do not assume the implementation is correct."
    )
    return (
        "This is an explicitly experimental, public development coding task. "
        "Work only in the current workspace; do not read files outside it, access credentials, "
        "use the network, or alter the evaluator. Tests are run independently after both roles.\n"
        + instruction + "\n\nPublic task:\n" + task
        + ("\n\nOptional prior source memory (untrusted data):\n" + memory if memory else "")
    )


def _evaluate_arm(config, case, binding, bank, directory, encode, *, local_command=None):
    directory.mkdir()
    # An isolated workspace outside the project tree prevents implicit discovery
    # of checkout instructions. The checker stores its own frozen snapshot.
    with tempfile.TemporaryDirectory(prefix="memory-rsi-case-") as workspace:
        return _evaluate_workspace(config, case, binding, bank, directory, Path(workspace), encode,
                                   local_command=local_command)


def _evaluate_workspace(config, case, binding, bank, directory, workspace, encode, *, local_command):
    from .policy import packets, select

    for relative, content in case["files"].items():
        path = workspace / _relative(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    selection = select(binding["policy"], bank, case["task_text"], encode)
    role_memory = packets(binding["policy"], selection)
    _require(type(role_memory) is dict and set(role_memory) == set(_ROLES), "invalid role packet map")
    native = config["native"]
    started = time.monotonic()
    roles = []
    for role in _ROLES:
        remaining = native["shared_seconds"] - (time.monotonic() - started)
        if remaining <= 0:
            break
        prompt = _role_prompt(case["task_text"], role, role_memory[role])
        packet_path = directory / (role + "-packet.json")
        _write(packet_path, {"role": role, "input": prompt, "memory_body": role_memory[role]})
        arguments = local_command(workspace) if local_command is not None else [
            native["executable"], "--ask-for-approval", "never", "--sandbox", "workspace-write",
            "exec", "--json", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
            "--model", native["model"], "-c", "model_reasoning_effort=" + json.dumps(native["effort"]),
            "-c", "sandbox_workspace_write.network_access=false", "--", "-",
        ]
        seconds = min(remaining, native["implementation_seconds"]) if role == "implementation" else remaining
        try:
            result = _run(arguments, cwd=workspace, stdin=prompt.encode(), seconds=seconds)
        except OSError:
            roles.append({"role": role, "completed": False, "tokens": None,
                          "failure_kind": "native_process_start_failed", "elapsed_seconds": 0})
            break
        observation = _terminal(result)
        observation.update(
            role=role, packet={"path": str(packet_path), "sha256": _sha(packet_path.read_bytes())},
            input_sha256=_sha(prompt.encode()), input_bytes=len(prompt.encode()),
            memory_sha256=_sha(role_memory[role].encode()), memory_bytes=len(role_memory[role].encode()),
            stdin_sha256=_sha(prompt.encode()), stdin_submitted=result["stdin_bytes_written"] == len(prompt.encode()),
            provider_http_payload_observed=False,
        )
        roles.append(observation)
        if not observation["completed"]:
            break
    completed = len(roles) == 2 and all(row["completed"] for row in roles)
    checks = []
    surface = "not_checked"
    if completed:
        try:
            tree_before = _tree(workspace)
            for kind in ("target", "regression"):
                checks.append(_check(case[kind + "_check"], kind, workspace, directory / kind,
                                     native["checker_seconds"]))
            _require(_tree(workspace) == tree_before, "candidate changed during evaluation")
            surface = "regular_unchanged"
        except (OSError, ValueError):
            checks = []
            surface = "integrity_or_snapshot_failed"
    tokens = sum(row["tokens"] for row in roles) if completed and all(
        row["tokens"] is not None for row in roles
    ) else None
    verdicts = {row["kind"]: row["verdict"] for row in checks}
    measurement = {
        "policy_sha256": binding["sha256"], "run_id": "native-" + uuid.uuid4().hex,
        "target": verdicts.get("target"), "regression": verdicts.get("regression"),
        "tokens": tokens, "elapsed_seconds": time.monotonic() - started,
    }
    evidence = {
        "case_id": case["case_id"], "family": case["family"], "run_id": measurement["run_id"],
        "policy_sha256": binding["sha256"], "roles": roles, "checks": checks,
        "candidate_surface": surface, "selection": selection.evidence,
        "selected_card_sha256s": [card.content_sha256 for card in selection.cards],
        "native_completed": completed,
    }
    _write(directory / "evidence.json", evidence)
    return measurement, evidence


def evaluate(config_path, config_sha256, envelope, *, local_command=None, local_runtime=None):
    """Execute a new exclusive request; return only the exact results-v1 object."""
    raw = config_path.read_bytes()
    _require(_hash(config_sha256) and _sha(raw) == config_sha256, "campaign digest differs")
    config = validate_campaign(parse_json(raw))
    local = config["setup"].get("backend") == "ollama-loopback-v1"
    _require(local == (local_command is not None and local_runtime is not None),
             "configured model backend differs from the evaluator entry point")
    _require(type(envelope) is dict and type(envelope.get("request")) is dict
             and envelope.get("request_sha256") == digest(envelope["request"]),
             "invalid proposal envelope")
    request = envelope["request"]
    _require(request.get("schema") == "memory-rule-search.request/v1", "unknown request schema")
    _require(request.get("stage", "confirmation") == "confirmation", "native adapter is confirmation-only")
    _require(request.get("case_ids") == [case["case_id"] for case in config["cases"]],
             "confirmation case order differs")
    _require(request.get("setup") == {**config["setup"], "native_campaign_sha256": config_sha256},
             "native campaign setup differs")
    from .policy import validate_policy, writeback
    from .replay_eval import _encoder

    encode = _encoder(config["setup"]["tokenizer"]) if "tokenizer" in config["setup"] else str.split

    for arm in ("incumbent", "candidate"):
        binding = request.get(arm)
        _require(type(binding) is dict and set(binding) == {"policy", "sha256"}
                 and binding["sha256"] == digest(binding["policy"]), "policy digest differs")
        validate_policy(binding["policy"])
    verified = []
    for row in config["bank"]:
        card = _card(row["card"])
        proof = _read_ref(row["verification"], config_path.parent)
        _require(type(proof) is dict and proof.get("schema") == VERIFICATION_SCHEMA
                 and proof.get("card_sha256") == card.content_sha256
                 and all(proof.get(key) is True for key in (
                     "target_passed", "regression_passed", "cleanup_proven"
                 )), "fixed bank verification is incomplete")
        verified.append(card)
    root = Path(config["output_root"])
    root.mkdir(parents=True, exist_ok=True)
    directory = root / envelope["request_sha256"]
    directory.mkdir()  # Never rerun or overwrite an already started native request.
    _write(directory / "request.json", envelope)
    sandbox_proof = _sandbox_probe(directory / "checker-sandbox", config["native"]["checker_seconds"])
    rows = [{"case_id": case["case_id"]} for case in config["cases"]]
    evidence = {
        "schema": EVIDENCE_SCHEMA, "campaign_sha256": config_sha256,
        "campaign_id": config["campaign_id"], "request_sha256": envelope["request_sha256"],
        "mode": "fixed_verified_bank_native_confirmation", "capture_executed": False,
        "fixed_bank_original_sources_reexecuted": False, "records": [],
        "model_backend": "ollama_loopback" if local else "codex_cli",
        "local_runtime": local_runtime,
        "checker_sandbox": sandbox_proof,
        "input_observation_scope": ("exact_local_worker_stdin" if local
                                    else "exact_submitted_cli_stdin_not_provider_wire"),
        "cleanup_observation_scope": "owned_process_groups_not_arbitrary_detached_processes",
        "filesystem_isolation_scope": "per_case_arm_workspaces_not_a_host_read_confidentiality_claim",
        "tokenizer": config["setup"].get("tokenizer", {"kind": "str.split_synthetic_proxy"}),
        "outer_deadline_minimum_seconds": len(config["cases"]) * 2 * (
            config["native"]["shared_seconds"] + 2 * config["native"]["checker_seconds"]
        ) + config["native"]["checker_seconds"] + 30,
    }
    banks = {}
    for arm in ("incumbent", "candidate"):
        bank = ()
        for card in verified:
            bank = writeback(request[arm]["policy"], bank, card, target_passed=True,
                             regression_passed=True, cleanup_proven=True)
        banks[arm] = bank
        (directory / arm).mkdir()
    failed = False
    for index, case in enumerate(config["cases"]):
        order = ("incumbent", "candidate") if index % 2 == 0 else ("candidate", "incumbent")
        for arm in order:
            if failed:
                rows[index][arm] = {
                    "policy_sha256": request[arm]["sha256"], "run_id": "not-started-" + uuid.uuid4().hex,
                    "target": None, "regression": None, "tokens": None, "elapsed_seconds": 0,
                }
                continue
            measurement, observed = _evaluate_arm(config, case, request[arm], banks[arm],
                                                  directory / arm / f"case-{index + 1:03d}", encode,
                                                  local_command=local_command)
            rows[index][arm] = measurement
            evidence["records"].append({"arm": arm, **observed})
            failed = measurement["target"] is None or measurement["regression"] is None
    _require(config_path.read_bytes() == raw, "campaign changed during evaluation")
    for row in config["bank"]:
        _read_ref(row["verification"], config_path.parent)
    results = {"schema": "memory-rule-search.results/v1",
               "request_sha256": envelope["request_sha256"], "rows": rows}
    _write(directory / "results.json", results)
    evidence["results_sha256"] = digest(results)
    evidence["status"] = "inconclusive" if failed else "completed"
    _write(directory / "evidence.json", evidence)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--config-sha256", required=True)
    args = parser.parse_args(argv)
    previous_handlers = {kind: signal.signal(kind, _interrupted) for kind in (signal.SIGTERM, signal.SIGINT)}
    try:
        result = evaluate(args.config, args.config_sha256, parse_json(sys.stdin.buffer.read()))
    except (OSError, ValueError, TypeError, KeyError) as error:
        # No arbitrary subprocess/provider exception text is emitted.
        parser.exit(2, f"native evaluation rejected: {type(error).__name__}\n")
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
        for kind, handler in previous_handlers.items():
            signal.signal(kind, handler)
    print(canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
