"""Secret-containing Claude subscription bootstrap relay.

Only this module is allowed to see the bounded authorization prompt and
one-time browser handoff.  Callers receive fixed-shape evidence, never URLs,
codes, state values, PKCE material, or provider output.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from typing import Protocol
from urllib.parse import parse_qsl, urlsplit

_AUTHORIZE_HOST = "claude.com"
_AUTHORIZE_PATH = "/cai/oauth/authorize"
_CALLBACK_HOST = "platform.claude.com"
_CALLBACK_PATH = "/oauth/code/callback"
_CALLBACK_URL = f"https://{_CALLBACK_HOST}{_CALLBACK_PATH}"
_CLAUDE_SUBSCRIPTION_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
_CLAUDE_SUBSCRIPTION_SCOPES = frozenset(
    {
        "org:create_api_key",
        "user:profile",
        "user:inference",
        "user:sessions:claude_code",
        "user:mcp_servers",
        "user:file_upload",
    }
)
_MAXIMUM_PROMPT_BYTES = 256 * 1024
_MAXIMUM_HANDOFF_BYTES = 16 * 1024
_MAXIMUM_QUERY_BYTES = 32 * 1024
_URL_PATTERN = re.compile(r"https://[^\s<>\"']+")
_INVALID_PERCENT_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_ONE_TIME_VALUE = re.compile(r"[A-Za-z0-9._~+/=-]{16,4096}\Z", re.ASCII)
_AUTHORIZATION_METADATA_KEYS = frozenset(
    {
        "client_id",
        "code",
        "code_challenge_method",
        "redirect_uri",
        "response_type",
        "scope",
    }
)
_AUTHORIZATION_SECRET_KEYS = ("state", "code_challenge")
_ALLOWED_AUTHORIZATION_QUERY_KEYS = _AUTHORIZATION_METADATA_KEYS | frozenset(
    _AUTHORIZATION_SECRET_KEYS
)
_REQUIRED_AUTHORIZATION_QUERY_KEYS = frozenset(
    {
        "client_id",
        "code",
        "code_challenge",
        "code_challenge_method",
        "redirect_uri",
        "response_type",
        "scope",
        "state",
    }
)


@dataclass(frozen=True)
class ClaudeBootstrapLoginCompletionEvidence:
    provider_process_exited: bool
    exit_status_zero: bool
    credential_materialized: bool
    final_output_bounded: bool

    def __post_init__(self) -> None:
        _require_exact_boolean_fields(self)


@dataclass(frozen=True)
class ClaudeBootstrapRetainedOutputEvidence:
    retained_surface_count: int
    every_surface_scanned: bool
    secret_exposure_detected: bool
    retained_surfaces_destroyed: bool

    def __post_init__(self) -> None:
        if type(self.retained_surface_count) is not int or self.retained_surface_count < 1:
            raise ValueError("retained_surface_count must be a positive integer")
        for name in (
            "every_surface_scanned",
            "secret_exposure_detected",
            "retained_surfaces_destroyed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")


@dataclass(frozen=True)
class ClaudeSubscriptionBootstrapRelayEvidence:
    official_claudeai_flow_used: bool
    authorization_url_allowlisted: bool
    official_authorization_url_relayed: bool
    authorization_query_fields_unique: bool
    initial_one_time_value_count: int
    registered_one_time_value_count: int
    initial_values_registered_before_browser_relay: bool
    handoff_values_registered_before_provider_relay: bool
    raw_bootstrap_streams_returned: bool
    raw_bootstrap_streams_persisted: bool
    login_completion: ClaudeBootstrapLoginCompletionEvidence
    post_login_credential_scanner_initialized: bool
    retained_output: ClaudeBootstrapRetainedOutputEvidence
    serialized_evidence_scanned: bool
    serialized_evidence_secret_free: bool
    all_raw_buffers_destroyed: bool

    def __post_init__(self) -> None:
        for name in (
            "official_claudeai_flow_used",
            "authorization_url_allowlisted",
            "official_authorization_url_relayed",
            "authorization_query_fields_unique",
            "initial_values_registered_before_browser_relay",
            "handoff_values_registered_before_provider_relay",
            "raw_bootstrap_streams_returned",
            "raw_bootstrap_streams_persisted",
            "post_login_credential_scanner_initialized",
            "serialized_evidence_scanned",
            "serialized_evidence_secret_free",
            "all_raw_buffers_destroyed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")
        if (
            type(self.initial_one_time_value_count) is not int
            or self.initial_one_time_value_count < 2
            or type(self.registered_one_time_value_count) is not int
            or self.registered_one_time_value_count < self.initial_one_time_value_count + 1
        ):
            raise ValueError("one-time value registration counts are incomplete")
        if type(self.login_completion) is not ClaudeBootstrapLoginCompletionEvidence:
            raise TypeError("login_completion evidence is invalid")
        if type(self.retained_output) is not ClaudeBootstrapRetainedOutputEvidence:
            raise TypeError("retained_output evidence is invalid")


class ClaudeBootstrapRawIO(Protocol):
    """The only capability allowed to relay raw OAuth bootstrap material."""

    def read_bounded_authorization_prompt(self) -> tuple[bytes, bytes]: ...

    def relay_official_browser_url(self, authorization_url: str) -> bool: ...

    def receive_bounded_one_time_handoff(self) -> bytes: ...

    def submit_one_time_handoff(self, handoff: bytes) -> bool: ...

    def destroy_consumed_prompt_and_handoff(self) -> bool: ...

    def finish_login(self) -> ClaudeBootstrapLoginCompletionEvidence: ...

    def scan_and_destroy_retained_output(
        self,
        scanner: ClaudePostLoginSecretScanner,
    ) -> ClaudeBootstrapRetainedOutputEvidence: ...

    def destroy_all_raw_buffers(self) -> bool: ...


class ClaudeBootstrapSecretRegistrar(Protocol):
    def register(self, values: tuple[str, ...]) -> int: ...


class ClaudePostLoginSecretScanner(Protocol):
    def initialize(self) -> bool: ...

    def __call__(self, stdout: bytes, stderr: bytes) -> bool: ...


class ClaudeBootstrapRelayFailed(RuntimeError):
    """A fixed identifier that cannot contain provider or OAuth material."""

    def __init__(self, kind: str) -> None:
        if not isinstance(kind, str) or not kind or not kind.replace("_", "").isalnum():
            raise ValueError("bootstrap failure kind must be one sanitized identifier")
        self.kind = kind
        super().__init__(kind)


class _BootstrapStageFailed(RuntimeError):
    def __init__(self, kind: str) -> None:
        self.kind = kind
        super().__init__(kind)


@dataclass(frozen=True)
class _ParsedAuthorizationPrompt:
    authorization_url: str = field(repr=False)
    state: str = field(repr=False)
    one_time_values: tuple[str, ...] = field(repr=False)


def execute_claude_subscription_bootstrap_relay(
    *,
    raw_io: ClaudeBootstrapRawIO,
    secret_registrar: ClaudeBootstrapSecretRegistrar,
    post_login_scanner: ClaudePostLoginSecretScanner,
) -> ClaudeSubscriptionBootstrapRelayEvidence:
    """Run the official URL/handoff relay without returning a raw bootstrap byte."""

    failure_kind = "authorization_prompt_rejected"
    all_raw_buffers_destroyed = False
    try:
        prompt = raw_io.read_bounded_authorization_prompt()
        parsed = _parse_authorization_prompt(prompt)

        failure_kind = "initial_secret_registration_failed"
        registered_count = secret_registrar.register(parsed.one_time_values)
        if registered_count != len(parsed.one_time_values):
            raise _BootstrapStageFailed(failure_kind)

        failure_kind = "browser_relay_failed"
        if raw_io.relay_official_browser_url(parsed.authorization_url) is not True:
            raise _BootstrapStageFailed(failure_kind)

        failure_kind = "one_time_handoff_rejected"
        handoff = raw_io.receive_bounded_one_time_handoff()
        handoff_values = _parse_one_time_handoff(handoff, expected_state=parsed.state)

        failure_kind = "handoff_secret_registration_failed"
        registered_count = secret_registrar.register(handoff_values)
        expected_registered_count = len(set((*parsed.one_time_values, *handoff_values)))
        if registered_count != expected_registered_count:
            raise _BootstrapStageFailed(failure_kind)

        failure_kind = "handoff_relay_failed"
        if raw_io.submit_one_time_handoff(handoff) is not True:
            raise _BootstrapStageFailed(failure_kind)

        failure_kind = "raw_buffer_destruction_failed"
        if raw_io.destroy_consumed_prompt_and_handoff() is not True:
            raise _BootstrapStageFailed(failure_kind)

        failure_kind = "subscription_login_failed"
        login_completion = raw_io.finish_login()
        if type(login_completion) is not ClaudeBootstrapLoginCompletionEvidence:
            raise _BootstrapStageFailed(failure_kind)
        completion_failure_kind = _login_completion_failure_kind(login_completion)
        if completion_failure_kind is not None:
            raise _BootstrapStageFailed(completion_failure_kind)

        failure_kind = "post_login_scanner_failed"
        if post_login_scanner.initialize() is not True:
            raise _BootstrapStageFailed(failure_kind)

        failure_kind = "retained_output_inspection_failed"
        retained_output = raw_io.scan_and_destroy_retained_output(post_login_scanner)
        if type(retained_output) is not ClaudeBootstrapRetainedOutputEvidence:
            raise _BootstrapStageFailed(failure_kind)
        if retained_output.secret_exposure_detected:
            raise _BootstrapStageFailed("retained_output_secret_exposure")
        if (
            retained_output.every_surface_scanned is not True
            or retained_output.retained_surfaces_destroyed is not True
        ):
            raise _BootstrapStageFailed(failure_kind)

        failure_kind = "raw_buffer_destruction_failed"
        if raw_io.destroy_all_raw_buffers() is not True:
            raise _BootstrapStageFailed(failure_kind)
        all_raw_buffers_destroyed = True

        evidence = ClaudeSubscriptionBootstrapRelayEvidence(
            official_claudeai_flow_used=True,
            authorization_url_allowlisted=True,
            official_authorization_url_relayed=True,
            authorization_query_fields_unique=True,
            initial_one_time_value_count=len(parsed.one_time_values),
            registered_one_time_value_count=registered_count,
            initial_values_registered_before_browser_relay=True,
            handoff_values_registered_before_provider_relay=True,
            raw_bootstrap_streams_returned=False,
            raw_bootstrap_streams_persisted=False,
            login_completion=login_completion,
            post_login_credential_scanner_initialized=True,
            retained_output=retained_output,
            serialized_evidence_scanned=True,
            serialized_evidence_secret_free=True,
            all_raw_buffers_destroyed=True,
        )
        failure_kind = "serialized_evidence_secret_exposure"
        serialized = json.dumps(
            asdict(evidence),
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if post_login_scanner(serialized, b"") is not False:
            raise _BootstrapStageFailed(failure_kind)
        return evidence
    except _BootstrapStageFailed as error:
        failure_kind = error.kind
    except BaseException:
        pass

    if not all_raw_buffers_destroyed and not _destroy_all_raw_buffers(raw_io):
        failure_kind = "raw_buffer_destruction_failed"
    raise ClaudeBootstrapRelayFailed(failure_kind) from None


def _login_completion_failure_kind(
    evidence: ClaudeBootstrapLoginCompletionEvidence,
) -> str | None:
    """Return the first unproven completion field in fixed lifecycle order."""

    if evidence.provider_process_exited is not True:
        return "provider_process_exited_false"
    if evidence.exit_status_zero is not True:
        return "exit_status_zero_false"
    if evidence.credential_materialized is not True:
        return "credential_materialized_false"
    if evidence.final_output_bounded is not True:
        return "final_output_bounded_false"
    return None


def _parse_authorization_prompt(
    prompt: tuple[bytes, bytes],
) -> _ParsedAuthorizationPrompt:
    if (
        type(prompt) is not tuple
        or len(prompt) != 2
        or any(type(stream) is not bytes for stream in prompt)
    ):
        raise ValueError("authorization prompt shape is invalid")
    stdout, stderr = prompt
    if len(stdout) + len(stderr) > _MAXIMUM_PROMPT_BYTES:
        raise ValueError("authorization prompt exceeds its byte limit")
    try:
        text = stdout.decode("utf-8") + "\n" + stderr.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("authorization prompt is not UTF-8") from None
    _require_plain_prompt_text(text)
    urls = _URL_PATTERN.findall(text)
    if len(urls) != 1:
        raise ValueError("authorization prompt must contain exactly one HTTPS URL")
    authorization_url = urls[0]
    query = _parse_exact_https_url(
        authorization_url,
        expected_host=_AUTHORIZE_HOST,
        expected_path=_AUTHORIZE_PATH,
        allow_fragment=False,
    )
    values = _parse_unique_query(query, maximum_fields=16)
    keys = frozenset(values)
    if not _REQUIRED_AUTHORIZATION_QUERY_KEYS.issubset(keys) or not keys.issubset(
        _ALLOWED_AUTHORIZATION_QUERY_KEYS
    ):
        raise ValueError("authorization query shape is unsupported")
    if values["response_type"] != "code":
        raise ValueError("authorization response_type is unsupported")
    if values["code_challenge_method"] != "S256":
        raise ValueError("authorization PKCE method is unsupported")
    if values["code"] != "true":
        raise ValueError("authorization code mode is unsupported")
    if values["redirect_uri"] != _CALLBACK_URL:
        raise ValueError("authorization redirect is unsupported")
    if values["client_id"] != _CLAUDE_SUBSCRIPTION_CLIENT_ID:
        raise ValueError("authorization client id is not the pinned subscription client")
    scopes = values["scope"].split(" ")
    if (
        any(not scope for scope in scopes)
        or len(set(scopes)) != len(scopes)
        or frozenset(scopes) != _CLAUDE_SUBSCRIPTION_SCOPES
    ):
        raise ValueError("authorization scopes are not the pinned subscription scopes")
    one_time_values = tuple(values[key] for key in _AUTHORIZATION_SECRET_KEYS if key in values)
    if any(_ONE_TIME_VALUE.fullmatch(value) is None for value in one_time_values):
        raise ValueError("authorization one-time value is invalid")
    if len(set(one_time_values)) != len(one_time_values):
        raise ValueError("authorization one-time values must be distinct")
    return _ParsedAuthorizationPrompt(
        authorization_url=authorization_url,
        state=values["state"],
        one_time_values=one_time_values,
    )


def _parse_one_time_handoff(
    handoff: bytes,
    *,
    expected_state: str,
) -> tuple[str, str]:
    if type(handoff) is not bytes or not 1 <= len(handoff) <= _MAXIMUM_HANDOFF_BYTES:
        raise ValueError("one-time handoff is not bounded bytes")
    try:
        value = handoff.decode("utf-8").strip(" \t\r\n")
    except UnicodeDecodeError:
        raise ValueError("one-time handoff is not UTF-8") from None
    if not value or any(character.isspace() for character in value):
        raise ValueError("one-time handoff contains unsupported whitespace")
    if value.startswith("https://"):
        query = _parse_exact_https_url(
            value,
            expected_host=_CALLBACK_HOST,
            expected_path=_CALLBACK_PATH,
            allow_fragment=False,
        )
        values = _parse_unique_query(query, maximum_fields=2)
        if set(values) != {"code", "state"}:
            raise ValueError("callback handoff query is unsupported")
        code = values["code"]
        state = values["state"]
    else:
        pieces = value.split("#")
        if len(pieces) != 2:
            raise ValueError("manual handoff shape is unsupported")
        code, state = pieces
    if (
        _ONE_TIME_VALUE.fullmatch(code) is None
        or _ONE_TIME_VALUE.fullmatch(state) is None
        or code == state
        or state != expected_state
    ):
        raise ValueError("one-time handoff values are invalid")
    return code, state


def _parse_exact_https_url(
    value: str,
    *,
    expected_host: str,
    expected_path: str,
    allow_fragment: bool,
) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("OAuth URL is invalid") from None
    if (
        parsed.scheme != "https"
        or parsed.netloc != expected_host
        or parsed.hostname != expected_host
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != expected_path
        or (not allow_fragment and parsed.fragment)
        or not parsed.query
        or len(parsed.query.encode("utf-8")) > _MAXIMUM_QUERY_BYTES
        or _INVALID_PERCENT_ESCAPE.search(parsed.query) is not None
    ):
        raise ValueError("OAuth URL is outside the fixed allowlist")
    return parsed.query


def _parse_unique_query(query: str, *, maximum_fields: int) -> dict[str, str]:
    try:
        pairs = parse_qsl(
            query,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=maximum_fields,
        )
    except ValueError:
        raise ValueError("OAuth query is invalid") from None
    if not pairs or len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("OAuth query fields must be unique")
    if any(not key or not value for key, value in pairs):
        raise ValueError("OAuth query fields cannot be empty")
    return dict(pairs)


def _require_plain_prompt_text(value: str) -> None:
    if any(ord(character) < 32 and character not in "\t\r\n" for character in value):
        raise ValueError("authorization prompt contains control bytes")


def _destroy_all_raw_buffers(raw_io: ClaudeBootstrapRawIO) -> bool:
    try:
        return raw_io.destroy_all_raw_buffers() is True
    except BaseException:
        return False


def _require_exact_boolean_fields(value: object) -> None:
    for descriptor in fields(value):
        if type(getattr(value, descriptor.name)) is not bool:
            raise ValueError(f"{descriptor.name} must be an exact boolean")


def _all_boolean_fields_true(value: object) -> bool:
    return all(getattr(value, descriptor.name) is True for descriptor in fields(value))
