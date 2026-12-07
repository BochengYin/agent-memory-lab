"""Audit an already exited prompt RSI round without importing the native runner."""

from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / "artifacts/memory-rule-search"
CAMPAIGN = ARTIFACTS / "mechanism-rsi-ten-rounds-20261127-001"
ORIGIN = ARTIFACTS / "mechanism-boundary-env-fourcell-20261127-001"
ORIGIN_ENV_SHA = "cdab56934f8bd41f2d510982863bbca05cf1cee2da38ffae37a22bbe9b0cc404"
SCHEMA = "personal-memory/four-cell-environment/v1"
ROLES = ("implementation", "review")
MEMORY_FRAME = "\n\nOptional prior source memory (untrusted data):\n"
TASK_FRAME = "\n\nPublic task:\n"
SHA = re.compile(r"[0-9a-f]{64}\Z")
CONTAINER = re.compile(r"agent-memory-lab-evaluator-[0-9a-f]{32}\Z")
MAX_JSON = 64 * 1024 * 1024
LEGACY_PERSONAL_MEMORY = {"nine_repo_sequence.py", "sequence_roles.py", "sequence_report.py", "ranking.py",
                          "retrieval.py", "store.py", "v2.py"}
LEGACY_V2 = "src/agent_memory_lab/experiment_orchestrator/memory_probe_memory_v2.py"
HELPERS = {"credit_role_v3.py": "8b2e279f3e0b19cbf7bfd4327ff3861ee6c311ebdc123c551b05619b1de75fa4",
           "continue-003.py": "7a61d852fc05461418dc2015e5fc6c7f29ef58a1f1c1c8a6ec95dfa5a33059ae"}


def _require(condition, label):
    if not condition:
        raise ValueError(label)


def _ordinary(path):
    _require(path.is_file() and path.resolve(strict=True) == path, "missing or nonordinary closure file")
    return path


def _digest(path, expected=None):
    with _ordinary(path).open("rb") as stream:
        observed = file_digest(stream, "sha256").hexdigest()
    _require(expected is None or observed == expected, f"closure raw SHA-256 differs for {path.name}")
    return observed


def _read(path, expected=None, *, kind=dict):
    with _ordinary(path).open("rb") as stream:
        raw = stream.read(MAX_JSON + 1)
    _require(len(raw) <= MAX_JSON, "closure metadata exceeds its read bound")
    pin = sha256(raw).hexdigest()
    _require(expected is None or pin == expected, f"closure metadata SHA-256 differs for {path.name}")
    document = json.loads(raw)
    _require(type(document) is kind, "closure metadata has unexpected JSON shape")
    return document, pin


def _relative(path):
    return str(path.relative_to(ROOT))


def _path(value):
    path = ROOT / value
    _require(path.is_relative_to(ROOT) and ".." not in path.parts, "closure reference escapes the project")
    return path


def _ref(path, pin):
    return {"path": _relative(path), "sha256": pin}


def _base_path(key):
    if "/" in key:
        return _path(key)
    if key == "memory_probe_memory_v2.py":
        return ROOT / LEGACY_V2
    directory = "personal_memory" if key in LEGACY_PERSONAL_MEMORY else "memory_rule_search"
    return ROOT / "tools" / directory / key


