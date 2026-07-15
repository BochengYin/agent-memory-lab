"""Credential-free tracer for the host-side hard deadline boundary."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from agent_memory_lab.execution.supervised_process import (  # noqa: E402
    SupervisedProcessDeadlineExceeded,
    run_in_supervised_process,
)


class _SyntheticInterrupt(BaseException):
    pass


def _stubborn_worker(
    pid_path: Path,
    descendant_pid_path: Path,
    interrupt_caught_path: Path,
) -> None:
    def interrupt(signum, frame) -> None:
        del signum, frame
        raise _SyntheticInterrupt

    signal.signal(signal.SIGALRM, interrupt)
    descendant = """
import os
import sys
import time
from pathlib import Path

Path(sys.argv[1]).write_text(str(os.getpid()), encoding="utf-8")
while True:
    time.sleep(60)
"""
    subprocess.Popen(
        (sys.executable, "-c", descendant, str(descendant_pid_path)),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    startup_deadline = time.monotonic() + 1.0
    while not descendant_pid_path.exists():
        if time.monotonic() >= startup_deadline:
            raise RuntimeError("synthetic descendant did not start")
        time.sleep(0.001)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    signal.setitimer(signal.ITIMER_REAL, 0.01, 0.01)
    while True:
        try:
            time.sleep(60)
        except BaseException:
            if not interrupt_caught_path.exists():
                signal.setitimer(signal.ITIMER_REAL, 0)
                interrupt_caught_path.write_text("caught", encoding="utf-8")
                signal.setitimer(signal.ITIMER_REAL, 0.01, 0.01)
            continue


def _base_result() -> dict[str, object]:
    return {
        "deadline_failure": "not_observed",
        "base_exception_caught": False,
        "elapsed_within_override": False,
        "kill_requested": False,
        "process_group_quiescent": False,
        "status": "failed",
        "worker_reaped": False,
    }


def _run_check() -> tuple[dict[str, object], int]:
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-host-deadline-") as temporary:
        pid_path = Path(temporary) / "worker.pid"
        descendant_pid_path = Path(temporary) / "descendant.pid"
        interrupt_caught_path = Path(temporary) / "base-exception-caught"
        started_at = time.monotonic()
        try:
            run_in_supervised_process(
                partial(
                    _stubborn_worker,
                    pid_path,
                    descendant_pid_path,
                    interrupt_caught_path,
                ),
                deadline_monotonic=started_at + 0.5,
                reap_timeout_seconds=1.0,
                phase_label="synthetic provider control loop",
            )
        except SupervisedProcessDeadlineExceeded as error:
            evidence = error.evidence
        else:
            raise AssertionError("stubborn worker unexpectedly returned")

        elapsed_seconds = time.monotonic() - started_at
        worker_pid = int(pid_path.read_text(encoding="utf-8"))
        descendant_pid = int(descendant_pid_path.read_text(encoding="utf-8"))
        disappearance_deadline = time.monotonic() + 1.0
        while (
            _process_exists(worker_pid) or _process_exists(descendant_pid)
        ) and time.monotonic() < disappearance_deadline:
            time.sleep(0.01)
        process_group_quiescent = not _process_can_execute(worker_pid) and not _process_can_execute(
            descendant_pid
        )
        if not (
            elapsed_seconds < 1.5
            and interrupt_caught_path.read_text(encoding="utf-8") == "caught"
            and evidence.worker_pid == worker_pid
            and evidence.kill_requested
            and evidence.worker_reaped
            and evidence.process_group_quiescent
            and evidence.exit_code is not None
            and process_group_quiescent
        ):
            raise AssertionError("host process hard-deadline proof failed")

    return (
        {
            "deadline_failure": "SupervisedProcessDeadlineExceeded",
            "base_exception_caught": True,
            "elapsed_within_override": True,
            "kill_requested": True,
            "process_group_quiescent": True,
            "status": "passed",
            "worker_reaped": True,
        },
        0,
    )


def run_check() -> tuple[dict[str, object], int]:
    try:
        return _run_check()
    except Exception:
        return _base_result(), 1


def main() -> int:
    result, exit_code = run_check()
    print(json.dumps(result, sort_keys=True))
    return exit_code


def _process_exists(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    return True


def _process_can_execute(process_id: int) -> bool:
    if not _process_exists(process_id):
        return False
    completed = subprocess.run(
        ("ps", "-o", "stat=", "-p", str(process_id)),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=1,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        return False
    return not completed.stdout.strip().startswith("Z")


if __name__ == "__main__":
    raise SystemExit(main())
