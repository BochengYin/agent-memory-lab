"""Bind the approved verification protocol without modifying the frozen runner."""

from __future__ import annotations

from pathlib import Path
import re
from types import FunctionType, SimpleNamespace

from tools.memory_rule_search import repo_failure_diagnostics as diagnostics
from tools.memory_rule_search import repo_matrix, repo_matrix_solvers, repo_pair
from tools.memory_rule_search.native_eval import _role_prompt, _sha
from tools.memory_rule_search.repo_eval import TEST_SECONDS

from . import mechanism_native, mechanism_native_verify


PROTOCOL_SHA256 = "12ebcbdc87506ca05cca600d821daf567dd6d76d2f0768105cf5fea903ed35c0"
ADAPTER_SHA256 = "e6a29f82b493f20f98d4d4c88e62bcaf0bc2c1fdb65830eb89faf6cc4ea3af07"
DIAGNOSTICS_SHA256 = "83b601bb7a84c5078c2c16b69e0f070468e743c6816a8922a3de17fe4c22fe3b"
VALIDATION_SCHEMA = "personal-memory/protocol-role-validation/v1"
MAX_COMMANDS = 24
_SENSITIVE_COMMAND = re.compile(
    r"(?i)(?:\b(?:keychain|credentials?|token|password|secret)\b|\.env(?:\W|$)|"
    r"/(?:\.ssh|\.aws|\.codex|\.config)/|(?:^|\s)(?:env|printenv|security)(?:\s|$)|"
    r"(?:--user|--header|--netrc|(?:^|\s)-[uH])(?:[\s=]|$))"
)
_CLI_CREDENTIAL_VALUE = re.compile(
    r"(?i)(?:\B--(?:password|token|api[-_]key|secret|http-user|proxy-user)|"
    r"\bcurl\b[^\r\n]{0,256}?\s-u)(?:\s+|=)(?:'[^']*'|\"[^\"]*\"|[^\s,;}]+)"
)
_COMMAND_STATUSES = {"in_progress", "completed", "failed", "cancelled"}
_OWNED_RUN = repo_matrix_solvers._run


def _bound(function, **overrides):
    result = FunctionType(function.__code__, {**function.__globals__, **overrides},
                          function.__name__, function.__defaults__, function.__closure__)
    result.__kwdefaults__ = function.__kwdefaults__
    return result


def _excerpt(text, secret_filter):
    if not isinstance(text, str):
        return None, False
    text = diagnostics._scrub(text, secret_filter)
    text = diagnostics._scrub(diagnostics._ESCAPES.sub("", text), secret_filter)
    text = _CLI_CREDENTIAL_VALUE.sub("[REDACTED_SECRET]", text)
    return diagnostics._clip_text(text), len(text.encode("utf-8")) > diagnostics.MAX_FIELD_BYTES


def _validation(raw, secret_filter):
    events, valid = repo_matrix_solvers._events(raw["stdout"])
    commands, message, truncated, count = [], None, False, 0
    for event in events:
        item = event.get("item")
        if event["type"] != "item.completed" or not isinstance(item, dict):
            continue
        if item.get("type") == "command_execution":
            count += 1
            command = item.get("command")
            if not isinstance(command, str):
                command_text, command_truncated, output, output_truncated = None, False, None, False
            elif _SENSITIVE_COMMAND.search(diagnostics._ESCAPES.sub("", command)):
                command_text = "[REDACTED_SENSITIVE_COMMAND]"
                command_truncated, output, output_truncated = False, None, False
            else:
                command_text, command_truncated = _excerpt(command, secret_filter)
                output, output_truncated = _excerpt(item.get("aggregated_output"), secret_filter)
            status, exit_code = item.get("status"), item.get("exit_code")
            commands.append({"command": command_text,
                             "status": status if isinstance(status, str) and status in _COMMAND_STATUSES else None,
                             "exit_code": exit_code if type(exit_code) is int and -255 <= exit_code <= 255 else None,
                             "output_excerpt": output})
            truncated |= command_truncated or output_truncated
            if len(commands) > MAX_COMMANDS:
                commands.pop(0)
        elif item.get("type") == "agent_message":
            message, message_truncated = _excerpt(item.get("text"), secret_filter)
            truncated |= message_truncated
    return {"status": "observed" if commands or message else "not_observed", "commands": commands,
            "final_agent_message": message, "command_count": count, "stdout_jsonl_valid": valid,
            "truncated": truncated or count > MAX_COMMANDS}


