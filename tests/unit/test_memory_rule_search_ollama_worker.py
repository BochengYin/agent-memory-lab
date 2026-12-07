"""Synthetic worker tests: HTTP is mocked; no daemon or model is started."""
from __future__ import annotations

import argparse
import copy
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.memory_rule_search import ollama_worker as worker


class _Response:
    status = 200

    def __init__(self, document):
        self.raw = json.dumps(document).encode()
        self.position = 0

    def getheader(self, name, default=None):
        return str(len(self.raw)) if name == "Content-Length" else default

    def read1(self, size):
        value = self.raw[self.position:self.position + size]
        self.position += len(value)
        return value


class OllamaWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        self.candidate = self.workspace / "candidate.py"
        self.original = b"# PRIVATE_SOURCE_SENTINEL\ndef value():\n    return 0\n"
        self.candidate.write_bytes(self.original)
        self.args = argparse.Namespace(port=12345, model=worker.MODEL, context=8192,
            num_predict=1536, timeout_seconds=165)
        self.document = {
            "model": worker.MODEL, "done": True, "done_reason": "stop",
            "response": json.dumps({"action": "replace", "code": "def value():\n    return 1\n"}),
            "prompt_eval_count": 52, "eval_count": 17,
        }
        self.calls = []
        owner = self

        class Connection:
            sock = None

            def __init__(self, host, port, timeout):
                owner.assertEqual((host, port, timeout), ("127.0.0.1", 12345, 165))

            def request(self, method, path, body, headers):
                owner.calls.append((method, path, json.loads(body), headers))

            def getresponse(self):
                return _Response(owner.document)

            def close(self):
                pass

        self.connection = Connection

    def run_worker(self, prompt=b"fixed\nImplement the requested production-code change."):
        with patch.object(worker.http.client, "HTTPConnection", self.connection):
            return worker.run_worker(self.args, prompt, workspace=self.workspace)

    def test_replacement_and_actual_usage_use_only_fixed_loopback_endpoint(self):
        with patch.dict(os.environ, {"HTTP_PROXY": "http://remote.invalid:9", "HTTPS_PROXY": "http://remote.invalid:9"}):
            result = self.run_worker()
        self.assertEqual(self.candidate.read_text(), "def value():\n    return 1\n")
        self.assertEqual(result["transport"], "ollama-local-http")
        self.assertEqual(result["usage"], {"input_tokens": 52, "output_tokens": 17})
        self.assertNotIn("cached_input_tokens", result["usage"])
        self.assertEqual(len(self.calls), 1)
        method, path, body, _ = self.calls[0]
        self.assertEqual((method, path), ("POST", "/api/generate"))
        self.assertEqual(body["model"], worker.MODEL)
        self.assertEqual(body["format"]["required"], ["action", "code"])
        self.assertEqual(body["format"]["properties"]["action"]["enum"], ["replace"])
        self.assertEqual(body["options"], {"num_ctx": 8192, "num_predict": 1536, "temperature": 0, "seed": 0})
        self.assertIs(body["stream"], False)
        self.assertNotIn("think", body)
        self.assertEqual(list(self.workspace.iterdir()), [self.candidate])

    def test_review_can_explicitly_leave_candidate_unchanged(self):
        self.document["response"] = '{"action":"unchanged"}'
        result = self.run_worker(b"fixed\nIndependently inspect the shared workspace, check the requested behavior and fix defects.")
        self.assertEqual(result["action"], "unchanged")
        self.assertEqual(self.candidate.read_bytes(), self.original)

    def test_implementation_cannot_silently_use_review_unchanged_action(self):
        self.document["response"] = '{"action":"unchanged"}'
        with self.assertRaises(worker.WorkerFailure):
            self.run_worker()
        self.assertEqual(self.candidate.read_bytes(), self.original)

    def test_invalid_ast_never_replaces_original(self):
        self.document["response"] = json.dumps({"action": "replace", "code": "def ("})
        with self.assertRaises(worker.WorkerFailure):
            self.run_worker()
        self.assertEqual(self.candidate.read_bytes(), self.original)

    def test_replacement_cannot_choose_another_path_or_extra_fields(self):
        self.document["response"] = json.dumps({"action": "replace", "code": "x=1", "path": "../outside.py"})
        with self.assertRaises(worker.WorkerFailure):
            self.run_worker()
        self.assertEqual(self.candidate.read_bytes(), self.original)
        self.assertEqual(list(self.workspace.iterdir()), [self.candidate])

    def test_duplicate_keys_and_markdown_are_rejected(self):
        for text in ('{"action":"replace","action":"unchanged"}', '```json\n{"action":"unchanged"}\n```'):
            with self.subTest(text=text):
                self.document["response"] = text
                with self.assertRaises(worker.WorkerFailure):
                    self.run_worker()
        self.assertEqual(self.candidate.read_bytes(), self.original)

    def test_wrong_model_or_incomplete_generation_is_not_success(self):
        for field, value in (("model", "remote-model"), ("done", False), ("done_reason", "length")):
            with self.subTest(field=field):
                saved = copy.deepcopy(self.document)
                self.document[field] = value
                with self.assertRaises(worker.WorkerFailure):
                    self.run_worker()
                self.document = saved
        self.assertEqual(self.candidate.read_bytes(), self.original)

    def test_actual_counters_are_required_and_bool_is_not_an_integer_measurement(self):
        for value in (None, True, -1, "17"):
            with self.subTest(value=value):
                self.document["eval_count"] = value
                with self.assertRaises(worker.WorkerFailure):
                    self.run_worker()
        self.assertEqual(self.candidate.read_bytes(), self.original)

    def test_redirect_is_rejected_without_a_second_request(self):
        with patch.object(_Response, "status", 302):
            with self.assertRaises(worker.WorkerFailure):
                self.run_worker()
        self.assertEqual(len(self.calls), 1)

    def test_oversized_response_is_rejected_before_reading(self):
        with patch.object(_Response, "getheader", return_value=str(worker.MAX_RESPONSE_BYTES + 1)):
            with self.assertRaises(worker.WorkerFailure):
                self.run_worker()
        self.assertEqual(self.candidate.read_bytes(), self.original)

    def test_candidate_symlink_and_hardlink_are_rejected_before_http(self):
        outside = self.workspace / "outside.py"
        outside.write_bytes(self.original)
        self.candidate.unlink()
        self.candidate.symlink_to(outside)
        with self.assertRaises((OSError, worker.WorkerFailure)):
            self.run_worker()
        self.candidate.unlink()
        os.link(outside, self.candidate)
        with self.assertRaises(worker.WorkerFailure):
            self.run_worker()
        self.assertEqual(self.calls, [])

    def test_candidate_changed_during_generation_is_not_overwritten(self):
        response = self.connection.getresponse

        def changed(connection):
            self.candidate.write_text("changed_elsewhere = True\n")
            return response(connection)

        with patch.object(self.connection, "getresponse", changed):
            with self.assertRaises(worker.WorkerFailure):
                self.run_worker()
        self.assertEqual(self.candidate.read_text(), "changed_elsewhere = True\n")

    def test_main_emits_compatible_events_without_prompt_or_source_contents(self):
        output = io.StringIO()
        with patch.object(worker.http.client, "HTTPConnection", self.connection), \
                patch.object(worker.Path, "cwd", return_value=self.workspace), \
                patch.object(worker.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"fixed\nImplement task PRIVATE_PROMPT_SENTINEL"))), \
                patch.object(worker.sys, "stdout", output):
            code = worker.main(["--port", "12345", "--model", worker.MODEL, "--context", "8192"])
        self.assertEqual(code, 0)
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([event["type"] for event in events], ["thread.started", "turn.completed"])
        self.assertNotIn("PRIVATE_SOURCE_SENTINEL", output.getvalue())
        self.assertNotIn("PRIVATE_PROMPT_SENTINEL", output.getvalue())
        self.assertNotIn("def value", output.getvalue())

    def test_main_failure_does_not_export_api_error_contents(self):
        self.document["error"] = "PRIVATE_API_ERROR_SENTINEL"
        output = io.StringIO()
        with patch.object(worker.http.client, "HTTPConnection", self.connection), \
                patch.object(worker.Path, "cwd", return_value=self.workspace), \
                patch.object(worker.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"fixed\nImplement task"))), \
                patch.object(worker.sys, "stdout", output):
            code = worker.main(["--port", "12345", "--model", worker.MODEL])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.getvalue().splitlines()[-1])["type"], "turn.failed")
        self.assertNotIn("PRIVATE_API_ERROR_SENTINEL", output.getvalue())


if __name__ == "__main__":
    unittest.main()
