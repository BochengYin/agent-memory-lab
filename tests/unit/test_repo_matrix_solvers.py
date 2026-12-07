"""Provider-free terminal and command boundary checks."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.memory_rule_search import repo_matrix_solvers as solvers


def stream(*events, exit_code=1, stop=None, absent=True, stderr=b""):
    raw = b"\n".join(json.dumps(event).encode() for event in events)
    return {"stdout": raw, "stderr": stderr, "exit_code": exit_code, "stop": stop,
            "owned_process_group_absent": absent, "elapsed_seconds": 0.0,
            "output_bytes": len(raw) + len(stderr), "stdin_bytes_written": 0}


class MatrixSolverTests(unittest.TestCase):
    def invoke(self, provider, result):
        def fake_run(argv, *, stdin, **kwargs):
            self.arguments = argv
            self.prompt = stdin
            return {**result, "stdin_bytes_written": len(stdin)}

        with tempfile.TemporaryDirectory() as directory, patch.object(solvers, "_run", fake_run):
            return solvers.run_role(provider, Path(directory), "PUBLIC_SENTINEL", "review", "MEMORY_SENTINEL", 10)

    def test_codex_success_and_sanitized_result(self):
        result = self.invoke("codex", stream(
            {"type": "thread.started", "thread_id": "session"},
            {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3}}, exit_code=0))
        self.assertTrue(result["completed"])
        self.assertIsNone(result["stop_cause"])
        self.assertEqual(result["tokens"], 10)
        self.assertIn("gpt-6.2-sol", self.arguments)
        self.assertIn("--ignore-user-config", self.arguments)
        self.assertIn(b"MEMORY_SENTINEL", self.prompt)
        self.assertNotIn("SENTINEL", json.dumps(result))

    def test_claude_success_real_usage_and_boundary(self):
        result = self.invoke("claude", stream(
            {"type": "system", "subtype": "init", "session_id": "session"},
            {"type": "assistant", "session_id": "session", "message": {"content": []}},
            {"type": "result", "session_id": "session", "subtype": "success", "is_error": False,
             "num_turns": 2, "usage": {"input_tokens": 5, "output_tokens": 4,
                                       "cache_read_input_tokens": 8, "cache_creation_input_tokens": 2}}, exit_code=0))
        self.assertTrue(result["completed"])
        self.assertEqual(result["tokens"], 19)
        for flag in ("--restricted", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, self.arguments)
        self.assertNotIn("--bare", self.arguments)
        self.assertNotIn("--dangerously-skip-permissions", self.arguments)
        self.assertEqual(self.arguments[self.arguments.index("--tools") + 1], "Read,Glob,Grep,Edit,Write")
        settings = json.loads(self.arguments[self.arguments.index("--settings") + 1])
        self.assertTrue(settings["permissions"]["blockReadsOutsideWorkingDirectories"])

    def test_missing_usage_is_unknown_not_invented_zero(self):
        result = self.invoke("claude", stream(
            {"type": "result", "session_id": "session", "subtype": "success", "is_error": False,
             "num_turns": 1}, exit_code=0))
        self.assertTrue(result["completed"])
        self.assertIsNone(result["tokens"])

    def test_credit_only_from_terminal_owned_error(self):
        for provider, event in (
            ("codex", {"type": "turn.failed", "error": {"message": "Insufficient credits"}}),
            ("claude", {"type": "result", "is_error": True, "errors": ["Credit balance is too low"]}),
            ("claude", {"type": "assistant", "error": "billing_error", "message": {
                "content": [{"type": "text", "text": "Credit balance is too low"}]}}),
        ):
            with self.subTest(provider=provider, event=event["type"]):
                result = self.invoke(provider, stream(event))
                self.assertEqual(result["stop_cause"], "provider_credit_exhausted")
                self.assertFalse(result["completed"])
                self.assertNotIn("balance", json.dumps(result))

    def test_no_credit_from_tool_output_model_text_or_stderr(self):
        for provider, event in (
            ("codex", {"type": "item.completed", "item": {"type": "command_execution",
                       "aggregated_output": "insufficient credits"}}),
            ("claude", {"type": "assistant", "message": {"content": [{"type": "text",
                        "text": "credit balance is too low"}]}}),
            ("claude", {"type": "user", "message": {"content": [{"type": "tool_result",
                        "content": "credit balance is too low", "is_error": True}]}}),
        ):
            with self.subTest(provider=provider, event=event["type"]):
                result = self.invoke(provider, stream(event, stderr=b"insufficient credits"))
                self.assertEqual(result["stop_cause"], "native_failure_unclassified")

    def test_rate_auth_capacity_and_ambiguous_quota_are_not_credit(self):
        expected = {"rate_limit_error": "rate_or_usage_limit", "authentication_error": "authentication_or_permission",
                    "overloaded_error": "provider_capacity_or_unavailable", "insufficient_quota": "provider_quota_or_spend_limit"}
        for code, cause in expected.items():
            with self.subTest(code=code):
                result = self.invoke("codex", stream({"type": "turn.failed", "error": {"code": code, "message": "429"}}))
                self.assertEqual(result["stop_cause"], cause)
        result = self.invoke("claude", stream({"type": "result", "is_error": True, "errors": ["429 Too Many Requests"]}))
        self.assertEqual(result["stop_cause"], "native_failure_unclassified")

    def test_operational_failures_take_precedence_over_credit(self):
        event = {"type": "turn.failed", "error": {"message": "Insufficient credits"}}
        for kwargs, cause in (({"absent": False}, "cleanup_unproven"), ({"stop": "deadline"}, "deadline")):
            with self.subTest(cause=cause):
                self.assertEqual(self.invoke("codex", stream(event, **kwargs))["stop_cause"], cause)

    def test_malformed_and_divergent_sessions_not_complete(self):
        result = self.invoke("claude", stream(
            {"type": "system", "session_id": "one"},
            {"type": "result", "session_id": "two", "subtype": "success", "is_error": False, "num_turns": 1}, exit_code=0))
        self.assertFalse(result["completed"])
        raw = stream()
        raw["stdout"] = b"not JSON"
        self.assertEqual(self.invoke("codex", raw)["stop_cause"], "terminal_schema_invalid")

    def test_input_submission_and_readiness(self):
        raw = stream()
        with tempfile.TemporaryDirectory() as directory, patch.object(solvers, "_run", return_value=raw):
            result = solvers.check_ready("claude", Path(directory), 1)
        self.assertEqual(result["role"], "readiness")
        self.assertEqual(result["stop_cause"], "input_incomplete")

    def test_invalid_inputs_never_launch(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(solvers, "_run") as run:
            for seconds in (0, -1, True, float("inf"), float("nan")):
                with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                    solvers.run_role("codex", Path(directory), "task", "implementation", "", seconds)
            with self.assertRaises(ValueError):
                solvers.run_role("foreign", Path(directory), "task", "implementation", "", 1)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
