"""Concrete bounded RawIO for the pinned Claude subscription login CLI."""

from __future__ import annotations

import math
import os
import re
import selectors
import signal
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.bootstrap_relay import (  # noqa: E501
    ClaudeBootstrapLoginCompletionEvidence,
    ClaudeBootstrapRetainedOutputEvidence,
    ClaudePostLoginSecretScanner,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check import (  # noqa: E501
    build_claude_subscription_login_arguments,
)

_MAXIMUM_PROMPT_BYTES = 256 * 1024
_MAXIMUM_HANDOFF_BYTES = 16 * 1024
_MAXIMUM_FINAL_OUTPUT_BYTES = 4 * 1024 * 1024
_AUTHORIZATION_URL_WITH_TERMINATOR = re.compile(
    rb"https://claude\.com/cai/oauth/authorize\?[^\s<>\"']+[\s]"
)
_PROVIDER_ENVIRONMENT_NAMES = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENAI_API_KEY",
        "OPENAI_ACCESS_TOKEN",
        "CODEX_API_KEY",
    }
)

ProcessFactory = Callable[..., subprocess.Popen[bytes]]
BrowserRelay = Callable[[str], bool]
HandoffReader = Callable[[int], bytes]
CredentialMaterializationProbe = Callable[[], bool]


