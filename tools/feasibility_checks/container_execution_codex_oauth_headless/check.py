"""Exercise two Codex turns with one access token in a disposable Linux HOME."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import sys
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, NoReturn

from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.coding_agent import AgentSessionContinuityError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentProcessRequest,
    AgentProcessResult,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy
from tools.feasibility_checks._support.credential_sandbox import (
    CredentialMaterial,
    CredentialSourceChanged,
    CredentialSourceRejected,
    open_credential_material,
)
from tools.feasibility_checks._support.sanitized_provider_process import (
    run_sanitized_provider_process,
)

PINNED_IMAGE = (
    "agent-memory-lab-provider-cli-feasibility:"
    "claude-2.1.185-codex-0.144.1"
)
PINNED_IMAGE_CONTENT_ID = (
    "sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc"
)
PINNED_IMAGE_PLATFORM = "linux/arm64"
PINNED_IMAGE_USER = "10001:10001"
PINNED_CODEX_VERSION = "0.144.1"
PINNED_DOCKER_EXECUTABLE = "/Applications/Docker.app/Contents/Resources/bin/docker"
PINNED_DOCKER_SHA256 = (
    "d47cb47a20588824b34d3cbce275a12d2095e9ce5cce14cb467899d7c788b0a1"
)
PINNED_DOCKER_SIZE = 41_292_240
MAXIMUM_TIMEOUT_SECONDS = 300.0
CONTAINER_WATCHDOG_SECONDS = 900
FIRST_RESPONSE = "AML_CODEX_OAUTH_ATTEMPT_ONE"
SECOND_RESPONSE = "AML_CODEX_OAUTH_ATTEMPT_TWO"
DISABLED_REFRESH_PLACEHOLDER = "agent-memory-lab-refresh-disabled"
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}")


class CodexOAuthCheckFailed(RuntimeError):
    """Sanitized feasibility failure with no provider output or credential data."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class CodexOAuthHeadlessEvidence:
    check: str
    status: str
    cli_version: str
    image_content_id: str
    image_platform: str
    image_user: str
    docker_client_sha256: str
    credential_profile: str
    access_token_fresh_for_check: bool
    refresh_token_staged: bool
    disabled_refresh_placeholder_installed: bool
    forced_refresh_requested: bool
    attempts_completed: int
    logical_session_stable: bool
    provider_thread_resumed: bool
    sensitive_tools_disabled: bool
    tool_actions_observed: int
    isolated_auth_private_regular_file: bool
    isolated_refresh_field_present: bool
    isolated_auth_unchanged_after_status: bool
    isolated_auth_unchanged_after_attempts: bool
    isolated_auth_changed_during_attempts: bool
    host_credential_unchanged: bool
    refresh_observation: str
    refresh_gate: str
    secret_exposure_detected: bool
    container_removed: bool


@dataclass(frozen=True)
class _IsolatedAuthState:
    private_regular_file: bool
    has_access_material: bool
    has_refresh_token: bool


class _CodexContainerTransport(AgentProcessTransport):
    def __init__(
        self,
        *,
        docker_executable: str,
        container_name: str,
        timeout_seconds: float,
        credential_material,
    ) -> None:
        self._docker_executable = docker_executable
        self._container_name = container_name
        self._timeout_seconds = timeout_seconds
        self._credential_material = credential_material
        self._expected_responses = iter((FIRST_RESPONSE, SECOND_RESPONSE))
        self.requests: list[AgentProcessRequest] = []
        self.provider_failure_kind: str | None = None

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        if request.environment:
            raise CodexOAuthCheckFailed("unexpected_agent_environment")
        if request.working_directory not in (PurePosixPath("."), PurePosixPath("/workspace")):
            raise CodexOAuthCheckFailed("unexpected_agent_working_directory")
        expected_response = next(self._expected_responses, None)
        if expected_response is None:
            raise CodexOAuthCheckFailed("unexpected_provider_invocation")
        self.requests.append(request)
        result = run_sanitized_provider_process(
            arguments=(
                self._docker_executable,
                "exec",
                "--workdir",
                "/workspace",
                self._container_name,
                *_disable_sensitive_tools(request.arguments),
            ),
            environment_allowlist={},
            timeout_seconds=self._timeout_seconds,
            parse_stdout=lambda output: _require_exact_codex_response(
                output, expected_response
            ),
            credential_material=(self._credential_material,),
        )
        if not result.succeeded:
            failure = result.failure
            assert failure is not None
            self.provider_failure_kind = failure.kind.value
            raise CodexOAuthCheckFailed(f"provider_{failure.kind.value}")
        output = result.parsed_output
        assert isinstance(output, str)
        return AgentProcessResult(exit_code=0, stdout=output, stderr="")