def _freeze(plan_path, plan, round_dir):
    pins = plan["source_pins"]
    archives, archive_pin = _read(plan_path.parent / "source-archive.json", kind=list)
    _require(len(archives) == len(pins) == 10 and len({row["source"] for row in archives}) == 10,
             "runtime source or raw archive roster differs")
    for row in archives:
        source = _path(row["source"])
        archive = plan_path.parent / "source-archive" / source.name
        _require(row["sha256"] == pins[row["source"]] and _path(row["archive"]) == archive,
                 "raw archive is not bound to the actual plan source")
        _digest(source, row["sha256"])
        _digest(archive, row["sha256"])

    base_ref = plan["base_plan"]
    base, _ = _read(_path(base_ref["path"]), base_ref["sha256"])
    _require(len(base["source_pins"]) == 105 and len(base["control_result_pins"]) == 4,
             "sealed base source or untouched control roster differs")
    for key, pin in base["source_pins"].items():
        _digest(_base_path(key), pin)
    for key, pin in base["control_result_pins"].items():
        _digest(_path(key), pin)
    for name, pin in HELPERS.items():
        _digest(ROOT / "tools/memory_rule_search/_campaign_helpers" / name, pin)

    environment_path = round_dir / "environment/manifest.json"
    origin_path = ORIGIN / "environment/manifest.json"
    _require(plan["environment"] == _ref(environment_path, ORIGIN_ENV_SHA)
             and plan["environment_origin"] == _ref(origin_path, ORIGIN_ENV_SHA),
             "round did not preserve the byte-identical qualified environment")
    _digest(origin_path, ORIGIN_ENV_SHA)
    environment, _ = _read(environment_path, ORIGIN_ENV_SHA)
    runtime = {**environment["file_pins"], **environment["check_sandbox_prefix_absolute_file_pins"]}
    _require(len(runtime) == 378, "qualified runtime file roster differs")
    for path, pin in runtime.items():
        _digest(Path(path), pin)
    capsule = Path(environment["capsule_path"])
    _require(capsule.is_dir() and capsule.resolve() == capsule, "qualified capsule is missing or nonordinary")
    actual = set()
    for path in capsule.rglob("*"):
        _require(not path.is_symlink() and (path.is_file() or path.is_dir()), "unexpected capsule entry")
        if path.is_file():
            actual.add(str(path))
    expected = {path for path in runtime if Path(path).is_relative_to(capsule)}
    _require(actual == expected and len(actual) == 368, "qualified capsule inventory differs")
    for path in map(Path, environment["check_environment_variables"].values()):
        _require(path.is_dir() and path.resolve() == path, "qualified checker directory differs")
    for ref in environment["evidence"].values():
        _digest(_path(ref["path"]), ref["sha256"])
    card = plan["original_card"]
    _digest(_path(card["card_path"]), card["card_raw_sha256"])
    for ref in (plan["authorization"], plan["proposal"], *plan["protocols"].values()):
        _digest(_path(ref["path"]), ref["sha256"])
    return {"runtime_source": len(pins), "source_archives": len(archives), "base_source_and_inputs": 105,
            "untouched_controls": 4, "runtime_files": len(runtime), "capsule_files": len(actual),
            "credit_and_budget_helpers": len(HELPERS), "source_archive_sha256": archive_pin}


def _previous_threads(number):
    history = [ORIGIN / "execution-001"] + [CAMPAIGN / "rounds" / f"round-{i:03d}" / "execution-001"
                                           for i in range(1, number)]
    threads = set()
    for directory in history:
        close, close_pin = _read(directory / "closed.json")
        proof, _ = _read(directory / "controller-closure.json")
        request, request_pin = _read(directory / "request.json")
        _require(close["status"] == "completed" and len(close["cells"]) == 4
                 and proof["closed_sha256"] == close_pin and proof["request_sha256"] == request_pin
                 and proof["plan_sha256"] == close["plan_sha256"] == request["plan_sha256"]
                 and proof["controller_os_exit"] == 0 and proof["owned_absence_verified"] is True
                 and proof["independent_pid_query_empty"] is True,
                 "previous epoch lacks closed session lineage")
        _digest(_path(proof["independent_owned_closure_path"]), proof["independent_owned_closure_sha256"])
        for cell in close["cells"]:
            for role in cell["roles"].values():
                for thread in role["thread_sha256s"]:
                    _require(SHA.fullmatch(thread) and thread not in threads, "previous native session reused")
                    threads.add(thread)
    return threads