def _ordinary(path):
    path = Path(path).absolute()
    if ".." in path.parts or any(entry.is_symlink() for entry in (path, *path.parents)):
        raise ValueError("an ordinary protocol evidence path is required")
    return path


class ProtocolBindings:
    """Per-arm renderer, native observer, scoring adapter and metadata verifier."""

    def __init__(self, protocol_text: str, evidence_root: Path, *, credit_root=None, secret_filter=None):
        if type(protocol_text) is not str or protocol_text and _sha(protocol_text.encode()) != PROTOCOL_SHA256:
            raise ValueError("only the original and approved verification protocols are allowed")
        self.protocol_text = protocol_text
        self.evidence_root = _ordinary(evidence_root)
        self.credit_root = None if credit_root is None else _ordinary(credit_root)
        self.secret_filter = secret_filter

    def role_prompt(self, task, role, memory):
        original = _role_prompt(task, role, memory)
        if not self.protocol_text:
            return original
        boundary = "\n\nPublic task:\n"
        prefix = _role_prompt("", role, "")
        if not prefix.endswith(boundary) or not original.startswith(prefix):
            raise ValueError("frozen role prompt framing differs")
        return (prefix[:-len(boundary)] + "\n\nVerification protocol:\n" + self.protocol_text
                + boundary + original[len(prefix):])

    def packet_evidence(self, policy, selection, question):
        return _bound(repo_pair._packet_evidence, _role_prompt=self.role_prompt)(policy, selection, question)

    def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
        if provider != "codex" or role not in repo_pair.ROLES or self.credit_root is None:
            raise ValueError("an approved Codex role and campaign credit root are required")
        markers = (self.credit_root / "credit-stop.json", mechanism_native.GUARD / "credit-stop.json")
        if any(marker.exists() or marker.is_symlink() for marker in markers):
            raise mechanism_native.NativeStop("stopped_existing_credit_marker")
        _ordinary(self.evidence_root)
        path = self.evidence_root / f"{role}-validation.json"
        if role == "implementation":
            self.evidence_root.mkdir(mode=0o700)
        elif not (self.evidence_root / "implementation-validation.json").is_file():
            raise ValueError("review requires the arm's own implementation evidence")
        if path.exists() or path.is_symlink():
            raise ValueError("validation role was already registered")
        observer = repo_pair._helper("credit_role_v3.py")
        raw = None

        def observe_run(*args, **kwargs):
            nonlocal raw
            raw = _OWNED_RUN(*args, **kwargs)
            events, _ = repo_matrix_solvers._events(raw["stdout"])
            errors = repo_matrix_solvers._terminal_errors(provider, events)
            credit_errors = sum(
                isinstance(message, str) and any(phrase in message.lower() for phrase in observer._CREDIT_MESSAGES)
                for _, message in errors
            )
            if credit_errors:
                mechanism_native._credit(self.credit_root, {
                    "provider": provider, "role": role, "stop_cause": "provider_credit_exhausted",
                    "credit_observation": "confirmed", "credit_terminal_error_count": credit_errors,
                    "provider_error_envelope_count": len(errors), "terminal_parsing_completed": False,
                }, raise_stop=False)
            return raw

        def bind_prompt(function, **overrides):
            if function is repo_matrix_solvers.run_role:
                overrides["_role_prompt"] = self.role_prompt
            return observer._bound(function, **overrides)

        run = _bound(observer.run_role, _OWNED_RUN=observe_run, _bound=bind_prompt)
        terminal = run(provider, workspace, public_task_text, role, memory_text, seconds)
        mechanism_native._credit(self.credit_root, terminal, raise_stop=False)
        try:
            evidence = _validation(raw, self.secret_filter)
        except Exception:
            evidence = {"status": "projection_failed", "commands": [], "final_agent_message": None,
                        "command_count": None, "stdout_jsonl_valid": None, "truncated": None}
        document = {"schema": VALIDATION_SCHEMA, "scope": "local_research_only", "role": role,
                    "stdin_sha256": terminal["stdin_sha256"], "memory_sha256": terminal["memory_sha256"],
                    "registered_secret_filter_available": self.secret_filter is not None,
                    "semantic_use_inferred": False, "limits": {"commands": MAX_COMMANDS,
                                                           "field_bytes": diagnostics.MAX_FIELD_BYTES},
                    **evidence}
        diagnostics._write_local(path, document)
        return {**terminal, "validation_receipt_sha256": _sha(path.read_bytes())}

    def _checks(self, spec, case, candidate, output):
        if _sha(Path(diagnostics.__file__).read_bytes()) != DIAGNOSTICS_SHA256:
            raise ValueError("approved local diagnostics source differs")
        receipt = diagnostics.run_checks_with_diagnostics(
            spec.repo_id, case["task_id"], candidate, output, adapter_sha256=ADAPTER_SHA256,
            expected_candidate_sha256=repo_matrix._tree(spec, candidate), local_research_only=True,
            extension_manifest=repo_matrix.EXTENSION, extension_sha256=repo_matrix.EXTENSION_SHA256,
            evaluation_timeout_seconds=TEST_SECONDS, target_only_evidence=True,
            secret_filter=self.secret_filter,
        )
        score, score_sha = mechanism_native_verify._read(output / "result.json")
        if receipt["score_receipt_sha256"] != score_sha:
            raise ValueError("diagnostic was detached from the unchanged formal score")
        return score

    def arm(self, plan, case, spec, question, arm, selection, baseline, directory, run_role=None):
        if (self.evidence_root.parent != Path(directory).absolute()
                or plan["source_runner_pins"]["repo_checks.py"] != ADAPTER_SHA256):
            raise ValueError("protocol evidence or formal adapter does not belong to this arm")
        run = _bound(repo_pair._arm, _packet_evidence=self.packet_evidence, _checks=self._checks)
        return run(plan, case, spec, question, arm, selection, baseline, directory, run_role or self.run_role)

    def audit_arm(self, parent, plan, case, arm, result, selection, question, **kwargs):
        directory = Path(parent) / case["repo_id"] / arm
        if self.evidence_root.parent != directory.absolute():
            raise ValueError("protocol evidence path belongs to a different arm")
        facade = SimpleNamespace(_packet_evidence=self.packet_evidence, _helper=repo_pair._helper)
        audit = _bound(mechanism_native_verify.audit_arm, repo_pair=facade)
        evidence = audit(parent, plan, case, arm, result, selection, question, **kwargs)
        validation = {}
        for terminal in result["roles"]:
            role = terminal["role"]
            path = self.evidence_root / f"{role}-validation.json"
            document, observed_sha = mechanism_native_verify._read(path)
            if (observed_sha != terminal["validation_receipt_sha256"]
                    or document["schema"] != VALIDATION_SCHEMA or document["scope"] != "local_research_only"
                    or document["role"] != role or document["semantic_use_inferred"] is not False
                    or document["stdin_sha256"] != terminal["stdin_sha256"]
                    or document["memory_sha256"] != terminal["memory_sha256"]
                    or path.stat().st_mode & 0o077):
                raise ValueError("role validation differs from the bound native terminal")
            validation[role] = {"sha256": observed_sha, "status": document["status"],
                                "command_count": document["command_count"], "truncated": document["truncated"]}
        receipt_sha = None
        if result["checks"] is not None:
            evaluation = directory / "evaluation"
            receipt, receipt_sha = mechanism_native_verify._read(evaluation / "diagnostics-receipt.json")
            report = _ordinary(evaluation / "diagnostics.json")
            if (receipt["schema"] != diagnostics.SCHEMA or receipt["scope"] != "local_research_only"
                    or receipt["repo_id"] != case["repo_id"] or receipt["task_id"] != case["task_id"]
                    or receipt["candidate_tree_sha256"] != evidence["candidate_tree_sha256"]
                    or receipt["score_receipt_sha256"] != evidence["evaluation_receipt_sha256"]
                    or receipt["adapter_sha256"] != ADAPTER_SHA256
                    or receipt["diagnostics_source_sha256"] != DIAGNOSTICS_SHA256
                    or receipt["target"] is not evidence["target"] or receipt["regression"] is not evidence["regression"]
                    or not report.is_file() or report.stat().st_mode & 0o077
                    or report.stat().st_size > 32 * 1024 * 1024
                    or receipt["diagnostics_sha256"] != _sha(report.read_bytes())
                    or any(receipt[key] is not False for key in ("provider_called", "reference_solution_loaded",
                                                               "solver_card_optimizer_exported"))):
                raise ValueError("local diagnostics differs from the bound evaluator receipt")
        return {**evidence, "validation": validation, "diagnostic_receipt_sha256": receipt_sha}