def _require_exact_codex_response(output: str, expected_response: str) -> str:
    thread_started = 0
    turn_completed = 0
    responses: list[str] = []
    try:
        lines = output.splitlines()
        if not lines:
            raise ValueError
        for line in lines:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError
            event_type = event["type"]
            if event_type == "thread.started":
                thread_started += 1
            elif event_type == "turn.completed":
                turn_completed += 1
            elif event_type in ("item.started", "item.updated", "item.completed"):
                item = event.get("item")
                if not isinstance(item, dict):
                    raise ValueError
                item_type = item.get("type")
                if item_type not in ("agent_message", "reasoning"):
                    raise ValueError
                if event_type == "item.completed" and item_type == "agent_message":
                    text = item.get("text")
                    if not isinstance(text, str):
                        raise ValueError
                    responses.append(text.strip())
            elif event_type != "turn.started":
                raise ValueError
        if thread_started != 1 or turn_completed != 1 or responses != [expected_response]:
            raise ValueError
    except (json.JSONDecodeError, TypeError, ValueError):
        raise ValueError("Codex feasibility output schema is invalid") from None
    return output


def _disable_sensitive_tools(arguments: tuple[str, ...]) -> tuple[str, ...]:
    if not arguments or arguments[0] != "codex":
        raise CodexOAuthCheckFailed("unexpected_agent_executable")
    return (
        arguments[0],
        "--disable",
        "shell_tool",
        "--disable",
        "unified_exec",
        "--disable",
        "js_repl",
        "--disable",
        "js_repl_tools_only",
        *arguments[1:],
    )


def _parse_image_contract(output: str) -> bool:
    expected = (
        f'{PINNED_IMAGE_CONTENT_ID} {PINNED_IMAGE_PLATFORM} '
        f'{json.dumps(PINNED_IMAGE_USER)}'
    )
    if output.strip() != expected:
        raise ValueError("image contract is invalid")
    return True