class ClaudeCliBootstrapRawIO:
    """Relay one bounded CLI login without printing or persisting OAuth material.

    Buffer destruction means that the owned mutable buffers are overwritten and
    released.  It deliberately does not claim cryptographic erasure of immutable
    Python values temporarily required by the existing relay protocol.
    """

    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        container_name: str,
        oauth_gateway_name: str,
        browser_relay: BrowserRelay,
        handoff_reader: HandoffReader,
        credential_materialized: CredentialMaterializationProbe,
        process_factory: ProcessFactory = subprocess.Popen,
        clock: Callable[[], float] = time.monotonic,
        prompt_timeout_seconds: float = 120.0,
        login_timeout_seconds: float = 120.0,
    ) -> None:
        if not isinstance(docker, IsolatedDockerClient):
            raise TypeError("docker must be an IsolatedDockerClient")
        for callback, label in (
            (browser_relay, "browser_relay"),
            (handoff_reader, "handoff_reader"),
            (credential_materialized, "credential_materialized"),
            (process_factory, "process_factory"),
            (clock, "clock"),
        ):
            if not callable(callback):
                raise TypeError(f"{label} must be callable")
        _require_timeout(prompt_timeout_seconds, label="prompt_timeout_seconds")
        _require_timeout(login_timeout_seconds, label="login_timeout_seconds")
        login_arguments = build_claude_subscription_login_arguments(
            container_name=container_name,
            oauth_gateway_name=oauth_gateway_name,
        )
        environment = docker.subprocess_environment()
        if _PROVIDER_ENVIRONMENT_NAMES.intersection(environment):
            raise ValueError("isolated Docker environment contains provider credentials")

        self._docker = docker
        self._login_arguments = login_arguments
        self._browser_relay = browser_relay
        self._handoff_reader = handoff_reader
        self._credential_materialized = credential_materialized
        self._process_factory = process_factory
        self._clock = clock
        self._prompt_timeout_seconds = float(prompt_timeout_seconds)
        self._login_timeout_seconds = float(login_timeout_seconds)
        self._environment = environment
        self._process: subprocess.Popen[bytes] | None = None
        self._prompt_stdout = bytearray()
        self._prompt_stderr = bytearray()
        self._retained_stdout = bytearray()
        self._retained_stderr = bytearray()
        self._received_handoff = bytearray()
        self._prompt_read = False
        self._handoff_submitted = False
        self._consumed_destroyed = False
        self._process_reaped = False
        self._all_destroyed = False

    def __repr__(self) -> str:
        return "ClaudeCliBootstrapRawIO(<bounded-disposable>)"

    @property
    def process_reaped(self) -> bool:
        return self._process_reaped

    @property
    def raw_buffer_byte_count(self) -> int:
        return sum(
            len(buffer)
            for buffer in (
                self._prompt_stdout,
                self._prompt_stderr,
                self._retained_stdout,
                self._retained_stderr,
                self._received_handoff,
            )
        )

    def read_bounded_authorization_prompt(self) -> tuple[bytes, bytes]:
        if self._process is not None or self._prompt_read or self._all_destroyed:
            raise RuntimeError("Claude bootstrap prompt can only be read once")
        self._process = self._process_factory(
            [self._docker.executable, *self._login_arguments],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._environment,
            start_new_session=True,
            close_fds=True,
        )
        _require_binary_pipes(self._process)
        _set_nonblocking_pipes(self._process)
        deadline = self._clock() + self._prompt_timeout_seconds
        self._collect_until_authorization_url(deadline)
        self._prompt_read = True
        return bytes(self._prompt_stdout), bytes(self._prompt_stderr)

    def relay_official_browser_url(self, authorization_url: str) -> bool:
        if not self._prompt_read or self._all_destroyed:
            return False
        if not isinstance(authorization_url, str) or not authorization_url.startswith(
            "https://claude.com/cai/oauth/authorize?"
        ):
            return False
        try:
            return self._browser_relay(authorization_url) is True
        except BaseException:
            return False

    def receive_bounded_one_time_handoff(self) -> bytes:
        if not self._prompt_read or self._received_handoff or self._all_destroyed:
            raise RuntimeError("Claude bootstrap handoff cannot be read")
        handoff = self._handoff_reader(_MAXIMUM_HANDOFF_BYTES)
        if type(handoff) is not bytes or not 1 <= len(handoff) <= _MAXIMUM_HANDOFF_BYTES:
            raise ValueError("Claude bootstrap handoff is not bounded bytes")
        self._received_handoff.extend(handoff)
        return bytes(self._received_handoff)

    def submit_one_time_handoff(self, handoff: bytes) -> bool:
        process = self._process
        if (
            process is None
            or process.stdin is None
            or self._handoff_submitted
            or not self._received_handoff
            or type(handoff) is not bytes
            or handoff != bytes(self._received_handoff)
            or self._all_destroyed
        ):
            return False
        payload = handoff if handoff.endswith((b"\n", b"\r")) else handoff + b"\n"
        try:
            process.stdin.write(payload)
            process.stdin.flush()
            process.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            return False
        self._handoff_submitted = True
        return True

    def destroy_consumed_prompt_and_handoff(self) -> bool:
        if not self._handoff_submitted or self._all_destroyed:
            return False
        _wipe(self._prompt_stdout)
        _wipe(self._prompt_stderr)
        _wipe(self._received_handoff)
        self._consumed_destroyed = True
        return self.raw_buffer_byte_count == 0

    def finish_login(self) -> ClaudeBootstrapLoginCompletionEvidence:
        process = self._process
        if process is None or not self._consumed_destroyed or self._all_destroyed:
            raise RuntimeError("Claude bootstrap login cannot be finished")
        deadline = self._clock() + self._login_timeout_seconds
        bounded = True
        try:
            self._collect_until_exit(deadline)
        except (RuntimeError, TimeoutError):
            bounded = False
            self._terminate_and_reap()
        returncode = process.poll()
        if returncode is not None:
            try:
                process.wait(timeout=0)
                self._process_reaped = True
            except subprocess.TimeoutExpired:
                self._process_reaped = False
        materialized = False
        if self._process_reaped and returncode == 0 and bounded:
            try:
                materialized = self._credential_materialized() is True
            except BaseException:
                materialized = False
        return ClaudeBootstrapLoginCompletionEvidence(
            provider_process_exited=returncode is not None and self._process_reaped,
            exit_status_zero=returncode == 0,
            credential_materialized=materialized,
            final_output_bounded=bounded,
        )

    def scan_and_destroy_retained_output(
        self,
        scanner: ClaudePostLoginSecretScanner,
    ) -> ClaudeBootstrapRetainedOutputEvidence:
        if not self._process_reaped or self._all_destroyed or not callable(scanner):
            raise RuntimeError("Claude retained bootstrap output cannot be inspected")
        exposed = True
        scanned = False
        try:
            exposed = scanner(bytes(self._retained_stdout), bytes(self._retained_stderr))
            if type(exposed) is not bool:
                raise TypeError("Claude bootstrap scanner must return a boolean")
            scanned = True
        finally:
            _wipe(self._retained_stdout)
            _wipe(self._retained_stderr)
        return ClaudeBootstrapRetainedOutputEvidence(
            retained_surface_count=2,
            every_surface_scanned=scanned,
            secret_exposure_detected=exposed,
            retained_surfaces_destroyed=(
                len(self._retained_stdout) == 0 and len(self._retained_stderr) == 0
            ),
        )

    def destroy_all_raw_buffers(self) -> bool:
        if self._process is not None and self._process.poll() is None:
            self._terminate_and_reap()
        elif self._process is not None and not self._process_reaped:
            try:
                self._process.wait(timeout=0)
                self._process_reaped = True
            except subprocess.TimeoutExpired:
                self._process_reaped = False
        for buffer in (
            self._prompt_stdout,
            self._prompt_stderr,
            self._retained_stdout,
            self._retained_stderr,
            self._received_handoff,
        ):
            _wipe(buffer)
        self._close_pipes()
        self._all_destroyed = True
        return self.raw_buffer_byte_count == 0 and (self._process is None or self._process_reaped)

    def _collect_until_authorization_url(self, deadline: float) -> None:
        process = self._require_process()
        while True:
            self._read_ready_pipes(
                stdout_target=self._prompt_stdout,
                stderr_target=self._prompt_stderr,
                maximum_bytes=_MAXIMUM_PROMPT_BYTES,
                deadline=deadline,
            )
            combined = bytes(self._prompt_stdout) + b"\n" + bytes(self._prompt_stderr)
            if _AUTHORIZATION_URL_WITH_TERMINATOR.search(combined) is not None:
                return
            if process.poll() is not None:
                self._drain_available(
                    stdout_target=self._prompt_stdout,
                    stderr_target=self._prompt_stderr,
                    maximum_bytes=_MAXIMUM_PROMPT_BYTES,
                )
                raise RuntimeError("Claude bootstrap process exited before authorization")
            if self._clock() >= deadline:
                raise TimeoutError("Claude bootstrap authorization prompt timed out")

    def _collect_until_exit(self, deadline: float) -> None:
        process = self._require_process()
        while process.poll() is None:
            self._read_ready_pipes(
                stdout_target=self._retained_stdout,
                stderr_target=self._retained_stderr,
                maximum_bytes=_MAXIMUM_FINAL_OUTPUT_BYTES,
                deadline=deadline,
            )
            if self._clock() >= deadline:
                raise TimeoutError("Claude bootstrap login timed out")
        self._drain_available(
            stdout_target=self._retained_stdout,
            stderr_target=self._retained_stderr,
            maximum_bytes=_MAXIMUM_FINAL_OUTPUT_BYTES,
        )
        process.wait(timeout=0)
        self._process_reaped = True

    def _read_ready_pipes(
        self,
        *,
        stdout_target: bytearray,
        stderr_target: bytearray,
        maximum_bytes: int,
        deadline: float,
    ) -> None:
        process = self._require_process()
        assert process.stdout is not None
        assert process.stderr is not None
        timeout = max(0.0, min(0.05, deadline - self._clock()))
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, stdout_target)
            selector.register(process.stderr, selectors.EVENT_READ, stderr_target)
            events = selector.select(timeout)
        for key, _mask in events:
            self._read_pipe(key.fileobj.fileno(), key.data, maximum_bytes)

    def _drain_available(
        self,
        *,
        stdout_target: bytearray,
        stderr_target: bytearray,
        maximum_bytes: int,
    ) -> None:
        process = self._require_process()
        assert process.stdout is not None
        assert process.stderr is not None
        for stream, target in (
            (process.stdout, stdout_target),
            (process.stderr, stderr_target),
        ):
            while self._read_pipe(stream.fileno(), target, maximum_bytes):
                pass

    def _read_pipe(self, descriptor: int, target: bytearray, maximum_bytes: int) -> bool:
        try:
            chunk = os.read(descriptor, 64 * 1024)
        except BlockingIOError:
            return False
        if not chunk:
            return False
        if len(self._prompt_stdout) + len(self._prompt_stderr) > _MAXIMUM_PROMPT_BYTES:
            raise RuntimeError("Claude bootstrap prompt exceeded its limit")
        if len(self._retained_stdout) + len(self._retained_stderr) > _MAXIMUM_FINAL_OUTPUT_BYTES:
            raise RuntimeError("Claude bootstrap final output exceeded its limit")
        target.extend(chunk)
        total = (
            len(self._prompt_stdout) + len(self._prompt_stderr)
            if maximum_bytes == _MAXIMUM_PROMPT_BYTES
            else len(self._retained_stdout) + len(self._retained_stderr)
        )
        if total > maximum_bytes:
            raise RuntimeError("Claude bootstrap output exceeded its limit")
        return True

    def _terminate_and_reap(self) -> None:
        process = self._require_process()
        if process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        try:
            process.wait(timeout=5.0)
            self._process_reaped = True
        except subprocess.TimeoutExpired:
            self._process_reaped = False
        with suppress(BaseException):
            self._drain_available(
                stdout_target=self._retained_stdout,
                stderr_target=self._retained_stderr,
                maximum_bytes=_MAXIMUM_FINAL_OUTPUT_BYTES,
            )

    def _close_pipes(self) -> None:
        if self._process is None:
            return
        for stream in (self._process.stdin, self._process.stdout, self._process.stderr):
            if stream is not None and not stream.closed:
                with suppress(OSError):
                    stream.close()

    def _require_process(self) -> subprocess.Popen[bytes]:
        if self._process is None:
            raise RuntimeError("Claude bootstrap process was not started")
        return self._process


def _require_timeout(value: float, *, label: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
        or value > 900
    ):
        raise ValueError(f"{label} must be greater than zero and at most 900")


def _require_binary_pipes(process: subprocess.Popen[bytes]) -> None:
    if process.stdin is None or process.stdout is None or process.stderr is None:
        raise RuntimeError("Claude bootstrap process pipes are unavailable")


def _set_nonblocking_pipes(process: subprocess.Popen[bytes]) -> None:
    assert process.stdout is not None
    assert process.stderr is not None
    os.set_blocking(process.stdout.fileno(), False)
    os.set_blocking(process.stderr.fileno(), False)


def _wipe(buffer: bytearray) -> None:
    for index in range(len(buffer)):
        buffer[index] = 0
    buffer.clear()
