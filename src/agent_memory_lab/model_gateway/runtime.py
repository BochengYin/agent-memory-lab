"""Production lifecycle and control adapter for one declared-gateway deployment.

The gateway implementation itself is supplied as exact source plus a digest-pinned
container image.  This module owns only the Docker topology and the secret-free
control protocol; it does not materialize credentials or claim provider refresh
evidence.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

from agent_memory_lab.model_gateway.attempt_grant import (
    AgentPhaseCloseDiagnosedFailure,
    AgentPhaseCloseFailureReason,
    AgentPhaseClock,
    AgentPhaseCloseBarrier,
    AgentPhaseCloseEvidence,
    AttemptGrant,
    AttemptGrantRegistry,
    CloseStreamDrainEvidence,
    FinalizationGatewayIsolationEvidence,
    GatewayAttemptBinding,
    GatewayCancellationEvidence,
    GatewayGrantActivatedEvidence,
    GatewayGrantActivationRequest,
    GatewayQuiescenceObservation,
    GatewayRevocationStartedEvidence,
    GatewayUsageSealEvidence,
    ModelRuntimeDeclaration,
    ModelUsageDelta,
    ProcessQuiescenceObservation,
    parse_gateway_model_runtime_observation_payload,
)
from agent_memory_lab.model_gateway.bootstrap import (
    GatewayBootstrapActivatedEvidence,
    GatewayBootstrapBinding,
    GatewayBootstrapCancellationEvidence,
    GatewayBootstrapCloseEvidence,
    GatewayBootstrapClosePartialEvidence,
    GatewayBootstrapDrainEvidence,
    GatewayBootstrapQuiescenceEvidence,
    GatewayBootstrapRevocationEvidence,
    GatewayBootstrapState,
    OAuthBootstrapGatewayPolicy,
    oauth_bootstrap_policy_payload,
)
from agent_memory_lab.model_gateway.policy import (
    AttemptGatewayPolicy,
    LimitEnforcementVerdict,
    attempt_gateway_policy_payload,
    parse_attempt_gateway_policy_evidence_payload,
)
from agent_memory_lab.model_gateway.topology import (
    DeclaredGatewayBundle,
    GatewayControlTransport,
)
from agent_memory_lab.models.execution import AttemptGrantState
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.memory import validate_stable_identifier

CommandRunner = Callable[[tuple[str, ...], float | None], subprocess.CompletedProcess[str]]
AbsoluteDeadlineCommandRunner = Callable[
    [tuple[str, ...], float],
    subprocess.CompletedProcess[str],
]

GATEWAY_CONTROL_SCHEMA_VERSION = "agent-memory-lab.declared-gateway-control/v2"
MODEL_GATEWAY_PORT = 8080
OAUTH_GATEWAY_PORT = 8082
CONTROL_PORT = 8090
CONTROL_BIND_HOST = "127.0.0.1"
CONTROL_OUTPUT_LIMIT_BYTES = 64 * 1024
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SAFE_RUNTIME_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,127}\Z")
_SOURCE_LIMIT_BYTES = 1024 * 1024

_RESOURCE_ROLE_LABEL = "agent-memory-lab.resource-role"
_CODING_TASK_LABEL = "agent-memory-lab.coding-task-id"
_GATEWAY_IDENTITY_LABEL = "agent-memory-lab.gateway-identity-id"
_CLEANUP_IDENTITY_LABEL = "agent-memory-lab.cleanup-identity-id"
_PRODUCTION_RUN_LABEL = "agent-memory-lab.production-run"
_CONTAINER_ROLE = "declared-gateway"
_AGENT_NETWORK_ROLE = "declared-gateway-agent-network"
_EGRESS_NETWORK_ROLE = "declared-gateway-egress-network"

_BOOTSTRAP_RESPONSE_KEYS = {
    "bootstrap_begin_revoke": {
        "schema_version",
        "command",
        "binding",
        "state",
        "oauth_new_requests_rejected",
        "model_surface_available",
        "oauth_active_request_count_at_revoke",
        "oauth_cancellation_initiated_request_count",
    },
    "bootstrap_cancel_inflight": {
        "schema_version",
        "command",
        "binding",
        "oauth_cancelled_request_count",
        "cancellation_complete",
    },
    "bootstrap_drain_streams": {
        "schema_version",
        "command",
        "binding",
        "oauth_streams_drained",
    },
    "bootstrap_observe_quiescence": {
        "schema_version",
        "command",
        "binding",
        "oauth_active_request_count",
    },
    "bootstrap_seal": {
        "schema_version",
        "command",
        "binding",
        "oauth_bootstrap_policy_sha256",
        "state_transitions",
        "oauth_received_request_count",
        "oauth_provider_request_count",
        "oauth_denied_request_count",
        "oauth_request_limit_denied_count",
        "oauth_concurrency_limit_denied_count",
        "oauth_rate_limit_denied_count",
        "maximum_observed_concurrent_oauth_provider_requests",
        "maximum_observed_oauth_provider_requests_in_rate_window",
        "request_limit_verdict",
        "concurrency_limit_verdict",
        "rate_limit_verdict",
        "model_provider_request_count",
        "raw_headers_or_bodies_persisted",
        "raw_authorization_material_persisted",
    },
}

_CONTROL_CLIENT_SOURCE = r"""
const http = require('http');
const payload = process.argv[1];
let observed = 0;
const chunks = [];
const request = http.request({
  hostname: '127.0.0.1',
  port: 8090,
  method: 'POST',
  path: '/',
  headers: {
    'content-type': 'application/json',
    'content-length': Buffer.byteLength(payload),
    'connection': 'close',
  },
}, response => {
  response.on('data', chunk => {
    observed += chunk.length;
    if (observed > 65536) {
      request.destroy();
      process.exitCode = 4;
      return;
    }
    chunks.push(chunk);
  });
  response.on('end', () => {
    if (process.exitCode !== undefined) return;
    if (response.statusCode !== 200) process.exit(2);
    process.stdout.write(Buffer.concat(chunks));
  });
});
request.setTimeout(20000, () => request.destroy());
request.on('error', () => process.exit(3));
request.end(payload);
"""


class GatewayControlProtocolFailureKind(str, Enum):
    """Payload-free protocol failure categories safe for public diagnostics."""

    UNCLASSIFIED = "unclassified"
    CONTROL_OUTPUT_INVALID = "control_output_invalid"
    RESPONSE_SCHEMA_INVALID = "response_schema_invalid"
    PROGRESS_EVIDENCE_UNSAFE = "progress_evidence_unsafe"
    PROGRESS_EVIDENCE_INVALID = "progress_evidence_invalid"


class GatewayControlTransportFailureKind(str, Enum):
    """Payload-free control transport failure categories safe for retry journals."""

    UNCLASSIFIED = "unclassified"
    TIMEOUT = "timeout"
    INVOCATION_FAILED = "invocation_failed"
    NONZERO_EXIT = "nonzero_exit"


class GatewayControlProtocolError(RuntimeError):
    """The shared sidecar did not provide exact, secret-safe control evidence."""

    def __init__(
        self,
        message: str,
        *,
        failure_kind: GatewayControlProtocolFailureKind = (
            GatewayControlProtocolFailureKind.UNCLASSIFIED
        ),
    ) -> None:
        if type(failure_kind) is not GatewayControlProtocolFailureKind:
            raise ValueError("failure_kind must be a GatewayControlProtocolFailureKind")
        self.failure_kind = failure_kind
        super().__init__(message)


class GatewayControlTransportError(GatewayControlProtocolError):
    """A bounded control transport invocation failed before evidence decoding."""

    def __init__(
        self,
        message: str,
        *,
        failure_kind: GatewayControlTransportFailureKind = (
            GatewayControlTransportFailureKind.UNCLASSIFIED
        ),
    ) -> None:
        if type(failure_kind) is not GatewayControlTransportFailureKind:
            raise ValueError("failure_kind must be a GatewayControlTransportFailureKind")
        self.failure_kind = failure_kind
        RuntimeError.__init__(self, message)


@dataclass(frozen=True)
class GatewayDeploymentCleanupEvidence:
    """Authoritative bounded cleanup interval for a partially opened deployment."""

    cleanup_started_monotonic: float
    cleanup_deadline_monotonic: float
    cleanup_ended_monotonic: float
    known_resources: tuple[str, ...]
    unproven_resources: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in (
            "cleanup_started_monotonic",
            "cleanup_deadline_monotonic",
            "cleanup_ended_monotonic",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        if self.cleanup_deadline_monotonic <= self.cleanup_started_monotonic:
            raise ValueError("cleanup deadline must follow cleanup start")
        if self.cleanup_ended_monotonic < self.cleanup_started_monotonic:
            raise ValueError("cleanup end cannot precede cleanup start")
        for name in ("known_resources", "unproven_resources"):
            resources = getattr(self, name)
            if (
                type(resources) is not tuple
                or any(type(value) is not str or not value for value in resources)
                or len(resources) != len(set(resources))
            ):
                raise ValueError(f"{name} must contain unique resource identities")
        if not set(self.unproven_resources).issubset(self.known_resources):
            raise ValueError("unproven_resources must be a subset of known_resources")

    @property
    def cleanup_completed_within_deadline(self) -> bool:
        return (
            not self.unproven_resources
            and self.cleanup_ended_monotonic < self.cleanup_deadline_monotonic
        )


class GatewayDeploymentOpenError(RuntimeError):
    """The disposable shared gateway deployment could not be opened safely."""

    def __init__(
        self,
        message: str,
        *,
        cleanup_evidence: GatewayDeploymentCleanupEvidence | None = None,
    ) -> None:
        if type(message) is not str or not message:
            raise ValueError("message must be a non-empty string")
        if (
            cleanup_evidence is not None
            and type(cleanup_evidence) is not GatewayDeploymentCleanupEvidence
        ):
            raise ValueError("cleanup_evidence must be GatewayDeploymentCleanupEvidence or None")
        self.cleanup_evidence = cleanup_evidence
        super().__init__(message)


class GatewayDeploymentCloseError(RuntimeError):
    """Exact gateway resources could not all be destroyed and proven absent."""

    def __init__(self, unproven_resources: tuple[str, ...]) -> None:
        if (
            type(unproven_resources) is not tuple
            or not unproven_resources
            or any(type(value) is not str or not value for value in unproven_resources)
        ):
            raise ValueError("unproven_resources must contain resource identities")
        self.unproven_resources = unproven_resources
        super().__init__(
            "gateway cleanup identity or removal evidence failed: " + ", ".join(unproven_resources)
        )


class GatewayAttemptActivationPoisoned(RuntimeError):
    """Activation may have reached the sidecar; the whole deployment must teardown."""

    def __init__(self) -> None:
        self.requires_deployment_teardown = True
        super().__init__(
            "gateway activation is indeterminate; CodingTask deployment teardown is required"
        )


class GatewayBootstrapControlError(RuntimeError):
    """The independent OAuth bootstrap grant did not complete and seal."""

    def __init__(
        self,
        message: str,
        *,
        partial_evidence: GatewayBootstrapClosePartialEvidence | None = None,
    ) -> None:
        if type(message) is not str or not message:
            raise ValueError("message must be a non-empty string")
        if (
            partial_evidence is not None
            and type(partial_evidence) is not GatewayBootstrapClosePartialEvidence
        ):
            raise ValueError(
                "partial_evidence must be GatewayBootstrapClosePartialEvidence or None"
            )
        self.partial_evidence = partial_evidence
        self.requires_deployment_teardown = True
        super().__init__(message)


class GatewayDeploymentCleanupUnproven(GatewayDeploymentOpenError):
    """A partially opened deployment could not be proven fully absent."""

    def __init__(
        self,
        unproven_resources: tuple[str, ...],
        *,
        cleanup_evidence: GatewayDeploymentCleanupEvidence | None = None,
    ) -> None:
        if (
            type(unproven_resources) is not tuple
            or not unproven_resources
            or any(type(value) is not str or not value for value in unproven_resources)
        ):
            raise ValueError("unproven_resources must contain resource identities")
        if (
            cleanup_evidence is not None
            and cleanup_evidence.unproven_resources != unproven_resources
        ):
            raise ValueError("cleanup evidence must retain the exact unproven resource identities")
        self.unproven_resources = unproven_resources
        super().__init__(
            "partial declared-gateway cleanup is unproven",
            cleanup_evidence=cleanup_evidence,
        )


@dataclass(frozen=True)
class GatewaySidecarProgram:
    """Exact inline server implementation executed by a digest-pinned image."""

    node_executable: PurePosixPath
    server_source: str
    server_source_sha256: str

    def __post_init__(self) -> None:
        if (
            type(self.node_executable) is not PurePosixPath
            or not self.node_executable.is_absolute()
            or ".." in self.node_executable.parts
        ):
            raise ValueError("node_executable must be one absolute container path")
        if (
            type(self.server_source) is not str
            or not self.server_source
            or "\x00" in self.server_source
            or len(self.server_source.encode("utf-8")) > _SOURCE_LIMIT_BYTES
        ):
            raise ValueError("server_source must be non-empty bounded UTF-8 source")
        if (
            type(self.server_source_sha256) is not str
            or _SHA256.fullmatch(self.server_source_sha256) is None
            or hashlib.sha256(self.server_source.encode("utf-8")).hexdigest()
            != self.server_source_sha256
        ):
            raise ValueError("server_source_sha256 must match the exact server source")


@dataclass(frozen=True)
class GatewayContainerIdentity:
    """Immutable identity used for every control and cleanup command."""

    container_id: str
    container_name: str
    coding_task_id: str
    gateway_identity_id: str
    cleanup_identity_id: str
    production_run_id: str

    def __post_init__(self) -> None:
        if type(self.container_id) is not str or _CONTAINER_ID.fullmatch(self.container_id) is None:
            raise ValueError("container_id must be one exact lowercase Docker content id")
        _require_runtime_name("container_name", self.container_name)
        for name in (
            "coding_task_id",
            "gateway_identity_id",
            "cleanup_identity_id",
            "production_run_id",
        ):
            validate_stable_identifier(name, getattr(self, name))


@dataclass(frozen=True)
class GatewayNetworkIdentity:
    """One runtime-created network and its exact cleanup ownership."""

    network_id: str
    network_name: str
    resource_role: str
    coding_task_id: str
    gateway_identity_id: str
    cleanup_identity_id: str
    production_run_id: str

    def __post_init__(self) -> None:
        if type(self.network_id) is not str or _CONTAINER_ID.fullmatch(self.network_id) is None:
            raise ValueError("network_id must be one exact lowercase Docker content id")
        _require_runtime_name("network_name", self.network_name)
        if self.resource_role not in (_AGENT_NETWORK_ROLE, _EGRESS_NETWORK_ROLE):
            raise ValueError("resource_role must be an exact declared-gateway network role")
        for name in (
            "coding_task_id",
            "gateway_identity_id",
            "cleanup_identity_id",
            "production_run_id",
        ):
            validate_stable_identifier(name, getattr(self, name))


@dataclass(frozen=True)
class GatewayDeploymentHandle:
    """Exact resources owned by one opened production gateway deployment."""

    container: GatewayContainerIdentity
    agent_network: GatewayNetworkIdentity
    egress_network: GatewayNetworkIdentity
    sidecar_source_sha256: str
    control_node_executable: PurePosixPath

    def __post_init__(self) -> None:
        if type(self.container) is not GatewayContainerIdentity:
            raise ValueError("container must be a GatewayContainerIdentity")
        if type(self.agent_network) is not GatewayNetworkIdentity:
            raise ValueError("agent_network must be a GatewayNetworkIdentity")
        if type(self.egress_network) is not GatewayNetworkIdentity:
            raise ValueError("egress_network must be a GatewayNetworkIdentity")
        owner = (
            self.container.coding_task_id,
            self.container.gateway_identity_id,
            self.container.cleanup_identity_id,
            self.container.production_run_id,
        )
        if any(
            (
                network.coding_task_id,
                network.gateway_identity_id,
                network.cleanup_identity_id,
                network.production_run_id,
            )
            != owner
            for network in (self.agent_network, self.egress_network)
        ):
            raise ValueError("gateway resources must share one cleanup identity")
        if self.agent_network.resource_role != _AGENT_NETWORK_ROLE:
            raise ValueError("agent_network has the wrong resource role")
        if self.egress_network.resource_role != _EGRESS_NETWORK_ROLE:
            raise ValueError("egress_network has the wrong resource role")
        if (
            type(self.sidecar_source_sha256) is not str
            or _SHA256.fullmatch(self.sidecar_source_sha256) is None
        ):
            raise ValueError("sidecar_source_sha256 must be a lowercase SHA-256")
        if (
            type(self.control_node_executable) is not PurePosixPath
            or not self.control_node_executable.is_absolute()
            or ".." in self.control_node_executable.parts
        ):
            raise ValueError("control_node_executable must be one absolute container path")

    @property
    def agent_network_id(self) -> str:
        return self.agent_network.network_id

    @property
    def egress_network_id(self) -> str:
        return self.egress_network.network_id


@dataclass(frozen=True)
class ActivatedGatewayGrantView:
    """Immutable ACTIVE view; transition authority never leaves the runtime."""

    binding: GatewayAttemptBinding
    model_runtime: ModelRuntimeDeclaration
    attempt_gateway_policy: AttemptGatewayPolicy
    state: AttemptGrantState

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        if type(self.model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if type(self.attempt_gateway_policy) is not AttemptGatewayPolicy:
            raise ValueError("attempt_gateway_policy must be an AttemptGatewayPolicy")
        if self.state is not AttemptGrantState.ACTIVE:
            raise ValueError("activated grant view must be ACTIVE")

    @property
    def grant_id(self) -> str:
        return self.binding.grant_id


@dataclass(frozen=True)
class ActivatedGatewayAttempt:
    """An immutable activation receipt; clocks and transitions remain runtime-owned."""

    grant: ActivatedGatewayGrantView
    agent_started_monotonic: float
    agent_deadline_monotonic: float

    def __post_init__(self) -> None:
        if type(self.grant) is not ActivatedGatewayGrantView:
            raise ValueError("grant must be an ActivatedGatewayGrantView")
        for name in ("agent_started_monotonic", "agent_deadline_monotonic"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be finite")
        if self.agent_deadline_monotonic <= self.agent_started_monotonic:
            raise ValueError("Agent deadline must follow Agent start")


class GatewayProgressKind(str, Enum):
    """Payload-free model lifecycle observations emitted by the sidecar."""

    MODEL_REQUEST_ADMITTED = "model_request_admitted"
    MODEL_RESPONSE_STARTED = "model_response_started"
    MODEL_RESPONSE_ACTIVITY = "model_response_activity"
    MODEL_RESPONSE_COMPLETED = "model_response_completed"
    # Historical aggregate retained for decoding older progress evidence.
    MODEL_RESPONSE_FAILED = "model_response_failed"
    MODEL_RESPONSE_FAILED_AUTHENTICATION = "model_response_failed_authentication"
    MODEL_RESPONSE_FAILED_RATE_LIMITED = "model_response_failed_rate_limited"
    MODEL_RESPONSE_FAILED_CLIENT = "model_response_failed_client"
    MODEL_RESPONSE_FAILED_SERVER = "model_response_failed_server"
    MODEL_RESPONSE_FAILED_UPSTREAM_TRANSPORT = (
        "model_response_failed_upstream_transport"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE = (
        "model_response_failed_stream_incomplete"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_AGENT_CLOSED = (
        "model_response_failed_stream_incomplete_agent_closed"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_PROVIDER_ERROR = (
        "model_response_failed_stream_incomplete_provider_error"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_PROVIDER_CLOSED = (
        "model_response_failed_stream_incomplete_provider_closed"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_UNCLASSIFIED = (
        "model_response_failed_stream_incomplete_unclassified"
    )
    MODEL_RESPONSE_FAILED_PROVIDER_STREAM = "model_response_failed_provider_stream"
    MODEL_RESPONSE_FAILED_CONTRACT_INCOMPLETE = (
        "model_response_failed_contract_incomplete"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_RESET = (
        "model_response_transport_error_connection_reset"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_TIMEOUT = (
        "model_response_transport_error_connection_timeout"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_REFUSED = (
        "model_response_transport_error_connection_refused"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_NETWORK_UNREACHABLE = (
        "model_response_transport_error_network_unreachable"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_DNS_FAILED = (
        "model_response_transport_error_dns_failed"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_TLS_FAILED = (
        "model_response_transport_error_tls_failed"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_STREAM_PREMATURE_CLOSE = (
        "model_response_transport_error_stream_premature_close"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_REQUEST_ABORTED = (
        "model_response_transport_error_request_aborted"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_UNCLASSIFIED = (
        "model_response_transport_error_unclassified"
    )
    MODEL_RESPONSE_CONTRACT_INCOMPLETE_EMPTY = (
        "model_response_contract_incomplete_empty"
    )
    MODEL_RESPONSE_CONTRACT_INCOMPLETE_UNRECOGNIZED = (
        "model_response_contract_incomplete_unrecognized"
    )
    MODEL_RESPONSE_FAILED_OTHER = "model_response_failed_other"
    MODEL_RESPONSE_CANCELLED = "model_response_cancelled"


@dataclass(frozen=True)
class GatewayProgressEvent:
    sequence_number: int
    request_sequence_number: int
    kind: GatewayProgressKind

    def __post_init__(self) -> None:
        for name in ("sequence_number", "request_sequence_number"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive int")
        if type(self.kind) is not GatewayProgressKind:
            raise ValueError("kind must be a GatewayProgressKind")


@dataclass(frozen=True)
class GatewayProgressSnapshot:
    binding: GatewayAttemptBinding
    after_sequence_number: int
    latest_sequence_number: int
    history_complete: bool
    events: tuple[GatewayProgressEvent, ...]
    model_active_request_count: int

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        for name in (
            "after_sequence_number",
            "latest_sequence_number",
            "model_active_request_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        if self.after_sequence_number > self.latest_sequence_number:
            raise ValueError("progress cursor cannot exceed latest sequence")
        if self.history_complete is not True:
            raise ValueError("progress history must be complete")
        if type(self.events) is not tuple or any(
            type(item) is not GatewayProgressEvent for item in self.events
        ):
            raise ValueError("events must contain exact GatewayProgressEvent values")
        sequences = tuple(item.sequence_number for item in self.events)
        if sequences and sequences != tuple(
            range(sequences[0], sequences[0] + len(sequences))
        ):
            raise ValueError("progress events must be consecutive")
        if any(
            sequence <= self.after_sequence_number
            or sequence > self.latest_sequence_number
            for sequence in sequences
        ):
            raise ValueError("progress event lies outside the returned cursor window")
        if self.after_sequence_number < self.latest_sequence_number and (
            not sequences or sequences[0] != self.after_sequence_number + 1
        ):
            raise ValueError("progress response omitted the next event")


@dataclass(frozen=True)
class GatewayRuntimeStateSnapshot:
    """Read-only lifecycle state; never exposes the mutable grant registry authority."""

    current_grant_id: str | None
    current_grant_state: AttemptGrantState | None
    bootstrap_state: GatewayBootstrapState
    bootstrap_completed: bool
    poisoned: bool
    deployment_closed: bool

    def __post_init__(self) -> None:
        if self.current_grant_id is not None:
            validate_stable_identifier("current_grant_id", self.current_grant_id)
        if (
            self.current_grant_state is not None
            and type(self.current_grant_state) is not AttemptGrantState
        ):
            raise ValueError("current_grant_state must be an AttemptGrantState or None")
        if (self.current_grant_id is None) != (self.current_grant_state is None):
            raise ValueError("current grant identity and state must be present together")
        if type(self.bootstrap_state) is not GatewayBootstrapState:
            raise ValueError("bootstrap_state must be a GatewayBootstrapState")
        if type(self.bootstrap_completed) is not bool:
            raise ValueError("bootstrap_completed must be a bool")
        if self.bootstrap_completed and self.bootstrap_state is not GatewayBootstrapState.NONE:
            raise ValueError("completed bootstrap must have returned to NONE")
        if type(self.poisoned) is not bool or type(self.deployment_closed) is not bool:
            raise ValueError("runtime state flags must be bools")


@dataclass(frozen=True)
class _GatewayStreamDrainEvidence:
    binding: GatewayAttemptBinding
    model_gateway_streams_drained: bool
    oauth_gateway_streams_drained: bool


@dataclass(frozen=True)
class _OperationDeadline:
    monotonic_clock: Callable[[], float]
    started_monotonic: float
    deadline_monotonic: float

    @classmethod
    def start(
        cls,
        monotonic_clock: Callable[[], float],
        timeout_seconds: float,
    ) -> _OperationDeadline:
        started = _read_monotonic(monotonic_clock)
        return cls(
            monotonic_clock=monotonic_clock,
            started_monotonic=started,
            deadline_monotonic=started + _require_positive_timeout(timeout_seconds),
        )

    def remaining(self) -> float:
        remaining = self.deadline_monotonic - _read_monotonic(self.monotonic_clock)
        if remaining <= 0:
            raise TimeoutError("declared-gateway lifecycle deadline exceeded")
        return remaining


class ProductionDeclaredGatewayRuntime:
    """Own one shared deployment and its exact per-Attempt control lifecycle."""

    def __init__(
        self,
        *,
        gateway_bundle: DeclaredGatewayBundle,
        deployment: GatewayDeploymentHandle,
        oauth_bootstrap_policy: OAuthBootstrapGatewayPolicy,
        command_runner: CommandRunner,
        monotonic_clock: Callable[[], float],
        absolute_deadline_command_runner: AbsoluteDeadlineCommandRunner | None = None,
    ) -> None:
        _validate_runtime_inputs(
            gateway_bundle=gateway_bundle,
            deployment=deployment,
            command_runner=command_runner,
            monotonic_clock=monotonic_clock,
        )
        if type(oauth_bootstrap_policy) is not OAuthBootstrapGatewayPolicy:
            raise ValueError("oauth_bootstrap_policy must be OAuthBootstrapGatewayPolicy")
        if oauth_bootstrap_policy.allowed_oauth_routes != gateway_bundle.oauth.allowed_routes:
            raise ValueError("OAuth bootstrap policy must match the exact declared OAuth routes")
        self._gateway_bundle = gateway_bundle
        self._deployment = deployment
        self._oauth_bootstrap_policy = oauth_bootstrap_policy
        self._command_runner = command_runner
        self._monotonic_clock = monotonic_clock
        if absolute_deadline_command_runner is not None and not callable(
            absolute_deadline_command_runner
        ):
            raise ValueError("absolute_deadline_command_runner must be callable or None")
        self._absolute_deadline_command_runner = absolute_deadline_command_runner
        self._registry = AttemptGrantRegistry(
            identity=gateway_bundle.identity,
            gateway_bundle=gateway_bundle,
        )
        self._poisoned = False
        self._deployment_closed = False
        self._active_agent_phase_clock: AgentPhaseClock | None = None
        self._bootstrap_state = GatewayBootstrapState.NONE
        self._bootstrap_completed = False
        self._bootstrap_binding: GatewayBootstrapBinding | None = None
        self._bootstrap_work_deadline_monotonic: float | None = None

    @classmethod
    def open_deployment(
        cls,
        *,
        gateway_bundle: DeclaredGatewayBundle,
        sidecar_program: GatewaySidecarProgram,
        oauth_bootstrap_policy: OAuthBootstrapGatewayPolicy,
        cleanup_identity_id: str,
        production_run_id: str,
        command_runner: CommandRunner,
        monotonic_clock: Callable[[], float],
        operation_timeout_seconds: float,
        cleanup_timeout_seconds: float | None = None,
        absolute_deadline_command_runner: AbsoluteDeadlineCommandRunner | None = None,
    ) -> ProductionDeclaredGatewayRuntime:
        """Create both networks and the one shared gateway, then require readiness."""

        _validate_topology(gateway_bundle)
        if type(sidecar_program) is not GatewaySidecarProgram:
            raise ValueError("sidecar_program must be a GatewaySidecarProgram")
        if type(oauth_bootstrap_policy) is not OAuthBootstrapGatewayPolicy:
            raise ValueError("oauth_bootstrap_policy must be OAuthBootstrapGatewayPolicy")
        validate_stable_identifier("cleanup_identity_id", cleanup_identity_id)
        validate_stable_identifier("production_run_id", production_run_id)
        if not callable(command_runner):
            raise ValueError("command_runner must be callable")
        if not callable(monotonic_clock):
            raise ValueError("monotonic_clock must be callable")
        operation_timeout = _require_positive_timeout(operation_timeout_seconds)
        cleanup_timeout = _require_positive_timeout(
            operation_timeout if cleanup_timeout_seconds is None else cleanup_timeout_seconds
        )
        deadline = _OperationDeadline.start(monotonic_clock, operation_timeout)
        identity = gateway_bundle.identity
        deployment_spec = gateway_bundle.deployment
        created_container_id: str | None = None
        created_networks: list[tuple[str, str]] = []
        pending_resource: str | None = None
        try:
            create_timeout = deadline.remaining()
            pending_resource = deployment_spec.agent_network_name
            agent_network_id = _create_network(
                command_runner,
                network_name=deployment_spec.agent_network_name,
                internal=True,
                resource_role=_AGENT_NETWORK_ROLE,
                coding_task_id=identity.coding_task_id,
                gateway_identity_id=identity.identity_id,
                cleanup_identity_id=cleanup_identity_id,
                production_run_id=production_run_id,
                timeout=create_timeout,
            )
            pending_resource = None
            created_networks.append((agent_network_id, deployment_spec.agent_network_name))
            create_timeout = deadline.remaining()
            pending_resource = deployment_spec.egress_network_name
            egress_network_id = _create_network(
                command_runner,
                network_name=deployment_spec.egress_network_name,
                internal=False,
                resource_role=_EGRESS_NETWORK_ROLE,
                coding_task_id=identity.coding_task_id,
                gateway_identity_id=identity.identity_id,
                cleanup_identity_id=cleanup_identity_id,
                production_run_id=production_run_id,
                timeout=create_timeout,
            )
            pending_resource = None
            created_networks.append((egress_network_id, deployment_spec.egress_network_name))
            create_timeout = deadline.remaining()
            pending_resource = deployment_spec.container_name
            created_container_id = _create_gateway_container(
                command_runner,
                gateway_bundle=gateway_bundle,
                sidecar_program=sidecar_program,
                cleanup_identity_id=cleanup_identity_id,
                production_run_id=production_run_id,
                timeout=create_timeout,
            )
            pending_resource = None
            _require_success(
                command_runner(
                    (
                        "docker",
                        "network",
                        "connect",
                        "--alias",
                        gateway_bundle.model.endpoint.network_alias,
                        "--alias",
                        gateway_bundle.oauth.endpoint.network_alias,
                        deployment_spec.agent_network_name,
                        created_container_id,
                    ),
                    deadline.remaining(),
                ),
                "gateway internal-network attachment failed",
            )
            _require_success(
                command_runner(
                    ("docker", "start", created_container_id),
                    deadline.remaining(),
                ),
                "gateway container start failed",
            )
            handle = GatewayDeploymentHandle(
                container=GatewayContainerIdentity(
                    container_id=created_container_id,
                    container_name=deployment_spec.container_name,
                    coding_task_id=identity.coding_task_id,
                    gateway_identity_id=identity.identity_id,
                    cleanup_identity_id=cleanup_identity_id,
                    production_run_id=production_run_id,
                ),
                agent_network=GatewayNetworkIdentity(
                    network_id=agent_network_id,
                    network_name=deployment_spec.agent_network_name,
                    resource_role=_AGENT_NETWORK_ROLE,
                    coding_task_id=identity.coding_task_id,
                    gateway_identity_id=identity.identity_id,
                    cleanup_identity_id=cleanup_identity_id,
                    production_run_id=production_run_id,
                ),
                egress_network=GatewayNetworkIdentity(
                    network_id=egress_network_id,
                    network_name=deployment_spec.egress_network_name,
                    resource_role=_EGRESS_NETWORK_ROLE,
                    coding_task_id=identity.coding_task_id,
                    gateway_identity_id=identity.identity_id,
                    cleanup_identity_id=cleanup_identity_id,
                    production_run_id=production_run_id,
                ),
                sidecar_source_sha256=sidecar_program.server_source_sha256,
                control_node_executable=sidecar_program.node_executable,
            )
            runtime = cls(
                gateway_bundle=gateway_bundle,
                deployment=handle,
                oauth_bootstrap_policy=oauth_bootstrap_policy,
                command_runner=command_runner,
                monotonic_clock=monotonic_clock,
                absolute_deadline_command_runner=absolute_deadline_command_runner,
            )
            runtime._require_ready(deadline)
            return runtime
        except BaseException:
            known_resources = tuple(
                dict.fromkeys(
                    value
                    for value in (
                        created_container_id,
                        *(network_id for network_id, _ in created_networks),
                        pending_resource,
                    )
                    if value is not None
                )
            )
            cleanup_deadline: _OperationDeadline | None = None
            try:
                cleanup_deadline = _OperationDeadline.start(
                    monotonic_clock,
                    cleanup_timeout,
                )
                unproven = list(
                    _cleanup_partial_deployment(
                        command_runner,
                        container_id=created_container_id,
                        networks=tuple(created_networks),
                        deadline=cleanup_deadline,
                    )
                )
            except BaseException:
                unproven = list(known_resources)
            if pending_resource is not None and pending_resource not in unproven:
                unproven.append(pending_resource)
            cleanup_evidence: GatewayDeploymentCleanupEvidence | None = None
            if cleanup_deadline is not None:
                try:
                    cleanup_evidence = GatewayDeploymentCleanupEvidence(
                        cleanup_started_monotonic=(cleanup_deadline.started_monotonic),
                        cleanup_deadline_monotonic=(cleanup_deadline.deadline_monotonic),
                        cleanup_ended_monotonic=_read_monotonic(monotonic_clock),
                        known_resources=known_resources,
                        unproven_resources=tuple(unproven),
                    )
                except BaseException:
                    cleanup_evidence = None
            if unproven:
                raise GatewayDeploymentCleanupUnproven(
                    tuple(unproven),
                    cleanup_evidence=cleanup_evidence,
                ) from None
            raise GatewayDeploymentOpenError(
                "declared-gateway deployment did not open atomically",
                cleanup_evidence=cleanup_evidence,
            ) from None

    @property
    def gateway_bundle(self) -> DeclaredGatewayBundle:
        return self._gateway_bundle

    @property
    def deployment(self) -> GatewayDeploymentHandle:
        return self._deployment

    @property
    def container(self) -> GatewayContainerIdentity:
        return self._deployment.container

    @property
    def agent_network_name(self) -> str:
        return self._deployment.agent_network.network_name

    @property
    def state_snapshot(self) -> GatewayRuntimeStateSnapshot:
        grant = self._registry.current_grant
        return GatewayRuntimeStateSnapshot(
            current_grant_id=None if grant is None else grant.grant_id,
            current_grant_state=None if grant is None else grant.state,
            bootstrap_state=self._bootstrap_state,
            bootstrap_completed=self._bootstrap_completed,
            poisoned=self._poisoned,
            deployment_closed=self._deployment_closed,
        )

    @property
    def poisoned(self) -> bool:
        return self._poisoned

    @property
    def deployment_closed(self) -> bool:
        return self._deployment_closed

    @property
    def oauth_bootstrap_policy(self) -> OAuthBootstrapGatewayPolicy:
        return self._oauth_bootstrap_policy

    def remaining_oauth_bootstrap_work_seconds(self) -> float:
        """Return the remaining profile-bound work interval without resetting its clock."""

        deadline = self._bootstrap_work_deadline_monotonic
        if (
            deadline is None
            or self._bootstrap_state is not GatewayBootstrapState.BOOTSTRAP
            or self._poisoned
            or self._deployment_closed
        ):
            raise GatewayBootstrapControlError("no active OAuth bootstrap work interval")
        remaining = deadline - _read_monotonic(self._monotonic_clock)
        if remaining <= 0:
            raise TimeoutError("OAuth bootstrap work deadline exceeded")
        return remaining

    def open_oauth_bootstrap(
        self,
        *,
        bootstrap_id: str,
    ) -> GatewayBootstrapActivatedEvidence:
        """Open an OAuth-only grant before credential materialization."""

        if self._deployment_closed or self._poisoned:
            raise GatewayBootstrapControlError("gateway deployment cannot open OAuth bootstrap")
        if self._bootstrap_completed or self._bootstrap_state is not GatewayBootstrapState.NONE:
            raise GatewayBootstrapControlError("OAuth bootstrap can open exactly once")
        if self._registry.current_grant is not None:
            raise GatewayBootstrapControlError("OAuth bootstrap cannot overlap an Attempt grant")
        binding = GatewayBootstrapBinding(
            coding_task_id=self._gateway_bundle.identity.coding_task_id,
            gateway_identity_id=self._gateway_bundle.identity.identity_id,
            bootstrap_id=bootstrap_id,
        )
        work_started = _read_monotonic(self._monotonic_clock)
        work_deadline = work_started + self._oauth_bootstrap_policy.work_timeout_seconds
        operation_deadline = _OperationDeadline(
            monotonic_clock=self._monotonic_clock,
            started_monotonic=work_started,
            deadline_monotonic=work_deadline,
        )
        try:
            payload = self._request_control(
                {
                    "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                    "command": "bootstrap_open",
                    "binding": _bootstrap_binding_payload(binding),
                    "oauth_bootstrap_policy": oauth_bootstrap_policy_payload(
                        self._oauth_bootstrap_policy
                    ),
                    "oauth_bootstrap_policy_sha256": (
                        self._oauth_bootstrap_policy.canonical_sha256
                    ),
                },
                timeout=operation_deadline.remaining(),
                absolute_deadline_monotonic=work_deadline,
            )
            _require_exact_keys(
                payload,
                {
                    "schema_version",
                    "command",
                    "binding",
                    "oauth_bootstrap_policy_sha256",
                    "state",
                    "oauth_surface_available",
                    "model_surface_available",
                    "raw_authorization_material_persisted",
                },
            )
            _require_response_header(payload, "bootstrap_open")
            exact_binding = _parse_bootstrap_binding(payload["binding"])
            evidence = GatewayBootstrapActivatedEvidence(
                binding=exact_binding,
                policy_sha256=payload["oauth_bootstrap_policy_sha256"],  # type: ignore[arg-type]
                state=GatewayBootstrapState(payload["state"]),
                oauth_surface_available=payload["oauth_surface_available"],  # type: ignore[arg-type]
                model_surface_available=payload["model_surface_available"],  # type: ignore[arg-type]
                work_timeout_seconds=self._oauth_bootstrap_policy.work_timeout_seconds,
                work_started_monotonic=work_started,
                work_deadline_monotonic=work_deadline,
                raw_authorization_material_persisted=payload[
                    "raw_authorization_material_persisted"
                ],  # type: ignore[arg-type]
            )
            if (
                evidence.binding != binding
                or evidence.policy_sha256 != self._oauth_bootstrap_policy.canonical_sha256
            ):
                raise ValueError
            operation_deadline.remaining()
        except BaseException:
            self._poisoned = True
            raise GatewayBootstrapControlError(
                "OAuth bootstrap activation is indeterminate; deployment teardown is required"
            ) from None
        self._bootstrap_binding = binding
        self._bootstrap_work_deadline_monotonic = work_deadline
        self._bootstrap_state = GatewayBootstrapState.BOOTSTRAP
        return evidence

    def close_oauth_bootstrap(
        self,
        *,
        parent_deadline_monotonic: float | None = None,
    ) -> GatewayBootstrapCloseEvidence:
        """Revoke, cancel, drain, quiesce, and seal under a bootstrap-only clock."""

        binding = self._bootstrap_binding
        if (
            binding is None
            or self._bootstrap_work_deadline_monotonic is None
            or self._bootstrap_state is not GatewayBootstrapState.BOOTSTRAP
            or self._poisoned
        ):
            raise GatewayBootstrapControlError("no active OAuth bootstrap grant can close")
        close_timeout_seconds = self._oauth_bootstrap_policy.close_timeout_seconds
        started = _read_monotonic(self._monotonic_clock)
        deadline = started + close_timeout_seconds
        execution_deadline = deadline
        if parent_deadline_monotonic is not None:
            if (
                isinstance(parent_deadline_monotonic, bool)
                or not isinstance(parent_deadline_monotonic, (int, float))
                or not math.isfinite(parent_deadline_monotonic)
                or parent_deadline_monotonic <= 0
            ):
                raise ValueError("parent_deadline_monotonic must be positive and finite")
            execution_deadline = min(
                deadline,
                float(parent_deadline_monotonic),
            )

        def remaining() -> float:
            value = execution_deadline - _read_monotonic(self._monotonic_clock)
            if value <= 0:
                raise TimeoutError("OAuth bootstrap close deadline exceeded")
            return value

        completed_operations: list[str] = []
        failed_operation = "bootstrap_begin_revoke"
        revocation: GatewayBootstrapRevocationEvidence | None = None
        cancellation: GatewayBootstrapCancellationEvidence | None = None
        drain: GatewayBootstrapDrainEvidence | None = None
        quiescence: GatewayBootstrapQuiescenceEvidence | None = None
        try:
            self._bootstrap_state = GatewayBootstrapState.BOOTSTRAP_REVOKING
            revocation_raw = self._bootstrap_control(
                "bootstrap_begin_revoke",
                binding,
                remaining(),
                absolute_deadline_monotonic=execution_deadline,
            )
            parsed_revocation = GatewayBootstrapRevocationEvidence(
                binding=_parse_bootstrap_binding(revocation_raw["binding"]),
                state=GatewayBootstrapState(revocation_raw["state"]),
                oauth_new_requests_rejected=revocation_raw[
                    "oauth_new_requests_rejected"
                ],  # type: ignore[arg-type]
                model_surface_available=revocation_raw["model_surface_available"],  # type: ignore[arg-type]
                oauth_active_request_count_at_revoke=revocation_raw[
                    "oauth_active_request_count_at_revoke"
                ],  # type: ignore[arg-type]
                oauth_cancellation_initiated_request_count=revocation_raw[
                    "oauth_cancellation_initiated_request_count"
                ],  # type: ignore[arg-type]
            )
            remaining()
            revocation = parsed_revocation
            completed_operations.append("bootstrap_begin_revoke")
            failed_operation = "bootstrap_cancel_inflight"
            cancellation_raw = self._bootstrap_control(
                "bootstrap_cancel_inflight",
                binding,
                remaining(),
                absolute_deadline_monotonic=execution_deadline,
            )
            parsed_cancellation = GatewayBootstrapCancellationEvidence(
                binding=_parse_bootstrap_binding(cancellation_raw["binding"]),
                oauth_cancelled_request_count=cancellation_raw[
                    "oauth_cancelled_request_count"
                ],  # type: ignore[arg-type]
                cancellation_complete=cancellation_raw["cancellation_complete"],  # type: ignore[arg-type]
            )
            remaining()
            cancellation = parsed_cancellation
            completed_operations.append("bootstrap_cancel_inflight")
            failed_operation = "bootstrap_drain_streams"
            drain_raw = self._bootstrap_control(
                "bootstrap_drain_streams",
                binding,
                remaining(),
                absolute_deadline_monotonic=execution_deadline,
            )
            parsed_drain = GatewayBootstrapDrainEvidence(
                binding=_parse_bootstrap_binding(drain_raw["binding"]),
                oauth_streams_drained=drain_raw["oauth_streams_drained"],  # type: ignore[arg-type]
            )
            remaining()
            drain = parsed_drain
            completed_operations.append("bootstrap_drain_streams")
            failed_operation = "bootstrap_observe_quiescence"
            quiescence_raw = self._bootstrap_control(
                "bootstrap_observe_quiescence",
                binding,
                remaining(),
                absolute_deadline_monotonic=execution_deadline,
            )
            parsed_quiescence = GatewayBootstrapQuiescenceEvidence(
                binding=_parse_bootstrap_binding(quiescence_raw["binding"]),
                oauth_active_request_count=quiescence_raw[
                    "oauth_active_request_count"
                ],  # type: ignore[arg-type]
            )
            remaining()
            quiescence = parsed_quiescence
            completed_operations.append("bootstrap_observe_quiescence")
            failed_operation = "bootstrap_seal"
            seal_raw = self._bootstrap_control(
                "bootstrap_seal",
                binding,
                remaining(),
                absolute_deadline_monotonic=execution_deadline,
            )
            ended = _read_monotonic(self._monotonic_clock)
            if ended >= execution_deadline:
                raise TimeoutError("OAuth bootstrap close deadline exceeded")
            evidence = GatewayBootstrapCloseEvidence(
                binding=_parse_bootstrap_binding(seal_raw["binding"]),
                policy_sha256=seal_raw["oauth_bootstrap_policy_sha256"],  # type: ignore[arg-type]
                state_transitions=tuple(
                    GatewayBootstrapState(value)
                    for value in seal_raw["state_transitions"]  # type: ignore[union-attr]
                ),
                revocation=revocation,
                cancellation=cancellation,
                drain=drain,
                quiescence=quiescence,
                oauth_received_request_count=seal_raw[
                    "oauth_received_request_count"
                ],  # type: ignore[arg-type]
                oauth_provider_request_count=seal_raw["oauth_provider_request_count"],  # type: ignore[arg-type]
                oauth_denied_request_count=seal_raw["oauth_denied_request_count"],  # type: ignore[arg-type]
                oauth_request_limit_denied_count=seal_raw[
                    "oauth_request_limit_denied_count"
                ],  # type: ignore[arg-type]
                oauth_concurrency_limit_denied_count=seal_raw[
                    "oauth_concurrency_limit_denied_count"
                ],  # type: ignore[arg-type]
                oauth_rate_limit_denied_count=seal_raw[
                    "oauth_rate_limit_denied_count"
                ],  # type: ignore[arg-type]
                maximum_observed_concurrent_oauth_provider_requests=seal_raw[
                    "maximum_observed_concurrent_oauth_provider_requests"
                ],  # type: ignore[arg-type]
                maximum_observed_oauth_provider_requests_in_rate_window=seal_raw[
                    "maximum_observed_oauth_provider_requests_in_rate_window"
                ],  # type: ignore[arg-type]
                request_limit_verdict=LimitEnforcementVerdict(seal_raw["request_limit_verdict"]),
                concurrency_limit_verdict=LimitEnforcementVerdict(
                    seal_raw["concurrency_limit_verdict"]
                ),
                rate_limit_verdict=LimitEnforcementVerdict(seal_raw["rate_limit_verdict"]),
                model_provider_request_count=seal_raw["model_provider_request_count"],  # type: ignore[arg-type]
                close_timeout_seconds=close_timeout_seconds,
                close_started_monotonic=started,
                close_deadline_monotonic=deadline,
                close_ended_monotonic=ended,
                raw_headers_or_bodies_persisted=seal_raw[
                    "raw_headers_or_bodies_persisted"
                ],  # type: ignore[arg-type]
                raw_authorization_material_persisted=seal_raw[
                    "raw_authorization_material_persisted"
                ],  # type: ignore[arg-type]
            )
            if (
                evidence.binding != binding
                or evidence.policy_sha256 != self._oauth_bootstrap_policy.canonical_sha256
            ):
                raise ValueError
            evidence.validate_against(self._oauth_bootstrap_policy)
        except BaseException:
            self._poisoned = True
            self._bootstrap_state = GatewayBootstrapState.BOOTSTRAP_REVOKING
            partial_evidence: GatewayBootstrapClosePartialEvidence | None = None
            try:
                close_ended = _read_monotonic(self._monotonic_clock)
                partial_evidence = GatewayBootstrapClosePartialEvidence(
                    binding=binding,
                    policy_sha256=self._oauth_bootstrap_policy.canonical_sha256,
                    completed_operations=tuple(completed_operations),
                    failed_operation=failed_operation,
                    revocation=revocation,
                    cancellation=cancellation,
                    drain=drain,
                    quiescence=quiescence,
                    close_timeout_seconds=close_timeout_seconds,
                    close_started_monotonic=started,
                    close_deadline_monotonic=deadline,
                    close_ended_monotonic=close_ended,
                )
                partial_evidence.validate_against(self._oauth_bootstrap_policy)
            except BaseException:
                partial_evidence = None
            raise GatewayBootstrapControlError(
                "OAuth bootstrap close failed; deployment teardown is required",
                partial_evidence=partial_evidence,
            ) from None
        self._bootstrap_binding = None
        self._bootstrap_work_deadline_monotonic = None
        self._bootstrap_state = GatewayBootstrapState.NONE
        self._bootstrap_completed = True
        return evidence

    def _bootstrap_control(
        self,
        command: str,
        binding: GatewayBootstrapBinding,
        timeout: float,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> dict[str, object]:
        expected_keys = _BOOTSTRAP_RESPONSE_KEYS.get(command)
        if expected_keys is None:
            raise GatewayControlProtocolError("unknown OAuth bootstrap control command")
        payload = self._request_control(
            {
                "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                "command": command,
                "binding": _bootstrap_binding_payload(binding),
            },
            timeout=timeout,
            absolute_deadline_monotonic=absolute_deadline_monotonic,
        )
        _require_exact_keys(payload, expected_keys)
        _require_response_header(payload, command)
        if _parse_bootstrap_binding(payload["binding"]) != binding:
            raise GatewayControlProtocolError("OAuth bootstrap binding is stale or mismatched")
        return payload

    def activate_attempt(
        self,
        *,
        attempt_id: str,
        grant_id: str,
        model_runtime: ModelRuntimeDeclaration,
        attempt_gateway_policy: AttemptGatewayPolicy,
        agent_phase_timeout_seconds: int,
        control_timeout_seconds: float,
    ) -> ActivatedGatewayAttempt:
        """Require atomic ACTIVE acknowledgement before starting the Agent clock."""

        if self._deployment_closed:
            raise GatewayControlProtocolError("gateway deployment is already closed")
        if self._poisoned:
            raise GatewayAttemptActivationPoisoned()
        if not self._bootstrap_completed or self._bootstrap_state is not GatewayBootstrapState.NONE:
            raise GatewayControlProtocolError(
                "Attempt activation requires a sealed OAuth bootstrap lifecycle"
            )
        if (
            type(agent_phase_timeout_seconds) is not int
            or not 1 <= agent_phase_timeout_seconds <= 7200
        ):
            raise ValueError("agent_phase_timeout_seconds must be from 1 through 7200")
        try:
            activation_deadline = _OperationDeadline.start(
                self._monotonic_clock,
                control_timeout_seconds,
            )
        except Exception:
            self._poisoned = True
            raise GatewayAttemptActivationPoisoned() from None
        if type(model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if type(attempt_gateway_policy) is not AttemptGatewayPolicy:
            raise ValueError("attempt_gateway_policy must be an AttemptGatewayPolicy")
        binding = GatewayAttemptBinding(
            coding_task_id=self._gateway_bundle.identity.coding_task_id,
            gateway_identity_id=self._gateway_bundle.identity.identity_id,
            attempt_id=attempt_id,
            grant_id=grant_id,
        )
        try:
            grant = self._registry.activate(
                attempt_id=attempt_id,
                grant_id=grant_id,
                model_runtime=model_runtime,
                attempt_gateway_policy=attempt_gateway_policy,
                activate_gateway=lambda request: self._activate_gateway(
                    request,
                    agent_phase_timeout_seconds=agent_phase_timeout_seconds,
                    timeout=activation_deadline.remaining(),
                ),
            )
            clock = AgentPhaseClock.start(
                binding=grant.binding,
                timeout_seconds=agent_phase_timeout_seconds,
                monotonic_clock=self._monotonic_clock,
            )
        except Exception:
            self._poison_activation(binding, activation_deadline)
            raise GatewayAttemptActivationPoisoned() from None
        self._active_agent_phase_clock = clock
        return ActivatedGatewayAttempt(
            grant=ActivatedGatewayGrantView(
                binding=grant.binding,
                model_runtime=grant.model_runtime,
                attempt_gateway_policy=grant.attempt_gateway_policy,
                state=grant.state,
            ),
            agent_started_monotonic=clock.started_monotonic,
            agent_deadline_monotonic=clock.deadline_monotonic,
        )

    def close_attempt(
        self,
        *,
        grant_id: str,
        agent_ended_monotonic: float | None = None,
        close_timeout_seconds: int,
        stop_agent_processes: Callable[[float], int],
        drain_agent_process_streams: Callable[[float], bool],
        observe_agent_process_count: Callable[[float], int],
        before_usage_seal: Callable[[float], bool],
    ) -> AgentPhaseCloseEvidence:
        """Execute the fixed REVOKING-first barrier under its independent clock."""

        if not callable(drain_agent_process_streams):
            raise ValueError("drain_agent_process_streams must be callable")
        if not callable(observe_agent_process_count):
            raise ValueError("observe_agent_process_count must be callable")
        if not callable(before_usage_seal):
            raise ValueError("before_usage_seal must be callable")
        if self._poisoned:
            raise GatewayAttemptActivationPoisoned()
        if self._deployment_closed:
            raise GatewayControlProtocolError("gateway deployment is already closed")
        grant = self._registry.require_grant(grant_id)
        clock = self._active_agent_phase_clock
        if clock is None or clock.deadline_monotonic <= clock.started_monotonic:
            self._poisoned = True
            raise GatewayAttemptActivationPoisoned()

        def drain_streams(remaining: float) -> CloseStreamDrainEvidence:
            agent_drained = drain_agent_process_streams(remaining)
            if type(agent_drained) is not bool:
                raise GatewayControlProtocolError("Agent stream drain must return a bool")
            gateway = self._drain_gateway_streams(grant.binding, remaining)
            return CloseStreamDrainEvidence(
                binding=grant.binding,
                agent_process_streams_drained=agent_drained,
                model_gateway_streams_drained=gateway.model_gateway_streams_drained,
                oauth_gateway_streams_drained=gateway.oauth_gateway_streams_drained,
            )

        def observe_processes(remaining: float) -> ProcessQuiescenceObservation:
            count = observe_agent_process_count(remaining)
            if type(count) is not int or count < 0:
                raise GatewayControlProtocolError(
                    "Agent process observation must be a non-negative integer"
                )
            return ProcessQuiescenceObservation(
                binding=grant.binding,
                active_process_count=count,
            )

        try:
            agent_phase = clock.stop(ended_monotonic=agent_ended_monotonic)
            evidence = AgentPhaseCloseBarrier(monotonic_clock=self._monotonic_clock).close(
                registry=self._registry,
                grant_id=grant_id,
                agent_phase=agent_phase,
                close_timeout_seconds=close_timeout_seconds,
                close_started_monotonic=min(
                    agent_phase.ended_monotonic,
                    agent_phase.deadline_monotonic,
                ),
                begin_gateway_revocation=lambda exact_grant_id, remaining: (
                    self._begin_gateway_revocation(
                        _require_same_grant(grant, exact_grant_id),
                        remaining,
                    )
                ),
                stop_processes=stop_agent_processes,
                await_inflight_cancellation=lambda exact_grant_id, remaining: (
                    self._cancel_inflight(
                        _require_same_grant(grant, exact_grant_id),
                        remaining,
                    )
                ),
                drain_streams=drain_streams,
                observe_process_quiescence=observe_processes,
                observe_gateway_quiescence=lambda remaining: self._observe_quiescence(
                    grant.binding,
                    remaining,
                ),
                before_usage_seal=before_usage_seal,
                seal_usage_segment=lambda exact_grant_id, remaining: self._seal_usage(
                    _require_same_grant(grant, exact_grant_id),
                    remaining,
                ),
            )
        except BaseException:
            self._poisoned = True
            if grant.state is AttemptGrantState.ACTIVE:
                with suppress(BaseException):
                    grant.begin_revoke()
            raise
        self._active_agent_phase_clock = None
        return evidence

    def observe_attempt_progress(
        self,
        *,
        grant_id: str,
        after_sequence_number: int,
        control_timeout_seconds: float,
    ) -> GatewayProgressSnapshot:
        """Read one bounded, payload-free page of live model progress."""

        if type(after_sequence_number) is not int or after_sequence_number < 0:
            raise ValueError("after_sequence_number must be a non-negative int")
        if self._deployment_closed:
            raise GatewayControlProtocolError("gateway deployment is already closed")
        if self._poisoned:
            raise GatewayAttemptActivationPoisoned()
        grant = self._registry.require_grant(grant_id)
        payload = self._request_control(
            {
                "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                "command": "observe_progress",
                "binding": _binding_payload(grant.binding),
                "after_sequence_number": after_sequence_number,
            },
            timeout=_require_positive_timeout(control_timeout_seconds),
        )
        try:
            _require_exact_keys(
                payload,
                {
                    "schema_version",
                    "command",
                    "binding",
                    "after_sequence_number",
                    "latest_sequence_number",
                    "history_complete",
                    "events",
                    "model_active_request_count",
                    "raw_request_or_response_bodies_persisted",
                    "raw_authorization_material_persisted",
                },
            )
            _require_response_header(payload, "observe_progress")
            binding = _require_binding(payload, grant.binding, "observe_progress")
        except GatewayControlProtocolError:
            raise GatewayControlProtocolError(
                "gateway progress response schema is invalid",
                failure_kind=GatewayControlProtocolFailureKind.RESPONSE_SCHEMA_INVALID,
            ) from None
        if (
            payload["after_sequence_number"] != after_sequence_number
            or payload["history_complete"] is not True
            or payload["raw_request_or_response_bodies_persisted"] is not False
            or payload["raw_authorization_material_persisted"] is not False
        ):
            raise GatewayControlProtocolError(
                "gateway progress evidence is unsafe",
                failure_kind=GatewayControlProtocolFailureKind.PROGRESS_EVIDENCE_UNSAFE,
            )
        raw_events = payload["events"]
        if type(raw_events) is not list or len(raw_events) > 256:
            raise GatewayControlProtocolError(
                "gateway progress events are not bounded",
                failure_kind=GatewayControlProtocolFailureKind.PROGRESS_EVIDENCE_INVALID,
            )
        try:
            events = tuple(_parse_gateway_progress_event(item) for item in raw_events)
            return GatewayProgressSnapshot(
                binding=binding,
                after_sequence_number=after_sequence_number,
                latest_sequence_number=_nonnegative_int(
                    payload["latest_sequence_number"],
                    "latest_sequence_number",
                ),
                history_complete=payload["history_complete"],
                events=events,
                model_active_request_count=_nonnegative_int(
                    payload["model_active_request_count"],
                    "model_active_request_count",
                ),
            )
        except (GatewayControlProtocolError, TypeError, ValueError):
            raise GatewayControlProtocolError(
                "gateway progress evidence is invalid",
                failure_kind=GatewayControlProtocolFailureKind.PROGRESS_EVIDENCE_INVALID,
            ) from None

    def enter_finalization(
        self,
        *,
        control_timeout_seconds: float,
    ) -> FinalizationGatewayIsolationEvidence:
        if self._poisoned:
            raise GatewayAttemptActivationPoisoned()
        if self._deployment_closed:
            raise GatewayControlProtocolError("gateway deployment is already closed")
        timeout = _require_positive_timeout(control_timeout_seconds)
        return self._registry.enter_finalization(
            observe_gateway_isolation=lambda request: self._observe_finalization(
                request.coding_task_id,
                request.gateway_identity_id,
                timeout,
            )
        )

    def _poison_activation(
        self,
        binding: GatewayAttemptBinding,
        deadline: _OperationDeadline,
    ) -> None:
        self._poisoned = True
        current = self._registry.current_grant
        if (
            current is not None
            and current.binding == binding
            and current.state is AttemptGrantState.ACTIVE
        ):
            with suppress(Exception):
                current.begin_revoke()
        with suppress(Exception):
            self._bound_control_request("begin_revoke", binding, deadline.remaining())

    def close_deployment(self, *, operation_timeout_seconds: float) -> None:
        """Delete only exact owned resources and prove the container/networks absent."""

        if self._deployment_closed:
            raise GatewayDeploymentCloseError(("deployment-already-closed",))
        deadline = _OperationDeadline.start(
            self._monotonic_clock,
            operation_timeout_seconds,
        )
        failures: list[str] = []
        container = self._deployment.container
        try:
            if self._owned_container_labels(container, deadline.remaining()):
                removed = self._command_runner(
                    ("docker", "rm", "-f", container.container_id),
                    deadline.remaining(),
                )
                if removed.returncode != 0 or not self._container_absent(
                    container.container_id,
                    deadline.remaining(),
                ):
                    failures.append("container")
            elif not self._container_absent(
                container.container_id,
                deadline.remaining(),
            ):
                failures.append("container cleanup identity")
        except Exception:
            failures.append("container")
        for network in (self._deployment.agent_network, self._deployment.egress_network):
            try:
                if self._owned_network_labels(network, deadline.remaining()):
                    removed = self._command_runner(
                        ("docker", "network", "rm", network.network_id),
                        deadline.remaining(),
                    )
                    if removed.returncode != 0 or not self._network_absent(
                        network.network_id,
                        deadline.remaining(),
                    ):
                        failures.append(network.resource_role)
                elif not self._network_absent(
                    network.network_id,
                    deadline.remaining(),
                ):
                    failures.append(f"{network.resource_role} cleanup identity")
            except Exception:
                failures.append(network.resource_role)
        if failures:
            raise GatewayDeploymentCloseError(tuple(failures))
        self._deployment_closed = True

    def _require_ready(self, deadline: _OperationDeadline) -> None:
        request = {
            "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
            "command": "ready",
            "coding_task_id": self._gateway_bundle.identity.coding_task_id,
            "gateway_identity_id": self._gateway_bundle.identity.identity_id,
        }
        last_error: GatewayControlProtocolError | None = None
        for _ in range(40):
            try:
                payload = self._request_control(
                    request,
                    timeout=min(deadline.remaining(), 1.0),
                )
                _require_exact_keys(
                    payload,
                    {
                        "schema_version",
                        "command",
                        "coding_task_id",
                        "gateway_identity_id",
                        "model_port",
                        "oauth_port",
                        "control_port",
                        "control_bind_host",
                        "raw_request_or_response_bodies_persisted",
                        "raw_authorization_material_persisted",
                    },
                )
                if payload != {
                    "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                    "command": "ready",
                    "coding_task_id": self._gateway_bundle.identity.coding_task_id,
                    "gateway_identity_id": self._gateway_bundle.identity.identity_id,
                    "model_port": MODEL_GATEWAY_PORT,
                    "oauth_port": OAUTH_GATEWAY_PORT,
                    "control_port": CONTROL_PORT,
                    "control_bind_host": CONTROL_BIND_HOST,
                    "raw_request_or_response_bodies_persisted": False,
                    "raw_authorization_material_persisted": False,
                }:
                    raise GatewayControlProtocolError("gateway readiness evidence is invalid")
                return
            except GatewayControlProtocolError as error:
                last_error = error
                time.sleep(min(0.02, deadline.remaining()))
        raise GatewayControlProtocolError(
            "gateway control plane did not become ready"
        ) from last_error

    def _activate_gateway(
        self,
        request: GatewayGrantActivationRequest,
        *,
        agent_phase_timeout_seconds: int,
        timeout: float,
    ) -> GatewayGrantActivatedEvidence:
        payload = self._request_control(
            {
                "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                "command": "activate",
                "binding": _binding_payload(request.binding),
                "model_runtime": _model_runtime_payload(request.model_runtime),
                "attempt_gateway_policy": attempt_gateway_policy_payload(
                    request.attempt_gateway_policy
                ),
                "attempt_gateway_policy_sha256": (request.attempt_gateway_policy.canonical_sha256),
                "agent_phase_timeout_seconds": agent_phase_timeout_seconds,
            },
            timeout=timeout,
        )
        _require_exact_keys(
            payload,
            {
                "schema_version",
                "command",
                "binding",
                "model_runtime",
                "attempt_gateway_policy_sha256",
                "model_grant_state",
                "oauth_grant_state",
                "surfaces_activated_atomically",
                "policy_activated_atomically",
                "raw_request_or_response_bodies_persisted",
                "raw_authorization_material_persisted",
            },
        )
        _require_response_header(payload, "activate")
        binding = _parse_binding(payload["binding"])
        runtime = _parse_model_runtime(payload["model_runtime"])
        if (
            binding != request.binding
            or runtime != request.model_runtime
            or payload["attempt_gateway_policy_sha256"]
            != request.attempt_gateway_policy.canonical_sha256
            or payload["raw_request_or_response_bodies_persisted"] is not False
            or payload["raw_authorization_material_persisted"] is not False
        ):
            raise GatewayControlProtocolError("gateway activation evidence is not exact")
        return _construct_control_evidence(
            GatewayGrantActivatedEvidence,
            binding=binding,
            model_runtime=runtime,
            attempt_gateway_policy_sha256=payload["attempt_gateway_policy_sha256"],
            model_grant_state=_parse_state(payload["model_grant_state"]),
            oauth_grant_state=_parse_state(payload["oauth_grant_state"]),
            surfaces_activated_atomically=payload["surfaces_activated_atomically"],
            policy_activated_atomically=payload["policy_activated_atomically"],
        )

    def _begin_gateway_revocation(
        self,
        grant: AttemptGrant,
        timeout: float,
    ) -> GatewayRevocationStartedEvidence:
        payload = self._bound_control_request("begin_revoke", grant.binding, timeout)
        _require_exact_keys(
            payload,
            {
                "schema_version",
                "command",
                "binding",
                "model_grant_state",
                "oauth_grant_state",
                "model_new_requests_rejected",
                "oauth_new_requests_rejected",
                "surfaces_transitioned_atomically",
                "model_active_request_count_at_revoke",
                "oauth_active_request_count_at_revoke",
                "model_cancellation_initiated_request_count",
                "oauth_cancellation_initiated_request_count",
            },
        )
        binding = _require_binding(payload, grant.binding, "begin_revoke")
        return _construct_control_evidence(
            GatewayRevocationStartedEvidence,
            binding=binding,
            model_grant_state=_parse_state(payload["model_grant_state"]),
            oauth_grant_state=_parse_state(payload["oauth_grant_state"]),
            model_new_requests_rejected=payload["model_new_requests_rejected"],
            oauth_new_requests_rejected=payload["oauth_new_requests_rejected"],
            surfaces_transitioned_atomically=payload["surfaces_transitioned_atomically"],
            model_active_request_count_at_revoke=payload["model_active_request_count_at_revoke"],
            oauth_active_request_count_at_revoke=payload["oauth_active_request_count_at_revoke"],
            model_cancellation_initiated_request_count=payload[
                "model_cancellation_initiated_request_count"
            ],
            oauth_cancellation_initiated_request_count=payload[
                "oauth_cancellation_initiated_request_count"
            ],
        )

    def _cancel_inflight(
        self,
        grant: AttemptGrant,
        timeout: float,
    ) -> GatewayCancellationEvidence:
        payload = self._bound_control_request("cancel_inflight", grant.binding, timeout)
        _require_exact_keys(
            payload,
            {
                "schema_version",
                "command",
                "binding",
                "model_cancelled_inflight_request_count",
                "oauth_cancelled_inflight_request_count",
                "bulk_cancellation_complete",
            },
        )
        binding = _require_binding(payload, grant.binding, "cancel_inflight")
        return _construct_control_evidence(
            GatewayCancellationEvidence,
            binding=binding,
            model_cancelled_inflight_request_count=payload[
                "model_cancelled_inflight_request_count"
            ],
            oauth_cancelled_inflight_request_count=payload[
                "oauth_cancelled_inflight_request_count"
            ],
            bulk_cancellation_complete=payload["bulk_cancellation_complete"],
        )

    def _drain_gateway_streams(
        self,
        binding: GatewayAttemptBinding,
        timeout: float,
    ) -> _GatewayStreamDrainEvidence:
        payload = self._bound_control_request("drain_streams", binding, timeout)
        _require_exact_keys(
            payload,
            {
                "schema_version",
                "command",
                "binding",
                "model_gateway_streams_drained",
                "oauth_gateway_streams_drained",
            },
        )
        exact_binding = _require_binding(payload, binding, "drain_streams")
        for field in ("model_gateway_streams_drained", "oauth_gateway_streams_drained"):
            if type(payload[field]) is not bool:
                raise GatewayControlProtocolError("gateway stream drain evidence is invalid")
        return _GatewayStreamDrainEvidence(
            binding=exact_binding,
            model_gateway_streams_drained=payload["model_gateway_streams_drained"],
            oauth_gateway_streams_drained=payload["oauth_gateway_streams_drained"],
        )

    def _observe_quiescence(
        self,
        binding: GatewayAttemptBinding,
        timeout: float,
    ) -> GatewayQuiescenceObservation:
        payload = self._bound_control_request("observe_quiescence", binding, timeout)
        _require_exact_keys(
            payload,
            {
                "schema_version",
                "command",
                "binding",
                "model_active_request_count",
                "oauth_active_request_count",
            },
        )
        exact_binding = _require_binding(payload, binding, "observe_quiescence")
        return _construct_control_evidence(
            GatewayQuiescenceObservation,
            binding=exact_binding,
            model_active_request_count=payload["model_active_request_count"],
            oauth_active_request_count=payload["oauth_active_request_count"],
        )

    def _seal_usage(self, grant: AttemptGrant, timeout: float) -> GatewayUsageSealEvidence:
        payload = self._request_control(
            {
                "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                "command": "seal_usage",
                "binding": _binding_payload(grant.binding),
                "model_runtime": _model_runtime_payload(grant.model_runtime),
                "attempt_gateway_policy_sha256": (grant.attempt_gateway_policy.canonical_sha256),
            },
            timeout=timeout,
        )
        if payload.get("command") == "seal_usage_rejected":
            _require_exact_keys(
                payload,
                {
                    "schema_version",
                    "command",
                    "binding",
                    "reason_code",
                    "raw_request_or_response_bodies_persisted",
                    "raw_authorization_material_persisted",
                },
            )
            _require_response_header(payload, "seal_usage_rejected")
            binding = _require_binding(payload, grant.binding, "seal_usage_rejected")
            if (
                binding != grant.binding
                or payload["raw_request_or_response_bodies_persisted"] is not False
                or payload["raw_authorization_material_persisted"] is not False
            ):
                raise GatewayControlProtocolError("gateway usage rejection is not exact")
            try:
                reason = AgentPhaseCloseFailureReason(payload["reason_code"])
            except (TypeError, ValueError):
                raise GatewayControlProtocolError(
                    "gateway usage rejection reason is invalid"
                ) from None
            raise AgentPhaseCloseDiagnosedFailure(reason)
        keys = {
            "schema_version",
            "command",
            "binding",
            "model_runtime",
            "model_runtime_observation",
            "attempt_gateway_policy_evidence",
            "model_usage",
            "model_provider_request_count",
            "oauth_provider_request_count",
            "model_denied_request_count",
            "oauth_denied_request_count",
            "model_cancelled_inflight_request_count",
            "oauth_cancelled_inflight_request_count",
            "late_model_usage_event_count",
            "unknown_late_usage_event_count",
            "model_active_request_count_at_seal",
            "oauth_active_request_count_at_seal",
            "model_streams_drained",
            "oauth_streams_drained",
            "model_usage_segment_sealed",
            "oauth_usage_segment_sealed",
            "model_grant_state",
            "oauth_grant_state",
            "model_grant_state_transitions",
            "oauth_grant_state_transitions",
            "model_usage_event_count",
            "raw_request_or_response_bodies_persisted",
            "raw_authorization_material_persisted",
        }
        _require_exact_keys(payload, keys)
        _require_response_header(payload, "seal_usage")
        binding = _parse_binding(payload["binding"])
        runtime = _parse_model_runtime(payload["model_runtime"])
        try:
            model_runtime_observation = parse_gateway_model_runtime_observation_payload(
                payload["model_runtime_observation"]
            )
            policy_evidence = parse_attempt_gateway_policy_evidence_payload(
                payload["attempt_gateway_policy_evidence"],
                policy=grant.attempt_gateway_policy,
            )
        except ValueError:
            raise GatewayControlProtocolError("gateway terminal evidence is invalid") from None
        if (
            binding != grant.binding
            or runtime != grant.model_runtime
            or model_runtime_observation.provider is not self._gateway_bundle.identity.provider
            or model_runtime_observation.model_runtime != runtime
            or model_runtime_observation.inference_request_count
            != payload["model_provider_request_count"]
            or payload["raw_request_or_response_bodies_persisted"] is not False
            or payload["raw_authorization_material_persisted"] is not False
        ):
            raise GatewayControlProtocolError("gateway usage seal is not exact")
        return _construct_control_evidence(
            GatewayUsageSealEvidence,
            binding=binding,
            model_runtime=runtime,
            model_runtime_observation=model_runtime_observation,
            attempt_gateway_policy_evidence=policy_evidence,
            model_usage=_parse_model_usage(payload["model_usage"]),
            model_provider_request_count=payload["model_provider_request_count"],
            oauth_provider_request_count=payload["oauth_provider_request_count"],
            model_denied_request_count=payload["model_denied_request_count"],
            oauth_denied_request_count=payload["oauth_denied_request_count"],
            model_cancelled_inflight_request_count=payload[
                "model_cancelled_inflight_request_count"
            ],
            oauth_cancelled_inflight_request_count=payload[
                "oauth_cancelled_inflight_request_count"
            ],
            late_model_usage_event_count=payload["late_model_usage_event_count"],
            unknown_late_usage_event_count=payload["unknown_late_usage_event_count"],
            model_active_request_count_at_seal=payload["model_active_request_count_at_seal"],
            oauth_active_request_count_at_seal=payload["oauth_active_request_count_at_seal"],
            model_streams_drained=payload["model_streams_drained"],
            oauth_streams_drained=payload["oauth_streams_drained"],
            model_usage_segment_sealed=payload["model_usage_segment_sealed"],
            oauth_usage_segment_sealed=payload["oauth_usage_segment_sealed"],
            model_grant_state=_parse_state(payload["model_grant_state"]),
            oauth_grant_state=_parse_state(payload["oauth_grant_state"]),
            model_grant_state_transitions=_parse_transitions(
                payload["model_grant_state_transitions"]
            ),
            oauth_grant_state_transitions=_parse_transitions(
                payload["oauth_grant_state_transitions"]
            ),
            model_usage_event_count=payload["model_usage_event_count"],
            raw_request_or_response_bodies_persisted=payload[
                "raw_request_or_response_bodies_persisted"
            ],
            raw_authorization_material_persisted=payload["raw_authorization_material_persisted"],
        )

    def _observe_finalization(
        self,
        coding_task_id: str,
        gateway_identity_id: str,
        timeout: float,
    ) -> FinalizationGatewayIsolationEvidence:
        payload = self._request_control(
            {
                "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                "command": "enter_finalization",
                "coding_task_id": coding_task_id,
                "gateway_identity_id": gateway_identity_id,
            },
            timeout=timeout,
        )
        _require_exact_keys(
            payload,
            {
                "schema_version",
                "command",
                "coding_task_id",
                "gateway_identity_id",
                "attempt_grant_created",
                "model_gateway_available",
                "external_network_available",
                "model_usage",
            },
        )
        _require_response_header(payload, "enter_finalization")
        if (
            payload["coding_task_id"] != coding_task_id
            or payload["gateway_identity_id"] != gateway_identity_id
        ):
            raise GatewayControlProtocolError("finalization evidence is not task-bound")
        return _construct_control_evidence(
            FinalizationGatewayIsolationEvidence,
            coding_task_id=coding_task_id,
            gateway_identity_id=gateway_identity_id,
            attempt_grant_created=payload["attempt_grant_created"],
            model_gateway_available=payload["model_gateway_available"],
            external_network_available=payload["external_network_available"],
            model_usage=_parse_model_usage(payload["model_usage"]),
        )

    def _bound_control_request(
        self,
        command: str,
        binding: GatewayAttemptBinding,
        timeout: float,
    ) -> dict[str, object]:
        return self._request_control(
            {
                "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                "command": command,
                "binding": _binding_payload(binding),
            },
            timeout=timeout,
        )

    def _request_control(
        self,
        request: dict[str, object],
        *,
        timeout: float,
        absolute_deadline_monotonic: float | None = None,
    ) -> dict[str, object]:
        serialized = json.dumps(
            request,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        try:
            arguments = (
                "docker",
                "exec",
                self._deployment.container.container_id,
                str(self._deployment.control_node_executable),
                "-e",
                _CONTROL_CLIENT_SOURCE,
                serialized,
            )
            exact_timeout = _require_positive_timeout(timeout)
            if (
                absolute_deadline_monotonic is not None
                and self._absolute_deadline_command_runner is not None
            ):
                completed = self._absolute_deadline_command_runner(
                    arguments,
                    absolute_deadline_monotonic,
                )
            else:
                completed = self._command_runner(arguments, exact_timeout)
        except subprocess.TimeoutExpired:
            raise GatewayControlTransportError(
                "gateway control transport timed out",
                failure_kind=GatewayControlTransportFailureKind.TIMEOUT,
            ) from None
        except Exception:
            raise GatewayControlTransportError(
                "gateway control transport invocation failed",
                failure_kind=GatewayControlTransportFailureKind.INVOCATION_FAILED,
            ) from None
        if completed.returncode != 0:
            raise GatewayControlTransportError(
                "gateway control command failed",
                failure_kind=GatewayControlTransportFailureKind.NONZERO_EXIT,
            )
        output = completed.stdout
        if type(output) is not str or len(output.encode("utf-8")) > CONTROL_OUTPUT_LIMIT_BYTES:
            raise GatewayControlProtocolError(
                "gateway control output was not bounded text",
                failure_kind=GatewayControlProtocolFailureKind.CONTROL_OUTPUT_INVALID,
            )
        try:
            payload = json.loads(
                output,
                object_pairs_hook=_unique_json_object,
                parse_constant=lambda value: (_raise_invalid_json(value)),
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            raise GatewayControlProtocolError(
                "gateway control output was not strict JSON",
                failure_kind=GatewayControlProtocolFailureKind.CONTROL_OUTPUT_INVALID,
            ) from None
        if type(payload) is not dict or any(type(key) is not str for key in payload):
            raise GatewayControlProtocolError(
                "gateway control output must be one object",
                failure_kind=GatewayControlProtocolFailureKind.CONTROL_OUTPUT_INVALID,
            )
        return payload

    def _owned_container_labels(
        self,
        container: GatewayContainerIdentity,
        timeout: float,
    ) -> bool:
        completed = self._command_runner(
            (
                "docker",
                "inspect",
                "--format",
                "{{json .Config.Labels}}",
                container.container_id,
            ),
            timeout,
        )
        return completed.returncode == 0 and _labels_match(
            completed.stdout,
            resource_role=_CONTAINER_ROLE,
            coding_task_id=container.coding_task_id,
            gateway_identity_id=container.gateway_identity_id,
            cleanup_identity_id=container.cleanup_identity_id,
            production_run_id=container.production_run_id,
        )

    def _owned_network_labels(
        self,
        network: GatewayNetworkIdentity,
        timeout: float,
    ) -> bool:
        completed = self._command_runner(
            (
                "docker",
                "network",
                "inspect",
                "--format",
                "{{json .Labels}}",
                network.network_id,
            ),
            timeout,
        )
        return completed.returncode == 0 and _labels_match(
            completed.stdout,
            resource_role=network.resource_role,
            coding_task_id=network.coding_task_id,
            gateway_identity_id=network.gateway_identity_id,
            cleanup_identity_id=network.cleanup_identity_id,
            production_run_id=network.production_run_id,
        )

    def _container_absent(self, container_id: str, timeout: float) -> bool:
        return _container_absence_proven(
            self._command_runner(
                (
                    "docker",
                    "inspect",
                    "--format",
                    "{{json .Config.Labels}}",
                    container_id,
                ),
                timeout,
            ),
            container_id,
        )

    def _network_absent(self, network_id: str, timeout: float) -> bool:
        return _network_absence_proven(
            self._command_runner(
                (
                    "docker",
                    "network",
                    "inspect",
                    "--format",
                    "{{json .Labels}}",
                    network_id,
                ),
                timeout,
            ),
            network_id,
        )


def _validate_runtime_inputs(
    *,
    gateway_bundle: DeclaredGatewayBundle,
    deployment: GatewayDeploymentHandle,
    command_runner: CommandRunner,
    monotonic_clock: Callable[[], float],
) -> None:
    _validate_topology(gateway_bundle)
    if type(deployment) is not GatewayDeploymentHandle:
        raise ValueError("deployment must be a GatewayDeploymentHandle")
    if not callable(command_runner):
        raise ValueError("command_runner must be callable")
    if not callable(monotonic_clock):
        raise ValueError("monotonic_clock must be callable")
    identity = gateway_bundle.identity
    spec = gateway_bundle.deployment
    if (
        deployment.container.container_name != spec.container_name
        or deployment.container.coding_task_id != identity.coding_task_id
        or deployment.container.gateway_identity_id != identity.identity_id
        or deployment.agent_network.network_name != spec.agent_network_name
        or deployment.egress_network.network_name != spec.egress_network_name
    ):
        raise ValueError("deployment resources do not match the declared gateway bundle")


def _validate_topology(gateway_bundle: DeclaredGatewayBundle) -> None:
    if type(gateway_bundle) is not DeclaredGatewayBundle:
        raise ValueError("gateway_bundle must be a DeclaredGatewayBundle")
    spec = gateway_bundle.deployment
    if (
        gateway_bundle.model.endpoint.port != MODEL_GATEWAY_PORT
        or gateway_bundle.oauth.endpoint.port != OAUTH_GATEWAY_PORT
        or spec.control_port != CONTROL_PORT
        or spec.control_bind_host != CONTROL_BIND_HOST
        or spec.control_reachable_from_agent_network is not False
        or spec.control_transport is not GatewayControlTransport.DOCKER_EXEC_LOOPBACK_HTTP
        or spec.agent_network_name == spec.egress_network_name
        or gateway_bundle.model.endpoint.network_alias
        == gateway_bundle.oauth.endpoint.network_alias
        or gateway_bundle.model.direct_provider_route_denied is not True
        or gateway_bundle.oauth.direct_provider_route_denied is not True
        or gateway_bundle.model.general_proxy_disabled is not True
        or gateway_bundle.oauth.general_proxy_disabled is not True
    ):
        raise ValueError("gateway bundle differs from the exact production gateway topology")


def _create_network(
    command_runner: CommandRunner,
    *,
    network_name: str,
    internal: bool,
    resource_role: str,
    coding_task_id: str,
    gateway_identity_id: str,
    cleanup_identity_id: str,
    production_run_id: str,
    timeout: float,
) -> str:
    arguments = ["docker", "network", "create"]
    if internal:
        arguments.append("--internal")
    for key, value in _resource_labels(
        resource_role=resource_role,
        coding_task_id=coding_task_id,
        gateway_identity_id=gateway_identity_id,
        cleanup_identity_id=cleanup_identity_id,
        production_run_id=production_run_id,
    ).items():
        arguments.extend(("--label", f"{key}={value}"))
    arguments.append(network_name)
    completed = command_runner(tuple(arguments), timeout)
    _require_success(completed, "gateway network creation failed")
    return _parse_created_id(completed.stdout)


def _create_gateway_container(
    command_runner: CommandRunner,
    *,
    gateway_bundle: DeclaredGatewayBundle,
    sidecar_program: GatewaySidecarProgram,
    cleanup_identity_id: str,
    production_run_id: str,
    timeout: float,
) -> str:
    identity = gateway_bundle.identity
    spec = gateway_bundle.deployment
    arguments = [
        "docker",
        "create",
        "--name",
        spec.container_name,
        "--pull",
        "never",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "128",
        "--memory",
        "256m",
        "--cpus",
        "1",
        "--log-driver",
        "none",
        "--user",
        "10001:10001",
        "--network",
        spec.egress_network_name,
    ]
    for key, value in _resource_labels(
        resource_role=_CONTAINER_ROLE,
        coding_task_id=identity.coding_task_id,
        gateway_identity_id=identity.identity_id,
        cleanup_identity_id=cleanup_identity_id,
        production_run_id=production_run_id,
    ).items():
        arguments.extend(("--label", f"{key}={value}"))
    environment = {
        "AML_CODING_TASK_ID": identity.coding_task_id,
        "AML_GATEWAY_IDENTITY_ID": identity.identity_id,
        "AML_MODEL_PORT": str(MODEL_GATEWAY_PORT),
        "AML_OAUTH_PORT": str(OAUTH_GATEWAY_PORT),
        "AML_CONTROL_PORT": str(CONTROL_PORT),
        "AML_CONTROL_BIND_HOST": CONTROL_BIND_HOST,
        "AML_MODEL_ROUTES": _route_json(gateway_bundle.model.allowed_routes),
        "AML_OAUTH_ROUTES": _route_json(gateway_bundle.oauth.allowed_routes),
        "AML_MODEL_UPSTREAM_AUTHORITIES": _canonical_json(
            list(gateway_bundle.model.upstream_authorities)
        ),
        "AML_OAUTH_UPSTREAM_AUTHORITIES": _canonical_json(
            list(gateway_bundle.oauth.upstream_authorities)
        ),
        "AML_RAW_PERSISTENCE_DISABLED": "1",
        "AML_SIDECAR_SOURCE_SHA256": sidecar_program.server_source_sha256,
    }
    for key, value in sorted(environment.items()):
        arguments.extend(("--env", f"{key}={value}"))
    arguments.extend(
        (
            spec.image_ref,
            str(sidecar_program.node_executable),
            "-e",
            sidecar_program.server_source,
        )
    )
    completed = command_runner(tuple(arguments), timeout)
    _require_success(completed, "gateway container creation failed")
    return _parse_created_id(completed.stdout)


def _route_json(routes: tuple[object, ...]) -> str:
    return _canonical_json(
        [
            {"method": route.method.value, "target": route.target}  # type: ignore[attr-defined]
            for route in routes
        ]
    )


def _canonical_json(value: object) -> str:
    return json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True)


def _resource_labels(
    *,
    resource_role: str,
    coding_task_id: str,
    gateway_identity_id: str,
    cleanup_identity_id: str,
    production_run_id: str,
) -> dict[str, str]:
    return {
        _RESOURCE_ROLE_LABEL: resource_role,
        _CODING_TASK_LABEL: coding_task_id,
        _GATEWAY_IDENTITY_LABEL: gateway_identity_id,
        _CLEANUP_IDENTITY_LABEL: cleanup_identity_id,
        _PRODUCTION_RUN_LABEL: production_run_id,
    }


def _labels_match(
    serialized: str,
    *,
    resource_role: str,
    coding_task_id: str,
    gateway_identity_id: str,
    cleanup_identity_id: str,
    production_run_id: str,
) -> bool:
    try:
        labels = json.loads(
            serialized,
            object_pairs_hook=_unique_json_object,
            parse_constant=lambda value: (_raise_invalid_json(value)),
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        return False
    if type(labels) is not dict:
        return False
    expected = _resource_labels(
        resource_role=resource_role,
        coding_task_id=coding_task_id,
        gateway_identity_id=gateway_identity_id,
        cleanup_identity_id=cleanup_identity_id,
        production_run_id=production_run_id,
    )
    return all(labels.get(key) == value for key, value in expected.items())


def _require_success(completed: subprocess.CompletedProcess[str], message: str) -> None:
    if not isinstance(completed, subprocess.CompletedProcess) or completed.returncode != 0:
        raise GatewayDeploymentOpenError(message)


def _parse_created_id(value: str) -> str:
    if type(value) is not str:
        raise GatewayDeploymentOpenError("Docker did not return a text resource id")
    identifier = value.strip()
    if _CONTAINER_ID.fullmatch(identifier) is None:
        raise GatewayDeploymentOpenError("Docker returned a non-exact resource id")
    return identifier


def _cleanup_partial_deployment(
    command_runner: CommandRunner,
    *,
    container_id: str | None,
    networks: tuple[tuple[str, str], ...],
    deadline: _OperationDeadline,
) -> tuple[str, ...]:
    unproven: list[str] = []
    if container_id is not None:
        try:
            command_runner(
                ("docker", "rm", "-f", container_id),
                deadline.remaining(),
            )
            inspected = command_runner(
                ("docker", "inspect", container_id),
                deadline.remaining(),
            )
            if not _container_absence_proven(inspected, container_id):
                unproven.append(container_id)
        except Exception:
            unproven.append(container_id)
    for network_id, _network_name in reversed(networks):
        try:
            command_runner(
                ("docker", "network", "rm", network_id),
                deadline.remaining(),
            )
            inspected = command_runner(
                ("docker", "network", "inspect", network_id),
                deadline.remaining(),
            )
            if not _network_absence_proven(inspected, network_id):
                unproven.append(network_id)
        except Exception:
            unproven.append(network_id)
    return tuple(unproven)


def _require_runtime_name(label: str, value: str) -> None:
    if type(value) is not str or _SAFE_RUNTIME_NAME.fullmatch(value) is None:
        raise ValueError(f"{label} must be one safe lowercase runtime name")


def _require_positive_timeout(value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("operation timeout must be one positive finite number")
    return float(value)


def _read_monotonic(clock: Callable[[], float]) -> float:
    value = clock()
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("monotonic_clock must return one finite number")
    return float(value)


def _container_absence_proven(
    completed: subprocess.CompletedProcess[str],
    container_id: str,
) -> bool:
    return (
        isinstance(completed, subprocess.CompletedProcess)
        and completed.returncode == 1
        and completed.stderr.strip() == f"Error: No such object: {container_id}"
        and completed.stdout.strip() in ("", "[]")
    )


def _network_absence_proven(
    completed: subprocess.CompletedProcess[str],
    network_id: str,
) -> bool:
    return (
        isinstance(completed, subprocess.CompletedProcess)
        and completed.returncode == 1
        and completed.stderr.strip()
        == f"Error response from daemon: network {network_id} not found"
        and completed.stdout.strip() in ("", "[]")
    )


def _binding_payload(binding: GatewayAttemptBinding) -> dict[str, str]:
    return {
        "coding_task_id": binding.coding_task_id,
        "gateway_identity_id": binding.gateway_identity_id,
        "attempt_id": binding.attempt_id,
        "grant_id": binding.grant_id,
    }


def _bootstrap_binding_payload(binding: GatewayBootstrapBinding) -> dict[str, str]:
    return {
        "coding_task_id": binding.coding_task_id,
        "gateway_identity_id": binding.gateway_identity_id,
        "bootstrap_id": binding.bootstrap_id,
    }


def _parse_bootstrap_binding(value: object) -> GatewayBootstrapBinding:
    if type(value) is not dict:
        raise GatewayControlProtocolError("OAuth bootstrap binding must be an object")
    _require_exact_keys(value, {"coding_task_id", "gateway_identity_id", "bootstrap_id"})
    try:
        return GatewayBootstrapBinding(
            coding_task_id=value["coding_task_id"],  # type: ignore[arg-type]
            gateway_identity_id=value["gateway_identity_id"],  # type: ignore[arg-type]
            bootstrap_id=value["bootstrap_id"],  # type: ignore[arg-type]
        )
    except (TypeError, ValueError):
        raise GatewayControlProtocolError("OAuth bootstrap binding is invalid") from None


def _parse_binding(value: object) -> GatewayAttemptBinding:
    if type(value) is not dict:
        raise GatewayControlProtocolError("gateway binding must be an object")
    _require_exact_keys(
        value,
        {"coding_task_id", "gateway_identity_id", "attempt_id", "grant_id"},
    )
    try:
        return GatewayAttemptBinding(
            coding_task_id=value["coding_task_id"],  # type: ignore[arg-type]
            gateway_identity_id=value["gateway_identity_id"],  # type: ignore[arg-type]
            attempt_id=value["attempt_id"],  # type: ignore[arg-type]
            grant_id=value["grant_id"],  # type: ignore[arg-type]
        )
    except (TypeError, ValueError):
        raise GatewayControlProtocolError("gateway binding is invalid") from None


def _model_runtime_payload(runtime: ModelRuntimeDeclaration) -> dict[str, object]:
    return {
        "requested_model_id": runtime.requested_model_id,
        "resolved_model_id": runtime.resolved_model_id,
        "model_request_parameters": [
            {
                "name": parameter.name,
                "value_type": _parameter_value_type(parameter.value),
                "value": _parameter_wire_value(parameter.value),
            }
            for parameter in runtime.model_request_parameters
        ],
    }


def _parse_model_runtime(value: object) -> ModelRuntimeDeclaration:
    if type(value) is not dict:
        raise GatewayControlProtocolError("model runtime must be an object")
    _require_exact_keys(
        value,
        {"requested_model_id", "resolved_model_id", "model_request_parameters"},
    )
    raw_parameters = value["model_request_parameters"]
    if type(raw_parameters) is not list:
        raise GatewayControlProtocolError("model runtime parameters must be a list")
    parameters: list[ModelRequestParameter] = []
    try:
        for raw in raw_parameters:
            if type(raw) is not dict:
                raise ValueError
            _require_exact_keys(raw, {"name", "value_type", "value"})
            parameters.append(
                ModelRequestParameter(
                    raw["name"],
                    _parse_parameter_wire_value(raw["value_type"], raw["value"]),
                )
            )
        return ModelRuntimeDeclaration(
            requested_model_id=value["requested_model_id"],  # type: ignore[arg-type]
            resolved_model_id=value["resolved_model_id"],  # type: ignore[arg-type]
            model_request_parameters=tuple(parameters),
        )
    except (TypeError, ValueError):
        raise GatewayControlProtocolError("model runtime is invalid") from None


def _parameter_value_type(value: object) -> str:
    if type(value) is str:
        return "string"
    if type(value) is bool:
        return "boolean"
    if type(value) is int:
        return "integer"
    if type(value) is float:
        return "float"
    raise GatewayControlProtocolError("model parameter has an unsupported scalar type")


def _parameter_wire_value(value: object) -> object:
    if type(value) is int:
        return str(value)
    if type(value) is float:
        return value.hex()
    return value


def _parse_parameter_wire_value(value_type: object, value: object) -> str | int | float | bool:
    if value_type == "string" and type(value) is str:
        return value
    if value_type == "boolean" and type(value) is bool:
        return value
    if value_type == "integer" and type(value) is str:
        try:
            parsed = int(value, 10)
        except ValueError:
            pass
        else:
            if str(parsed) == value:
                return parsed
    if value_type == "float" and type(value) is str:
        try:
            parsed_float = float.fromhex(value)
        except ValueError:
            pass
        else:
            if math.isfinite(parsed_float) and parsed_float.hex() == value:
                return parsed_float
    raise GatewayControlProtocolError("model parameter scalar encoding is invalid")


def _parse_model_usage(value: object) -> ModelUsageDelta:
    if type(value) is not dict:
        raise GatewayControlProtocolError("model usage must be an object")
    _require_exact_keys(
        value,
        {
            "input_tokens",
            "output_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        },
    )
    return _construct_control_evidence(
        ModelUsageDelta,
        input_tokens=value["input_tokens"],
        output_tokens=value["output_tokens"],
        cache_read_input_tokens=value["cache_read_input_tokens"],
        cache_creation_input_tokens=value["cache_creation_input_tokens"],
    )


def _parse_state(value: object) -> AttemptGrantState:
    if type(value) is not str:
        raise GatewayControlProtocolError("gateway grant state must be a string")
    try:
        return AttemptGrantState(value)
    except ValueError:
        raise GatewayControlProtocolError("gateway grant state is invalid") from None


def _parse_transitions(value: object) -> tuple[AttemptGrantState, ...]:
    if type(value) is not list:
        raise GatewayControlProtocolError("gateway grant transitions must be a list")
    return tuple(_parse_state(item) for item in value)


def _require_response_header(payload: dict[str, object], command: str) -> None:
    if (
        payload.get("schema_version") != GATEWAY_CONTROL_SCHEMA_VERSION
        or payload.get("command") != command
    ):
        raise GatewayControlProtocolError("gateway response header is invalid")


def _require_binding(
    payload: dict[str, object],
    expected: GatewayAttemptBinding,
    command: str,
) -> GatewayAttemptBinding:
    _require_response_header(payload, command)
    binding = _parse_binding(payload["binding"])
    if binding != expected:
        raise GatewayControlProtocolError("gateway response binding is stale or mismatched")
    return binding


def _require_exact_keys(value: dict[object, object], expected: set[str]) -> None:
    if set(value) != expected or any(type(key) is not str for key in value):
        raise GatewayControlProtocolError("gateway control object has an unexpected schema")


def _construct_control_evidence(evidence_type, **fields):
    try:
        return evidence_type(**fields)
    except (TypeError, ValueError):
        raise GatewayControlProtocolError("gateway control evidence is invalid") from None


def _parse_gateway_progress_event(value: object) -> GatewayProgressEvent:
    if type(value) is not dict:
        raise ValueError("progress event must be an object")
    _require_exact_keys(
        value,
        {"sequence_number", "request_sequence_number", "kind"},
    )
    return GatewayProgressEvent(
        sequence_number=_nonnegative_int(value["sequence_number"], "sequence_number"),
        request_sequence_number=_nonnegative_int(
            value["request_sequence_number"],
            "request_sequence_number",
        ),
        kind=GatewayProgressKind(value["kind"]),
    )


def _nonnegative_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative int")
    return value


def _require_same_grant(grant: AttemptGrant, grant_id: str) -> AttemptGrant:
    if grant.grant_id != grant_id:
        raise GatewayControlProtocolError("gateway close operation named a different grant")
    return grant


def _raise_invalid_json(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value