def _prompt(plan_cell, role, protocol, exposure, plan_path):
    ref = plan_cell["role_prompt_refs"][role]
    path = plan_path.parent / "prompts" / f"{plan_cell['cell_id']}-{role}.txt"
    _require(_path(ref["path"]) == path, "role preview is not the exact prepared file")
    preview, _ = _read(path, ref["sha256"])
    text = preview["input"]
    header, frame, task = text.partition(TASK_FRAME)
    public, memory_frame, memory = task.partition(MEMORY_FRAME)
    _require(preview["role"] == role and frame and public
             and bool(memory_frame) == (plan_cell["arm"] == "memory")
             and sha256(text.encode()).hexdigest() == exposure["stdin_sha256"]
             and sha256(public.encode()).hexdigest() == plan_cell["case"]["task_sha256"]
             and sha256(memory.encode()).hexdigest() == exposure["sha256"]
             and len(memory.encode()) == exposure["bytes"], "prepared stdin did not bind the exact task and card")
    if protocol:
        _require("\n\nVerification protocol:\n" + protocol + "\n\nCommon execution equipment:\n" in header,
                 "prepared role has a different frozen protocol")
    else:
        _require("\n\nVerification protocol:\n" not in header, "empty protocol unexpectedly rendered")


def _clean_budget(result):
    roles = result["roles"]
    if not roles or result["checks"] is not None or result["candidate_tree_sha256"] is not None:
        return False
    last = roles[-1]
    return (all(row["completed"] is True and row["stop_cause"] is None for row in roles[:-1])
            and last["completed"] is False and last["exit_code"] == -9
            and last["stop"] == last["stop_cause"] == last["local_stop"] == last["original_stop_cause"] == "deadline"
            and last["events"].get("error", 0) == last["events"].get("turn.failed", 0) == 0)


