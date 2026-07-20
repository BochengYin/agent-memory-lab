"""Secret-free atomic gateway and controlled-DNS evidence DTOs."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

GATEWAY_ATTEMPT_SCHEMA_VERSION = "agent-memory-lab.declared-gateway-attempt/v3"
ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION = "agent-memory-lab.atomic-declared-gateway-pair/v2"
MINIMUM_CONTROLLED_DNS_DENIAL_QUERY_COUNT = 10

_GATEWAY_ATTEMPT_FIELDS = {
    "schema_version",
    "gateway_kind",
    "attempt_id",
    "grant_transitions",
    "request_count",
    "provider_request_count",
    "feasibility_probe_request_count",
    "stream_probe_request_count",
    "denied_request_count",
    "usage_event_count",
    "active_request_count_at_revoke",
    "cancelled_inflight_request_count",
    "late_usage_count",
    "active_request_count_at_seal",
    "streams_drained",
    "sealed",
}
_GATEWAY_PAIR_FIELDS = {
    "schema_version",
    "attempt_id",
    "agent_phase_timeout_seconds",
    "grant_state",
    "grant_transitions",
    "model",
    "oauth",
}


class AtomicGatewayKind(str, Enum):
    MODEL = "model"
    OAUTH = "oauth"


@dataclass(frozen=True)
class AtomicGatewayAttemptEvidence:
    schema_version: str
    gateway_kind: AtomicGatewayKind
    attempt_id: str
    grant_transitions: tuple[str, ...]
    request_count: int
    provider_request_count: int
    feasibility_probe_request_count: int
    stream_probe_request_count: int
    denied_request_count: int
    usage_event_count: int
    active_request_count_at_revoke: int
    cancelled_inflight_request_count: int
    late_usage_count: int
    active_request_count_at_seal: int
    streams_drained: bool
    sealed: bool


@dataclass(frozen=True)
class AtomicGatewayAttemptPairEvidence:
    schema_version: str
    attempt_id: str
    agent_phase_timeout_seconds: int
    grant_state: str
    grant_transitions: tuple[str, ...]
    model: AtomicGatewayAttemptEvidence
    oauth: AtomicGatewayAttemptEvidence


@dataclass(frozen=True)
class ControlledDnsProbeEvidence:
    bootstrap_standard_resolution_observed: bool
    bootstrap_embedded_dns_udp_resolution_observed: bool
    bootstrap_forwarder_udp_resolution_observed: bool
    bootstrap_embedded_dns_tcp_resolution_observed: bool
    bootstrap_forwarder_tcp_resolution_observed: bool
    declared_aliases_resolved_to_owned_gateway: bool
    standard_external_resolution_denied_after_lockdown: bool
    embedded_dns_udp_bypass_denied_after_lockdown: bool
    embedded_dns_tcp_bypass_denied_after_lockdown: bool
    forwarder_udp_query_refused_after_lockdown: bool
    forwarder_tcp_query_refused_after_lockdown: bool
    tcp_invalid_frames_rejected: bool
    active_forward_count_zero_at_lockdown: bool
    denied_query_count_after_lockdown: int
    forwarded_query_count_frozen_after_lockdown: bool
    forwarder_has_only_internal_network: bool
    agent_has_only_internal_network: bool
    agent_removed: bool
    gateway_removed: bool
    forwarder_removed: bool
    networks_removed: bool


def parse_atomic_gateway_attempt_pair_payload(
    value: object,
) -> AtomicGatewayAttemptPairEvidence:
    """Rebuild one exact terminal pair without trusting summary fields."""

    raw = _mapping(value, _GATEWAY_PAIR_FIELDS)
    attempt_id = _attempt_id(raw["attempt_id"])
    transitions = _string_tuple(raw["grant_transitions"])
    if (
        raw["schema_version"] != ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION
        or raw["grant_state"] != "REVOKED"
        or transitions != ("ACTIVE", "REVOKING", "REVOKED")
    ):
        raise ValueError("atomic gateway pair evidence is invalid")
    timeout = _positive_integer(raw["agent_phase_timeout_seconds"])
    if timeout > 7_200:
        raise ValueError("atomic gateway pair evidence is invalid")
    return AtomicGatewayAttemptPairEvidence(
        schema_version=ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
        attempt_id=attempt_id,
        agent_phase_timeout_seconds=timeout,
        grant_state="REVOKED",
        grant_transitions=transitions,
        model=_parse_gateway_attempt(
            raw["model"],
            expected_kind=AtomicGatewayKind.MODEL,
            expected_attempt_id=attempt_id,
        ),
        oauth=_parse_gateway_attempt(
            raw["oauth"],
            expected_kind=AtomicGatewayKind.OAUTH,
            expected_attempt_id=attempt_id,
        ),
    )


def atomic_gateway_attempt_pair_payload(
    pair: AtomicGatewayAttemptPairEvidence,
) -> dict[str, object]:
    if type(pair) is not AtomicGatewayAttemptPairEvidence:
        raise TypeError("pair must be AtomicGatewayAttemptPairEvidence")
    return {
        "schema_version": pair.schema_version,
        "attempt_id": pair.attempt_id,
        "agent_phase_timeout_seconds": pair.agent_phase_timeout_seconds,
        "grant_state": pair.grant_state,
        "grant_transitions": list(pair.grant_transitions),
        "model": _gateway_attempt_payload(pair.model),
        "oauth": _gateway_attempt_payload(pair.oauth),
    }


def _parse_gateway_attempt(
    value: object,
    *,
    expected_kind: AtomicGatewayKind,
    expected_attempt_id: str,
) -> AtomicGatewayAttemptEvidence:
    raw = _mapping(value, _GATEWAY_ATTEMPT_FIELDS)
    transitions = _string_tuple(raw["grant_transitions"])
    if (
        raw["schema_version"] != GATEWAY_ATTEMPT_SCHEMA_VERSION
        or raw["gateway_kind"] != expected_kind.value
        or raw["attempt_id"] != expected_attempt_id
        or transitions != ("ACTIVE", "REVOKING", "REVOKED")
        or raw["streams_drained"] is not True
        or raw["sealed"] is not True
    ):
        raise ValueError("gateway attempt evidence is invalid")
    count_names = _GATEWAY_ATTEMPT_FIELDS - {
        "schema_version",
        "gateway_kind",
        "attempt_id",
        "grant_transitions",
        "streams_drained",
        "sealed",
    }
    counts = {name: _nonnegative_integer(raw[name]) for name in count_names}
    if (
        counts["request_count"]
        != counts["provider_request_count"]
        + counts["feasibility_probe_request_count"]
        + counts["stream_probe_request_count"]
        or counts["cancelled_inflight_request_count"] > counts["active_request_count_at_revoke"]
        or counts["late_usage_count"] > counts["usage_event_count"]
        or counts["active_request_count_at_seal"] != 0
    ):
        raise ValueError("gateway attempt evidence is invalid")
    if expected_kind is AtomicGatewayKind.OAUTH and any(
        counts[name] != 0
        for name in (
            "feasibility_probe_request_count",
            "stream_probe_request_count",
            "usage_event_count",
            "late_usage_count",
        )
    ):
        raise ValueError("gateway attempt evidence is invalid")
    return AtomicGatewayAttemptEvidence(
        schema_version=GATEWAY_ATTEMPT_SCHEMA_VERSION,
        gateway_kind=expected_kind,
        attempt_id=expected_attempt_id,
        grant_transitions=transitions,
        request_count=counts["request_count"],
        provider_request_count=counts["provider_request_count"],
        feasibility_probe_request_count=counts["feasibility_probe_request_count"],
        stream_probe_request_count=counts["stream_probe_request_count"],
        denied_request_count=counts["denied_request_count"],
        usage_event_count=counts["usage_event_count"],
        active_request_count_at_revoke=counts["active_request_count_at_revoke"],
        cancelled_inflight_request_count=counts["cancelled_inflight_request_count"],
        late_usage_count=counts["late_usage_count"],
        active_request_count_at_seal=0,
        streams_drained=True,
        sealed=True,
    )


def _gateway_attempt_payload(
    attempt: AtomicGatewayAttemptEvidence,
) -> dict[str, object]:
    if type(attempt) is not AtomicGatewayAttemptEvidence:
        raise TypeError("attempt must be AtomicGatewayAttemptEvidence")
    return {
        "schema_version": attempt.schema_version,
        "gateway_kind": attempt.gateway_kind.value,
        "attempt_id": attempt.attempt_id,
        "grant_transitions": list(attempt.grant_transitions),
        "request_count": attempt.request_count,
        "provider_request_count": attempt.provider_request_count,
        "feasibility_probe_request_count": (attempt.feasibility_probe_request_count),
        "stream_probe_request_count": attempt.stream_probe_request_count,
        "denied_request_count": attempt.denied_request_count,
        "usage_event_count": attempt.usage_event_count,
        "active_request_count_at_revoke": (attempt.active_request_count_at_revoke),
        "cancelled_inflight_request_count": (attempt.cancelled_inflight_request_count),
        "late_usage_count": attempt.late_usage_count,
        "active_request_count_at_seal": (attempt.active_request_count_at_seal),
        "streams_drained": attempt.streams_drained,
        "sealed": attempt.sealed,
    }


def _mapping(
    value: object,
    expected_fields: set[str],
) -> dict[str, object]:
    if (
        type(value) is not dict
        or any(type(key) is not str for key in value)
        or set(value) != expected_fields
    ):
        raise ValueError("evidence object has an unexpected schema")
    return value


def _attempt_id(value: object) -> str:
    if value not in {"attempt-1", "attempt-2"} or type(value) is not str:
        raise ValueError("attempt_id is unsupported")
    return value


def _string_tuple(value: object) -> tuple[str, ...]:
    if type(value) is not list or any(type(item) is not str for item in value):
        raise ValueError("expected a string list")
    return tuple(value)


def _positive_integer(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("expected a positive integer")
    return value


def _nonnegative_integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")
    return value
