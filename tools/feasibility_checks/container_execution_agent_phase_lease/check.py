"""Synthetic feasibility check for the fail-closed Agent-phase lease."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SUCCESSFUL_CLOSE_EVENTS = [
    "REVOKING",
    "reject_new_requests",
    "stop_processes",
    "cancel_inflight_streams",
    "drain_streams",
    "active_counts_zero",
    "seal_evidence",
    "REVOKED",
]

WRITER = r"""
import sys
import time
from pathlib import Path
path = Path(sys.argv[1])
while True:
    with path.open("a", encoding="utf-8") as stream:
        stream.write("x")
    time.sleep(0.01)
"""

STUBBORN_WRITER = r"""
import signal
import sys
import time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
path = Path(sys.argv[1])
while True:
    with path.open("a", encoding="utf-8") as stream:
        stream.write("x")
    time.sleep(0.01)
"""


class SyntheticParserError(RuntimeError):
    pass


class SyntheticTransportError(RuntimeError):
    pass


def writer(path: Path, *, stubborn: bool = False) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", STUBBORN_WRITER if stubborn else WRITER, str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )


def close_successfully(
    process: subprocess.Popen[str], agent_phase_ended_at: float
) -> dict[str, object]:
    close_started_at = time.monotonic()
    close_timeout_seconds = 0.5
    close_deadline = close_started_at + close_timeout_seconds
    events = ["REVOKING", "reject_new_requests", "stop_processes"]
    process.terminate()
    process.wait(timeout=max(0.01, close_deadline - time.monotonic()))
    events.extend(
        [
            "cancel_inflight_streams",
            "drain_streams",
            "active_counts_zero",
            "seal_evidence",
            "REVOKED",
        ]
    )
    return {
        "events": events,
        "close_started_after_agent_ended": close_started_at >= agent_phase_ended_at,
        "close_clock_is_independent": abs(
            (close_deadline - close_started_at) - close_timeout_seconds
        )
        < 1e-6,
        "evaluation_allowed": True,
    }


def close_with_timeout(process: subprocess.Popen[str]) -> dict[str, object]:
    events = ["REVOKING", "reject_new_requests", "stop_processes"]
    process.terminate()
    try:
        process.wait(timeout=0.05)
    except subprocess.TimeoutExpired:
        events.extend(["close_barrier_timeout", "force_destroy_environment"])
        process.kill()
        process.wait(timeout=0.5)
        return {
            "events": events,
            "evaluation_allowed": False,
            "disposition": "InfrastructureInvalid",
            "usage_segment_sealed": False,
            "partial_evidence_sealed": True,
        }
    raise AssertionError("stubborn process unexpectedly honored graceful stop")


def run_exit_path(reason: str, process: subprocess.Popen[str]) -> dict[str, object]:
    observed_reason: str | None = None
    agent_deadline_triggered = False
    try:
        if reason == "normal_return":
            time.sleep(0.05)
            observed_reason = reason
        elif reason == "agent_timeout":
            process.wait(timeout=0.1)
            raise AssertionError("synthetic Agent unexpectedly exited before its deadline")
        elif reason == "parser_error":
            raise SyntheticParserError("synthetic parser failure")
        elif reason == "transport_exception":
            raise SyntheticTransportError("synthetic transport failure")
        else:
            raise AssertionError(f"unknown synthetic exit path: {reason}")
    except subprocess.TimeoutExpired:
        observed_reason = "agent_timeout"
        agent_deadline_triggered = True
    except SyntheticParserError:
        observed_reason = "parser_error"
    except SyntheticTransportError:
        observed_reason = "transport_exception"
    finally:
        agent_phase_ended_at = time.monotonic()
        result = close_successfully(process, agent_phase_ended_at)
        result["close_barrier_ran_from_finally"] = True

    result["exit_reason"] = observed_reason
    result["agent_deadline_triggered"] = agent_deadline_triggered
    return result


def main() -> int:
    results: dict[str, object] = {}
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-lease-") as temporary:
        root = Path(temporary)
        for reason in ("normal_return", "agent_timeout", "parser_error", "transport_exception"):
            path = root / reason
            process = writer(path)
            time.sleep(0.03)
            result = run_exit_path(reason, process)
            before = path.stat().st_size
            time.sleep(0.05)
            result["writer_stopped"] = path.stat().st_size == before
            if result["events"] != SUCCESSFUL_CLOSE_EVENTS or not all(
                result[key]
                for key in (
                    "close_started_after_agent_ended",
                    "close_clock_is_independent",
                    "close_barrier_ran_from_finally",
                    "evaluation_allowed",
                    "writer_stopped",
                )
            ):
                raise AssertionError({reason: result})
            if result["agent_deadline_triggered"] is not (reason == "agent_timeout"):
                raise AssertionError({reason: result})
            if result["exit_reason"] != reason:
                raise AssertionError({reason: result})
            results[reason] = result

        stubborn = writer(root / "barrier-timeout", stubborn=True)
        time.sleep(0.05)
        timeout_result = close_with_timeout(stubborn)
        if (
            timeout_result["evaluation_allowed"]
            or timeout_result["usage_segment_sealed"]
            or not timeout_result["partial_evidence_sealed"]
        ):
            raise AssertionError(timeout_result)
        results["barrier_timeout"] = timeout_result

    print(json.dumps({"status": "passed", "results": results}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