def _verify_pinned_docker_client() -> None:
    descriptor: int | None = None
    try:
        descriptor = os.open(
            PINNED_DOCKER_EXECUTABLE,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
        before = os.fstat(descriptor)
        before_identity = (
            before.st_dev,
            before.st_ino,
            before.st_uid,
            before.st_gid,
            stat.S_IMODE(before.st_mode),
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or stat.S_IMODE(before.st_mode) & 0o022
            or before.st_size != PINNED_DOCKER_SIZE
        ):
            raise ValueError
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        after = os.fstat(descriptor)
        after_identity = (
            after.st_dev,
            after.st_ino,
            after.st_uid,
            after.st_gid,
            stat.S_IMODE(after.st_mode),
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        if before_identity != after_identity or digest.hexdigest() != PINNED_DOCKER_SHA256:
            raise ValueError
    except (OSError, ValueError):
        raise CodexOAuthCheckFailed("docker_client_contract_invalid") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _container_run_arguments(
    docker_executable: str,
    container_name: str,
    image: str,
) -> tuple[str, ...]:
    return (
        docker_executable,
        "run",
        "--detach",
        "--rm",
        "--pull",
        "never",
        "--name",
        container_name,
        "--label",
        "agent-memory-lab.feasibility=codex-oauth-headless",
        "--read-only",
        "--tmpfs",
        "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/workspace:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "256",
        "--memory",
        "2g",
        "--cpus",
        "2",
        "--log-driver",
        "none",
        "--network",
        "bridge",
        "--env",
        "HOME=/home/agent",
        "--env",
        "CODEX_HOME=/home/agent/.codex",
        "--workdir",
        "/workspace",
        image,
        "sleep",
        str(CONTAINER_WATCHDOG_SECONDS),
    )


def _parse_container_id(output: str) -> str:
    container_id = output.strip()
    if _CONTAINER_ID.fullmatch(container_id) is None:
        raise ValueError("container id schema is invalid")
    return container_id


def _parse_isolated_auth_state(output: str) -> _IsolatedAuthState:
    value = json.loads(output)
    if not isinstance(value, dict) or set(value) != {
        "private_regular_file",
        "has_access_material",
        "has_refresh_token",
    }:
        raise ValueError("isolated auth state schema is invalid")
    if any(type(item) is not bool for item in value.values()):
        raise ValueError("isolated auth state schema is invalid")
    return _IsolatedAuthState(**value)


def _parse_unchanged_state(output: str) -> bool:
    value = json.loads(output)
    if not isinstance(value, dict) or set(value) != {"unchanged"}:
        raise ValueError("isolated auth comparison schema is invalid")
    unchanged = value["unchanged"]
    if type(unchanged) is not bool:
        raise ValueError("isolated auth comparison schema is invalid")
    return unchanged


def _parse_freshness_state(output: str) -> bool:
    value = json.loads(output)
    if not isinstance(value, dict) or set(value) != {"fresh"}:
        raise ValueError("access token freshness schema is invalid")
    fresh = value["fresh"]
    if type(fresh) is not bool:
        raise ValueError("access token freshness schema is invalid")
    return fresh


def _stream_minimal_managed_auth(
    material: CredentialMaterial,
    destination: BinaryIO,
) -> None:
    destination.write(b'{"OPENAI_API_KEY":null,"tokens":{"access_token":')
    material.write_json_string_literal_to(destination, ("tokens", "access_token"))
    destination.write(b',"id_token":')
    material.write_json_string_literal_to(destination, ("tokens", "id_token"))
    destination.write(b',"account_id":')
    material.write_json_string_literal_to(destination, ("tokens", "account_id"))
    destination.write(
        b',"refresh_token":'
        + json.dumps(DISABLED_REFRESH_PLACEHOLDER).encode("ascii")
        + b'},"last_refresh":'
    )
    material.write_json_string_literal_to(destination, ("last_refresh",))
    destination.write(b"}\n")


def _run_required(
    *,
    stage: str,
    arguments: tuple[str, ...],
    timeout_seconds: float,
    parser,
    material,
    write_stdin=None,
):
    result = run_sanitized_provider_process(
        arguments=arguments,
        environment_allowlist={},
        timeout_seconds=timeout_seconds,
        parse_stdout=parser,
        credential_material=(material,),
        write_stdin=write_stdin,
    )
    if not result.succeeded:
        failure = result.failure
        assert failure is not None
        raise CodexOAuthCheckFailed(f"{stage}_{failure.kind.value}")
    return result.parsed_output


def _remove_container(
    docker_executable: str,
    container_reference: str,
    timeout_seconds: float,
    material,
) -> bool:
    is_id = _CONTAINER_ID.fullmatch(container_reference) is not None
    is_name = re.fullmatch(r"[a-z0-9-]+", container_reference) is not None
    if not is_id and not is_name:
        return False
    run_sanitized_provider_process(
        arguments=(docker_executable, "rm", "--force", container_reference),
        environment_allowlist={},
        timeout_seconds=timeout_seconds,
        parse_stdout=lambda output: None,
        credential_material=(material,),
    )
    listed = run_sanitized_provider_process(
        arguments=(
            docker_executable,
            "ps",
            "--all",
            "--filter",
            (
                f"id={container_reference}"
                if is_id
                else f"name=^/{container_reference}$"
            ),
            "--format",
            "{{.ID}}",
        ),
        environment_allowlist={},
        timeout_seconds=timeout_seconds,
        parse_stdout=_parse_absent_container,
        credential_material=(material,),
    )
    return listed.succeeded and listed.parsed_output is True


def _parse_absent_container(output: str) -> bool:
    if output.strip():
        raise ValueError("credential-bearing container is still present")
    return True


def _attempt_container_cleanup(
    docker_executable: str,
    container_reference: str,
    timeout_seconds: float,
    material,
) -> bool:
    try:
        return _remove_container(
            docker_executable,
            container_reference,
            timeout_seconds,
            material,
        )
    except BaseException:
        return False


def _require_isolated_auth_unchanged(
    *,
    stage: str,
    docker_executable: str,
    container_name: str,
    timeout_seconds: float,
    material,
) -> bool:
    unchanged = _run_required(
        stage=stage,
        arguments=(
            docker_executable,
            "exec",
            container_name,
            "node",
            "-e",
            _AUTH_COMPARE_SCRIPT,
        ),
        timeout_seconds=timeout_seconds,
        parser=_parse_unchanged_state,
        material=material,
    )
    if unchanged is not True:
        raise CodexOAuthCheckFailed("isolated_auth_changed")
    return True


def run_check(
    *,
    credential_source: Path,
    timeout_seconds: float = 300.0,
) -> CodexOAuthHeadlessEvidence:
    """Run the authorized access-token-only check and return boolean evidence."""

    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
        or timeout_seconds > MAXIMUM_TIMEOUT_SECONDS
    ):
        raise ValueError(
            f"timeout_seconds must be greater than zero and at most "
            f"{MAXIMUM_TIMEOUT_SECONDS:g}"
        )
    _verify_pinned_docker_client()
    docker_executable = PINNED_DOCKER_EXECUTABLE
    container_name = f"aml-codex-oauth-{uuid.uuid4().hex}"
    container_id: str | None = None
    container_may_exist = False
    container_removed = False
    with open_credential_material(credential_source) as material:
        primary_error: BaseException | None = None
        try:
            def stream_access_token(destination: BinaryIO) -> None:
                material.write_json_string_to(
                    destination, ("tokens", "access_token")
                )
                destination.write(b"\n")

            freshness_required_seconds = max(1800, int(timeout_seconds * 3))
            access_token_fresh = _run_required(
                stage="access_token_freshness",
                arguments=(
                    sys.executable,
                    "-c",
                    _JWT_FRESHNESS_SCRIPT,
                    str(freshness_required_seconds),
                ),
                timeout_seconds=5.0,
                parser=_parse_freshness_state,
                material=material,
                write_stdin=stream_access_token,
            )
            if access_token_fresh is not True:
                raise CodexOAuthCheckFailed("access_token_not_fresh_enough")
            _run_required(
                stage="image_inspect",
                arguments=(
                    docker_executable,
                    "image",
                    "inspect",
                    PINNED_IMAGE,
                    "--format",
                    "{{.Id}} {{.Os}}/{{.Architecture}} {{json .Config.User}}",
                ),
                timeout_seconds=timeout_seconds,
                parser=_parse_image_contract,
                material=material,
            )
            container_may_exist = True
            container_id = _run_required(
                stage="container_start",
                arguments=_container_run_arguments(
                    docker_executable, container_name, PINNED_IMAGE_CONTENT_ID
                ),
                timeout_seconds=timeout_seconds,
                parser=_parse_container_id,
                material=material,
            )
            assert isinstance(container_id, str)

            def stream_managed_auth(destination: BinaryIO) -> None:
                _stream_minimal_managed_auth(material, destination)

            _run_required(
                stage="isolated_auth_stage",
                arguments=(
                    docker_executable,
                    "exec",
                    "--interactive",
                    container_name,
                    "sh",
                    "-c",
                    'set -eu; umask 077; mkdir -p "$CODEX_HOME"; '
                    'cat > "$CODEX_HOME/auth.json"; '
                    'chmod 600 "$CODEX_HOME/auth.json"',
                ),
                timeout_seconds=timeout_seconds,
                parser=lambda output: True,
                material=material,
                write_stdin=stream_managed_auth,
            )
            auth_state = _run_required(
                stage="isolated_auth_inspect",
                arguments=(
                    docker_executable,
                    "exec",
                    container_name,
                    "node",
                    "-e",
                    _AUTH_STATE_SCRIPT,
                ),
                timeout_seconds=timeout_seconds,
                parser=_parse_isolated_auth_state,
                material=material,
            )
            assert isinstance(auth_state, _IsolatedAuthState)
            if (
                not auth_state.private_regular_file
                or not auth_state.has_access_material
                or not auth_state.has_refresh_token
            ):
                raise CodexOAuthCheckFailed("isolated_auth_state_invalid")
            _run_required(
                stage="isolated_auth_baseline",
                arguments=(
                    docker_executable,
                    "exec",
                    container_name,
                    "sh",
                    "-c",
                    'umask 077; cp "$CODEX_HOME/auth.json" /tmp/auth-baseline.json',
                ),
                timeout_seconds=timeout_seconds,
                parser=lambda output: None,
                material=material,
            )
            _run_required(
                stage="isolated_auth_status",
                arguments=(
                    docker_executable,
                    "exec",
                    container_name,
                    "codex",
                    "login",
                    "status",
                ),
                timeout_seconds=timeout_seconds,
                parser=lambda output: True,
                material=material,
            )
            isolated_auth_unchanged_after_status = (
                _require_isolated_auth_unchanged(
                    stage="isolated_auth_compare_after_status",
                    docker_executable=docker_executable,
                    container_name=container_name,
                    timeout_seconds=timeout_seconds,
                    material=material,
                )
            )

            first_prompt = (
                "Do not use tools. Reply with exactly this token and nothing else: "
                f"{FIRST_RESPONSE}"
            )
            second_prompt = (
                "Do not use tools. Reply with exactly this token and nothing else: "
                f"{SECOND_RESPONSE}"
            )
            agent = CodexCodingAgent(executable="codex")
            session = agent.start_coding_task_session(
                StartCodingTaskSessionRequest(
                    benchmark_run_id="feasibility-only-not-a-benchmark-run",
                    scenario_id="minimal-harness-scenario",
                    coding_task_id="codex-oauth-headless-continuation",
                    task_position=1,
                    initial_input=first_prompt,
                )
            )
            transport = _CodexContainerTransport(
                docker_executable=docker_executable,
                container_name=container_name,
                timeout_seconds=timeout_seconds,
                credential_material=material,
            )
            policy = AttemptPolicy(
                max_attempts_per_coding_task=2,
                agent_phase_timeout_seconds=max(1, int(timeout_seconds)),
            )
            try:
                first = session.run_agent_phase(
                    AgentPhaseRequest("attempt-1", first_prompt, policy), transport
                )
                second = session.run_agent_phase(
                    AgentPhaseRequest("attempt-2", second_prompt, policy), transport
                )
            except AgentSessionContinuityError:
                if transport.provider_failure_kind is not None:
                    raise CodexOAuthCheckFailed(
                        f"provider_{transport.provider_failure_kind}"
                    ) from None
                raise CodexOAuthCheckFailed(
                    "provider_session_continuity_unproven"
                ) from None
            summary = session.finalize(
                FinalizeCodingTaskSessionRequest(
                    coding_task_id="codex-oauth-headless-continuation"
                ),
                transport,
            )
            isolated_auth_unchanged_after_attempts = (
                _require_isolated_auth_unchanged(
                    stage="isolated_auth_compare_after_attempts",
                    docker_executable=docker_executable,
                    container_name=container_name,
                    timeout_seconds=timeout_seconds,
                    material=material,
                )
            )
            if len(transport.requests) != 2:
                raise CodexOAuthCheckFailed("provider_invocation_count_invalid")
            if first.tool_action_count != 0 or second.tool_action_count != 0:
                raise CodexOAuthCheckFailed("provider_tool_action_observed")
            provider_thread_resumed = "resume" in transport.requests[1].arguments
            logical_session_stable = (
                first.agent_session_id
                == second.agent_session_id
                == session.agent_session_id
                == summary.agent_session_id
            )
            if not provider_thread_resumed or not logical_session_stable:
                raise CodexOAuthCheckFailed("session_continuity_invalid")
        except BaseException as error:
            primary_error = error
            raise
        finally:
            container_removed = not container_may_exist or _attempt_container_cleanup(
                docker_executable,
                container_id or container_name,
                timeout_seconds,
                material,
            )
            if not container_removed:
                if isinstance(primary_error, CodexOAuthCheckFailed):
                    raise CodexOAuthCheckFailed(
                        f"{primary_error.kind}_and_container_cleanup_failed"
                    ) from primary_error
                if primary_error is not None:
                    raise CodexOAuthCheckFailed(
                        "check_error_and_container_cleanup_failed"
                    ) from primary_error
                raise CodexOAuthCheckFailed("container_cleanup_failed")

    return CodexOAuthHeadlessEvidence(
        check="container_execution_codex_oauth_headless",
        status="passed",
        cli_version=PINNED_CODEX_VERSION,
        image_content_id=PINNED_IMAGE_CONTENT_ID,
        image_platform=PINNED_IMAGE_PLATFORM,
        image_user=PINNED_IMAGE_USER,
        docker_client_sha256=PINNED_DOCKER_SHA256,
        credential_profile="managed_auth_with_disabled_refresh_placeholder",
        access_token_fresh_for_check=True,
        refresh_token_staged=False,
        disabled_refresh_placeholder_installed=True,
        forced_refresh_requested=False,
        attempts_completed=2,
        logical_session_stable=logical_session_stable,
        provider_thread_resumed=provider_thread_resumed,
        sensitive_tools_disabled=True,
        tool_actions_observed=0,
        isolated_auth_private_regular_file=auth_state.private_regular_file,
        isolated_refresh_field_present=auth_state.has_refresh_token,
        isolated_auth_unchanged_after_status=isolated_auth_unchanged_after_status,
        isolated_auth_unchanged_after_attempts=isolated_auth_unchanged_after_attempts,
        isolated_auth_changed_during_attempts=False,
        host_credential_unchanged=True,
        refresh_observation="not_exercised",
        refresh_gate="not_exercised_no_forced_refresh",
        secret_exposure_detected=False,
        container_removed=container_removed,
    )


_AUTH_STATE_SCRIPT = """
const fs = require('fs');
const path = process.env.CODEX_HOME + '/auth.json';
const stat = fs.statSync(path);
const auth = JSON.parse(fs.readFileSync(path, 'utf8'));
const tokens = auth.tokens && typeof auth.tokens === 'object' ? auth.tokens : {};
const result = {
  private_regular_file: stat.isFile() && (stat.mode & 0o777) === 0o600,
  has_access_material:
    (typeof auth.OPENAI_API_KEY === 'string' && auth.OPENAI_API_KEY.length > 0) ||
    (typeof tokens.access_token === 'string' && tokens.access_token.length > 0),
  has_refresh_token:
    (typeof auth.refresh_token === 'string' && auth.refresh_token.length > 0) ||
    (typeof tokens.refresh_token === 'string' && tokens.refresh_token.length > 0),
};
process.stdout.write(JSON.stringify(result));
"""

_AUTH_COMPARE_SCRIPT = """
const fs = require('fs');
const current = fs.readFileSync(process.env.CODEX_HOME + '/auth.json');
const baseline = fs.readFileSync('/tmp/auth-baseline.json');
process.stdout.write(JSON.stringify({unchanged: current.equals(baseline)}));
"""

_JWT_FRESHNESS_SCRIPT = """
import base64
import json
import sys
import time

required_seconds = int(sys.argv[1])
token = sys.stdin.read().strip()
try:
    payload = token.split('.')[1]
    padding = '=' * (-len(payload) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload + padding))
    expiration = claims.get('exp')
    fresh = (
        not isinstance(expiration, bool)
        and isinstance(expiration, (int, float))
        and expiration - time.time() >= required_seconds
    )
except Exception:
    fresh = False
print(json.dumps({'fresh': fresh}))
"""


def _fail(kind: str) -> NoReturn:
    print(
        json.dumps(
            {
                "check": "container_execution_codex_oauth_headless",
                "status": "failed",
                "failure_kind": kind,
            },
            sort_keys=True,
        )
    )
    raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--credential-source", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=float, default=300.0)
    arguments = parser.parse_args(argv)
    try:
        evidence = run_check(
            credential_source=arguments.credential_source,
            timeout_seconds=arguments.timeout_seconds,
        )
    except CredentialSourceRejected:
        _fail("credential_source_rejected")
    except CredentialSourceChanged:
        _fail("credential_source_changed")
    except CodexOAuthCheckFailed as error:
        _fail(error.kind)
    except ValueError:
        _fail("invalid_check_arguments")
    except Exception:
        _fail("unexpected_check_failure")
    print(json.dumps(asdict(evidence), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