def _audit_cell(execution, plan_cell, audit, plan_path, plan, protocol, threads):
    arm = plan_cell["arm"]
    cell = plan_cell["cell_id"]
    directory = execution / "cells" / cell / "xarray" / arm
    native, case = plan_cell["native_plan"], plan_cell["case"]
    exposure = case["exposure"][arm]
    request, _ = _read(directory / "request.json", audit["request_sha256"])
    result, _ = _read(directory / "result.json", audit["result_sha256"])
    _require(request == {"case_id": case["case_id"], "arm": arm, "exposure": exposure,
                         "policy_sha256": native["policy_sha256s"][arm],
                         "base_tree_sha256": case["base_tree_sha256"]}
             and all(result[key] == value for key, value in request.items())
             and audit["run_id"] == _relative(directory) + ":" + audit["request_sha256"]
             and audit["credit_stop"] is False, "cell request or raw result escaped the frozen arm")
    role_count = len(result["roles"])
    _require(role_count in (1, 2) and set(audit["roles"]) == set(ROLES[:role_count]),
             "registered cell lacks the actual role prefix")
    for role in ROLES:
        _prompt(plan_cell, role, protocol, exposure[role], plan_path)
    checker_processes = []
    for role, terminal in zip(ROLES[:role_count], result["roles"], strict=True):
        evidence = audit["roles"][role]
        raw, _ = _read(directory / f"{role}.json", evidence["receipt_sha256"])
        _require(raw == terminal and raw["role"] == role and raw["provider"] == "codex"
                 and all(raw[key] == value for key, value in plan["model"].items())
                 and raw["stdin_submitted"] is raw["jsonl_complete"] is raw["owned_process_group_absent"] is True
                 and raw["credit_observation"] == "not_observed"
                 and raw["credit_terminal_error_count"] == raw["provider_error_envelope_count"] == 0,
                 "native terminal does not prove a typed clean role invocation")
        delivered = [plan["original_card"]["memory_id"]] if arm == "memory" else []
        _require(raw["stdin_sha256"] == exposure[role]["stdin_sha256"]
                 and raw["memory_sha256"] == exposure[role]["sha256"]
                 and evidence["packet"] == {"memory_ids": delivered, "content_sha256": raw["memory_sha256"]}
                 and raw["thread_sha256s"] == evidence["thread_sha256s"]
                 and (raw["completed"] is not True or len(raw["thread_sha256s"]) == 1),
                 "actual role did not bind its expected stdin, card packet or distinct session")
        for thread in raw["thread_sha256s"]:
            _require(SHA.fullmatch(thread) and thread not in threads, "native thread is not fresh across rounds")
            threads.add(thread)
        journal_path = directory / "verification" / role / "manifest.json"
        reference = audit["validation"][role]["trusted_verification"]
        journal, pin = _read(journal_path, reference["manifest_sha256"])
        _require(journal["service_source_sha256"] == plan["source_pins"]["tools/personal_memory/validation_evidence_v2.py"],
                 "registered checks did not use the frozen validation source")
        for run in journal["runs"]:
            pid, pgid = run["process_pid"], run["process_group_id"]
            _require(type(pid) is type(pgid) is int and pid == pgid and pid > 1
                     and type(run["exit_code"]) is int and run["process_reaped"] is run["process_group_absent"] is True,
                     "registered checker lacks a reaped exact owned group")
            checker_processes.append({"cell_id": cell, "role": role, "run": run["run"], "journal_sha256": pin,
                                      "pid": pid, "pgid": pgid, "recorded_os_exit_code": run["exit_code"]})

    if audit["status"] == "budget_unknown":
        _require(_clean_budget(result) and audit["target"] is audit["regression"] is None
                 and audit["evaluation_receipt_sha256"] is audit["diagnostic_receipt_sha256"] is None
                 and not (directory / "evaluation/request.json").exists(),
                 "budget status cannot supply a formal score")
        return checker_processes, []

    _require(audit["status"] == "scored" and role_count == 2
             and all(row["completed"] is True and row["exit_code"] == 0 and row["stop_cause"] is None
                     for row in result["roles"]), "scored arm does not have two cleanly exited native roles")
    score, score_pin = _read(directory / "evaluation/result.json", audit["evaluation_receipt_sha256"])
    evaluator_request, _ = _read(directory / "evaluation/request.json", audit["evaluation_request_sha256"])
    commitments = {**case["baseline_commitments"], "supplied_candidate_sha256": result["candidate_tree_sha256"]}
    _require(score == result["checks"] and score["commitments"] == evaluator_request["commitments"] == commitments
             and score["target"] is audit["target"] and score["regression"] is audit["regression"]
             and score["repo_id"] == case["repo_id"] and score["task_id"] == case["task_id"]
             and score["adapter_sha256"] == evaluator_request["adapter_sha256"] == native["source_runner_pins"]["repo_checks.py"]
             and score["provider_called"] is evaluator_request["provider_called"] is False
             and score["status"] == "completed" and score["lifecycle"]
             and all(value is True for value in score["lifecycle"].values()),
             "formal T/R is detached from the registered evaluator and candidate")
    records = score["owned_evaluator_cleanup"]
    _require(len(records) == 2, "scored Xarray cell lacks two exact evaluator registrations")
    containers = []
    for record in records:
        _require(CONTAINER.fullmatch(record["name"]) and SHA.fullmatch(record["container_id"])
                 and record["created"] is record["removed"] is record["network_none"] is True,
                 "invalid exact evaluator cleanup registration")
        containers.append({"cell_id": cell, "name": record["name"], "container_id": record["container_id"],
                           "evaluation_receipt_sha256": score_pin})
    return checker_processes, containers


