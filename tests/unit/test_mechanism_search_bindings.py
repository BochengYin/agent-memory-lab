"""Exercise all planned role inputs through the reused transport with a fake actor."""

from hashlib import sha256
import json
import socket
import subprocess
import sys

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import render_lessons_prompt
from tools.memory_rule_search.native_eval import _role_prompt
from tools.memory_rule_search import repo_matrix_solvers
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_eval import _permission_options
from tools.personal_memory import mechanism_environment_bindings as environment
from tools.personal_memory import mechanism_native
from tools.personal_memory.mechanism_search_bindings import MAX_PROTOCOL_BYTES, SearchBindings
from tests.unit.test_mechanism_environment_bindings import _manifest
from tests.unit.test_personal_memory_mechanism_native_verify import _lesson


QUESTION = "Keep the input setting's documented type when a fallback is added."
NEXT_PROTOCOL = "Check which sources own each observable value before proposing a change.\n"


def _sha(raw):
    return sha256(raw).hexdigest()


@pytest.fixture
def mocked_transport(tmp_path, monkeypatch):
    calls, checker_environments = [], []

    def reject_external(*args, **kwargs):
        pytest.fail("Unexpected external actor in a mocked protocol test")

    def trace(arguments, *, cwd, environment, stdin, seconds):
        calls.append({"arguments": arguments, "cwd": cwd, "environment": environment,
                      "stdin": stdin, "seconds": seconds})
        events = [{"type": "thread.started", "thread_id": f"fake-{len(calls)}"},
                  {"type": "turn.completed", "usage": {"input_tokens": 2, "output_tokens": 1}}]
        stdout = b"\n".join(json.dumps(event).encode() for event in events) + b"\n"
        return {"stdout": stdout, "stderr": b"", "exit_code": 0, "stop": None,
                "elapsed_seconds": 0.05, "output_bytes": len(stdout),
                "stdin_bytes_written": len(stdin), "owned_process_group_absent": True}

    class MockedChecker:
        def __init__(self, workspace, journal, python, prefix, role, *, environment_override, **kwargs):
            checker_environments.append(environment_override)

        def start(self):
            pass

        def finalize(self):
            return {"synthetic_test_only": True}

        def cleanup_workspace(self):
            pass

    command = [sys.executable, "--ask-for-approval", "never", *_permission_options(), "exec", "--", "-"]
    monkeypatch.setattr(repo_matrix_solvers, "command", lambda provider: list(command))
    monkeypatch.setattr(repo_matrix_solvers, "_run", trace)
    monkeypatch.setattr(environment, "ValidationSession", MockedChecker)
    monkeypatch.setattr(mechanism_native, "GUARD", tmp_path / "guard")
    monkeypatch.setattr(subprocess, "Popen", reject_external)
    monkeypatch.setattr(socket, "socket", reject_external)
    monkeypatch.setenv("HOME", "/synthetic-native-home")
    monkeypatch.setenv("CODEX_HOME", "/synthetic-native-codex-home")
    return calls, checker_environments


@pytest.mark.parametrize("protocol", ["", NEXT_PROTOCOL], ids=["incumbent", "new_condition"])
@pytest.mark.parametrize("with_memory", [False, True], ids=["none", "memory"])
def test_actual_mocked_stdin_matches_frozen_evidence_for_both_roles(
    tmp_path, mocked_transport, protocol, with_memory,
):
    manifest, value = _manifest(tmp_path)
    value["check_environment_variables"] = {"HOME": "/synthetic-checker-home"}
    manifest.write_text(json.dumps(value))
    work = tmp_path / "public-worktree"
    work.mkdir()
    cards = (_lesson(),) if with_memory else ()
    selection = Selection(cards, render_lessons_prompt(cards, QUESTION) if cards else "")
    binding = SearchBindings(protocol, tmp_path / "validation", _sha(protocol.encode()), manifest,
                             credit_root=tmp_path)
    planned = binding.packet_evidence(mechanism_native.PACKET_POLICY, selection, QUESTION)
    calls, checker_environments = mocked_transport
    common = "\n\nCommon execution equipment:\n" + environment.operational_instructions(value)
    addition = ("\n\nVerification protocol:\n" + protocol if protocol else "") + common
    boundary = "\n\nPublic task:\n"
    for role in ("implementation", "review"):
        raw_original = _role_prompt(QUESTION, role, selection.body)
        expected = raw_original.replace(boundary, addition + boundary, 1).encode()
        terminal = binding.run_role("codex", work, QUESTION, role, selection.body, 7)
        assert terminal["completed"] is True and terminal["stdin_submitted"] is True
        assert calls[-1]["stdin"] == expected
        assert terminal["stdin_sha256"] == planned[role]["stdin_sha256"] == _sha(expected)
        assert terminal["memory_sha256"] == planned[role]["sha256"] == _sha(selection.body.encode())
        assert planned[role]["card_sha256s"] == [card.content_sha256 for card in cards]
        assert planned[role]["card_source_ids"] == [card.source_task_id for card in cards]
        assert planned[role]["bytes"] == len(selection.body.encode())
        assert calls[-1]["arguments"][3:3 + len(value["native_permission_options"])] == value["native_permission_options"]
        assert calls[-1]["seconds"] == 7
        assert calls[-1]["environment"]["HOME"] == "/synthetic-native-home"
        assert calls[-1]["environment"]["CODEX_HOME"] == "/synthetic-native-codex-home"
        assert checker_environments[-1]["HOME"] == "/synthetic-checker-home"
    assert len(calls) == 2


@pytest.mark.parametrize("text,pin", [("", "0" * 64), (NEXT_PROTOCOL + "Extra sentence.", _sha(NEXT_PROTOCOL.encode()))])
def test_protocol_pin_must_match_even_when_empty(tmp_path, text, pin):
    manifest, _ = _manifest(tmp_path)
    with pytest.raises(ValueError, match="per-condition SHA-256"):
        SearchBindings(text, tmp_path / "validation", pin, manifest)
    assert not (tmp_path / "validation").exists()


def test_protocol_limit_is_measured_in_utf8_bytes(tmp_path):
    manifest, _ = _manifest(tmp_path)
    text_at_limit = "é" * (MAX_PROTOCOL_BYTES // 2)
    valid = SearchBindings(text_at_limit, tmp_path / "validation", _sha(text_at_limit.encode()), manifest)
    assert valid.protocol_text == text_at_limit
    oversized = text_at_limit + "é"
    with pytest.raises(ValueError, match="exceeds the byte budget"):
        SearchBindings(oversized, tmp_path / "validation", _sha(oversized.encode()), manifest)
