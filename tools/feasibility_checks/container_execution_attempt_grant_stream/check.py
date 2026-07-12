"""Synthetic in-flight stream revocation feasibility check."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from enum import Enum


class GrantState(str, Enum):
    ACTIVE = "ACTIVE"
    REVOKING = "REVOKING"
    REVOKED = "REVOKED"


@dataclass
class FakeGateway:
    attempt_id: str
    state: GrantState = GrantState.ACTIVE
    active_request_count: int = 0
    usage_by_attempt: dict[str, int] = field(default_factory=dict)
    events: list[str] = field(default_factory=list)

    def open_stream(self) -> None:
        if self.state is not GrantState.ACTIVE:
            raise RuntimeError("new request rejected")
        self.active_request_count += 1

    def begin_revocation(self) -> None:
        self.state = GrantState.REVOKING
        self.events.extend(["REVOKING", "reject_new_requests"])

    def attribute_late_usage(self, tokens: int) -> None:
        previous_usage = self.usage_by_attempt.get(self.attempt_id, 0)
        self.usage_by_attempt[self.attempt_id] = previous_usage + tokens

    def cancel_and_drain(self) -> None:
        self.events.extend(["cancel_inflight_streams", "drain_streams"])
        self.active_request_count = 0
        self.events.append("active_request_count_zero")

    def seal(self) -> None:
        if self.active_request_count != 0:
            raise RuntimeError("cannot seal with active requests")
        self.events.append("seal_usage")
        self.state = GrantState.REVOKED
        self.events.append("REVOKED")


def main() -> int:
    gateway = FakeGateway(attempt_id="attempt-1")
    gateway.open_stream()
    gateway.begin_revocation()
    try:
        gateway.open_stream()
    except RuntimeError:
        rejected_during_revoking = True
    else:
        rejected_during_revoking = False

    gateway.attribute_late_usage(17)
    gateway.cancel_and_drain()
    gateway.seal()

    expected_events = [
        "REVOKING",
        "reject_new_requests",
        "cancel_inflight_streams",
        "drain_streams",
        "active_request_count_zero",
        "seal_usage",
        "REVOKED",
    ]
    assertions = {
        "rejected_during_revoking": rejected_during_revoking,
        "events_ordered": gateway.events == expected_events,
        "old_attempt_owns_late_usage": gateway.usage_by_attempt == {"attempt-1": 17},
        "active_count_zero": gateway.active_request_count == 0,
        "terminal_state_revoked": gateway.state is GrantState.REVOKED,
    }
    if not all(assertions.values()):
        raise AssertionError(assertions)
    print(json.dumps({"status": "passed", "assertions": assertions}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