def _process(identifier, *, group=False):
    _require(type(identifier) is int and identifier > 1, "invalid exact owned process identity")
    label = "killpg(0)" if group else "kill(0)"
    try:
        (os.killpg if group else os.kill)(identifier, 0)
    except ProcessLookupError:
        return {"query": label, "result": "ESRCH", "absent": True}
    except PermissionError:
        return {"query": label, "result": "EPERM", "absent": False}
    details = {"query": label, "result": "present", "absent": False}
    if not group:
        identity = subprocess.run(["/bin/ps", "-p", str(identifier), "-o", "pid=,pgid=,lstart=,comm="],
                                  text=True, capture_output=True, timeout=10)
        details["exact_pid_identity"] = {"exit_code": identity.returncode, "pid_pgid_lstart_command": identity.stdout.strip()}
    return details


def _container(name):
    argv = ["docker", "container", "inspect", "--format", "{{.Name}}", name]
    try:
        result = subprocess.run(argv, text=True, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"query": argv, "absent": False, "docker_exit_code": None, "semantics": type(error).__name__}
    errors = {f"{prefix}No such {kind}: {name}" for prefix in ("Error: ", "Error response from daemon: ")
              for kind in ("container", "object")}
    absent = result.returncode == 1 and not result.stdout.strip() and result.stderr.strip() in errors
    return {"query": argv, "absent": absent, "docker_exit_code": result.returncode,
            "semantics": "exact_no_such_container" if absent else "absence_unverified",
            "stdout_bytes": len(result.stdout.encode()), "stderr_sha256": sha256(result.stderr.encode()).hexdigest()}


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode()


def _write_new(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def close_round(round_dir, controller_exec_session, controller_os_exit, awake_exec_session, awake_os_exit):
    """After observed OS waits, seal a completed round or return a typed block."""
    round_dir = Path(round_dir).absolute()
    match = re.fullmatch(r"round-([0-9]{3})", round_dir.name)
    _require(round_dir.parent == CAMPAIGN / "rounds" and round_dir.resolve() == round_dir
             and match is not None and 1 <= int(match[1]) <= 10, "expected a fixed campaign round directory")
    _require(all(type(value) is int for value in (controller_exec_session, controller_os_exit,
                                                  awake_exec_session, awake_os_exit))
             and controller_exec_session > 0 and awake_exec_session > 0, "actual tool OS waits required")
    number = int(match[1])
    execution = round_dir / "execution-001"
    closed, closed_pin = _read(execution / "closed.json")
    request, request_pin = _read(execution / "request.json")
    plan_path = _path(request["plan_path"])
    _require(plan_path.parent.parent == round_dir and plan_path.name == "plan.json"
             and re.fullmatch(r"prepare-[0-9]{3}", plan_path.parent.name)
             and request["schema"] == closed["schema"] == SCHEMA
             and request["plan_sha256"] == closed["plan_sha256"], "closed controller has no exact registered plan")
    plan, plan_pin = _read(plan_path, request["plan_sha256"])
    _require(plan["schema"] == SCHEMA and plan["round_number"] == number, "plan round registration differs")
    if closed["status"] != "completed" or closed["active_or_partial_cell"] is not None:
        return {"status": "blocked_stopped_or_partial", "controller_status": closed["status"],
                "closed_sha256": closed_pin, "score_claim_made": False}
    _require(controller_os_exit == awake_os_exit == 0 and closed["error_type"] is None,
             "completed round needs both successful actual OS waits")
    output_names = ("metadata-final-audit.json", "independent-owned-closure.json",
                    "controller-closure.json", "close-round-receipt.json")
    _require(not any((execution / name).exists() or (execution / name).is_symlink() for name in output_names),
             "an exclusive closure output already exists")
    launch, launch_pin = _read(execution / "launch.json")
    awake, awake_pin = _read(execution / "owned-awake-closed.json")
    awake_start, awake_start_pin = _read(execution / "owned-awake-request.json")
    controller = request["os_pid"]
    _require(launch["schema"] == "prompt-rsi-native-launch/v1" and launch["round"] in (number, round_dir.name)
             and launch["launch_owner"] == "/root" and SHA.fullmatch(launch["launch_go_sha256"])
             and launch["controller_exec_session"] == controller_exec_session
             and launch["owned_awake_exec_session"] == awake_exec_session
             and launch["controller_pid"] == awake["controller_pid"] == controller
             and launch["request_sha256"] == request_pin and launch["plan_sha256"] == plan_pin
             and _path(launch["plan_path"]) == plan_path
             and launch["owned_awake"] == awake_start and all(awake[key] == value for key, value in awake_start.items())
             and awake["argv"] == ["/usr/bin/caffeinate", "-i", "-w", str(controller)]
             and awake["caffeinate_os_exit"] == 0, "actual launch and awake registration disagree")

    top = {"controller": controller, "awake_helper": awake["helper_pid"], "caffeinate": awake["caffeinate_pid"]}
    top_queries = [{"role": name, "pid": pid, **_process(pid)} for name, pid in top.items()]
    if not all(row["absent"] for row in top_queries):
        return {"status": "blocked_exact_owned_absence_unverified", "score_claim_made": False,
                "top_pid_queries": top_queries, "closed_sha256": closed_pin}

    frozen = _freeze(plan_path, plan, round_dir)
    # These display readers use only the standard library. Reuse their established
    # journal and receipt validation after the exact controller has closed.
    from . import mechanism_environment_reporting as display
    from . import mechanism_ten_reporting as ten_display

    plan_cells = ten_display._plan_cells(plan)
    ten_display._proposal(round_dir, plan)
    indexed = display.previous._closed_cell_index(closed)
    _require(len(indexed) == 4, "a completed round needs all four registered cell closures")
    protocols = {side: _ordinary(_path(ref["path"])).read_bytes().decode("utf-8")
                 for side, ref in plan["protocols"].items()}
    threads = _previous_threads(number)
    previous_threads = len(threads)
    rows, checker_processes, containers = [], [], []
    for name, cell in plan_cells.items():
        audit = indexed[name]
        rows.append(display._cell(execution, cell, audit, execution_closed=True, original=plan["original_card"],
                                  environment_pin=ORIGIN_ENV_SHA))
        children, owned = _audit_cell(execution, cell, audit, plan_path, plan, protocols[cell["protocol"]], threads)
        checker_processes.extend(children)
        containers.extend(owned)
    display.previous._check_closed_decision(closed, rows)
    all_pids = [*top.values(), *(row["pid"] for row in checker_processes)]
    _require(len(set(all_pids)) == len(all_pids) and len({row["name"] for row in containers}) == len(containers),
             "owned process or container roster has duplicates")
    for row in checker_processes:
        row.update(pid_query=_process(row["pid"]), pgid_query=_process(row["pgid"], group=True))
    for row in containers:
        row.update(_container(row["name"]))
    absent = (all(row["pid_query"]["absent"] and row["pgid_query"]["absent"] for row in checker_processes)
              and all(row["absent"] for row in containers))
    wait_proof = {"controller_exec_session": controller_exec_session, "controller_os_exit": controller_os_exit,
                  "awake_exec_session": awake_exec_session, "awake_helper_os_exit": awake_os_exit,
                  "controller_os_wait_source": "actual tool wait observed by the caller, not inferred from metadata"}
    observed = datetime.now(timezone.utc).isoformat()
    absence = {"schema": "personal-memory/prompt-round-exact-owned-closure/v1", "observed_at_utc": observed,
               "verified": absent, "closed_sha256": closed_pin, "request_sha256": request_pin,
               "actual_waits": wait_proof, "top_pid_queries": top_queries, "checker_queries": checker_processes,
               "evaluator_queries": containers, "global_resource_enumeration": False,
               "permission_denied_counted_as_absent": False, "live_processes_terminated": False}
    if not absent:
        return {"status": "blocked_exact_owned_absence_unverified", "score_claim_made": False,
                "independent_owned_observations": absence}

    journals = [role["trusted_verification"] for row in rows for role in row["roles"].values()]
    keys = {"scripts": "registered_checks", "runs": "runs", "proven_pairs": "proven_pairs",
            "unknown_pairs": "unknown_pairs"}
    totals = {output: sum(journal["summary"][key] for journal in journals) for output, key in keys.items()}
    evidence_checks = sum(len(audit["evidence_pins"]) for audit in indexed.values())
    auditor = {str(path.relative_to(ROOT)): _digest(path) for path in
               (Path(__file__).resolve(), Path(display.__file__).resolve(), Path(ten_display.__file__).resolve(),
                Path(display.previous.__file__).resolve())}
    metadata = {"schema": "personal-memory/prompt-round-metadata-final-audit/v1", "observed_at_utc": observed,
                "plan_sha256": plan_pin, "closed_sha256": closed_pin, "source_and_inputs": frozen,
                "audit_sources": auditor,
                "previous_threads_checked": previous_threads, "new_threads_checked": len(threads) - previous_threads,
                "actual_roles": len(journals), "validation_totals": totals, "raw_evidence_pin_checks": evidence_checks,
                "cells": [{"cell_id": row["cell_id"], "state": row["state"], "target": row["target"],
                           "regression": row["regression"], "roles": len(row["roles"])} for row in rows],
                "all_registered_check_outputs_complete": (bool(totals["runs"]) and
                                                           all(run["complete"] for journal in journals for run in journal["runs"])),
                "unmediated_command_stream_coverage": "unknown", "regression_used_for_adoption": False}
    metadata_path, absence_path, closure_path, receipt_path = (execution / name for name in output_names)
    metadata_raw, absence_raw = _encoded(metadata), _encoded(absence)
    metadata_ref = _ref(metadata_path, sha256(metadata_raw).hexdigest())
    absence_ref = _ref(absence_path, sha256(absence_raw).hexdigest())
    closure = {"schema": "personal-memory/environment-fourcell-external-closure/v1", "observed_at_utc": observed,
               "plan_path": _relative(plan_path), "plan_sha256": plan_pin, "closed_sha256": closed_pin,
               "request_sha256": request_pin, "controller_pid": controller, **wait_proof, "caffeinate_os_exit": 0,
               "launch_sha256": launch_pin, "awake_request_sha256": awake_start_pin, "awake_closed_sha256": awake_pin,
               "independent_pid_query_empty": True, "owned_absence_verified": True,
               "metadata_audit_path": metadata_ref["path"], "metadata_audit_sha256": metadata_ref["sha256"],
               "independent_owned_closure_path": absence_ref["path"], "independent_owned_closure_sha256": absence_ref["sha256"],
               "raw_evidence_pin_checks": evidence_checks, "source_and_input_pins_verified": True, "validation_totals": totals,
               "all_registered_check_outputs_complete": metadata["all_registered_check_outputs_complete"],
               "unmediated_command_stream_coverage": "unknown", "provider_or_test_calls": 0,
               "new_cards_written": closed["new_cards_written"], "production_promoted": closed["production_promoted"],
               "regression_used_for_adoption": False}
    closure_raw = _encoded(closure)
    closure_ref = _ref(closure_path, sha256(closure_raw).hexdigest())
    receipt = {"schema": "personal-memory/prompt-round-close-receipt/v1", "status": "verified_closed_round",
               "round": number, "controller_closure": closure_ref, "metadata_audit": metadata_ref,
               "independent_owned_closure": absence_ref, "controller_closed": _ref(execution / "closed.json", closed_pin)}
    receipt_raw = _encoded(receipt)
    for path, raw in ((metadata_path, metadata_raw), (absence_path, absence_raw), (receipt_path, receipt_raw),
                      (closure_path, closure_raw)):
        _write_new(path, raw)
    return {**receipt, "receipt_sha256": sha256(receipt_raw).hexdigest(), "closure": closure}
