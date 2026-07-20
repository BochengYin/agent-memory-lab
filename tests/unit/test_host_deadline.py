import signal
import time

import pytest

from agent_memory_lab.execution.host_deadline import (
    HostDeadlineControlError,
    HostDeadlineExpired,
    interrupt_at_host_deadline,
    require_host_deadline_interrupt_support,
)


def test_interrupt_fails_closed_without_replacing_an_alarm_armed_after_preflight() -> None:
    previous_handler = signal.getsignal(signal.SIGALRM)

    def existing_alarm_handler(signum, frame) -> None:
        del signum, frame

    try:
        require_host_deadline_interrupt_support(phase_label="test phase")
        signal.signal(signal.SIGALRM, existing_alarm_handler)
        signal.setitimer(signal.ITIMER_REAL, 60.0)

        with (
            pytest.raises(
                HostDeadlineControlError,
                match="existing process alarm",
            ),
            interrupt_at_host_deadline(
                deadline_monotonic=time.monotonic() + 30.0,
                monotonic_clock=time.monotonic,
                phase_label="test phase",
            ),
        ):
            pass

        delay, interval = signal.getitimer(signal.ITIMER_REAL)
        assert 0.0 < delay <= 60.0
        assert interval == 0.0
        assert signal.getsignal(signal.SIGALRM) is existing_alarm_handler
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous_handler)


def test_interrupt_restores_an_alarm_armed_after_the_final_timer_recheck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous_handler = signal.getsignal(signal.SIGALRM)
    real_signal = signal.signal
    real_setitimer = signal.setitimer
    alarm_injected = False

    def install_handler_then_inject_alarm(
        signum: int,
        handler,
    ):
        nonlocal alarm_injected
        old_handler = real_signal(signum, handler)
        if signum == signal.SIGALRM and not alarm_injected:
            alarm_injected = True
            real_setitimer(signal.ITIMER_REAL, 60.0)
        return old_handler

    monkeypatch.setattr(signal, "signal", install_handler_then_inject_alarm)
    try:
        require_host_deadline_interrupt_support(phase_label="test phase")

        with (
            pytest.raises(
                HostDeadlineControlError,
                match="existing process alarm",
            ),
            interrupt_at_host_deadline(
                deadline_monotonic=time.monotonic() + 30.0,
                monotonic_clock=time.monotonic,
                phase_label="test phase",
            ),
        ):
            pass

        delay, interval = signal.getitimer(signal.ITIMER_REAL)
        assert 0.0 < delay <= 60.0
        assert interval == 0.0
        assert signal.getsignal(signal.SIGALRM) is previous_handler
    finally:
        real_setitimer(signal.ITIMER_REAL, 0.0)
        real_signal(signal.SIGALRM, previous_handler)


@pytest.mark.parametrize("timer_error", [OSError("unavailable"), ValueError("invalid")])
def test_interrupt_translates_a_timer_recheck_failure_without_replacing_the_handler(
    monkeypatch: pytest.MonkeyPatch,
    timer_error: Exception,
) -> None:
    previous_handler = signal.getsignal(signal.SIGALRM)
    real_getitimer = signal.getitimer
    getitimer_calls = 0

    def fail_after_preflight(which: int) -> tuple[float, float]:
        nonlocal getitimer_calls
        getitimer_calls += 1
        if getitimer_calls == 1:
            return real_getitimer(which)
        raise timer_error

    monkeypatch.setattr(signal, "getitimer", fail_after_preflight)
    require_host_deadline_interrupt_support(phase_label="test phase")

    with (
        pytest.raises(
            HostDeadlineControlError,
            match="timer control plane failed",
        ),
        interrupt_at_host_deadline(
            deadline_monotonic=time.monotonic() + 30.0,
            monotonic_clock=time.monotonic,
            phase_label="test phase",
        ),
    ):
        pass

    assert getitimer_calls == 2
    assert signal.getsignal(signal.SIGALRM) is previous_handler


def test_repeated_deadline_interrupts_restore_the_entry_signal_mask() -> None:
    require_host_deadline_interrupt_support(phase_label="test phase")
    entry_mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())

    for _ in range(3):
        with (
            pytest.raises(HostDeadlineExpired),
            interrupt_at_host_deadline(
                deadline_monotonic=time.monotonic() + 0.01,
                monotonic_clock=time.monotonic,
                phase_label="test phase",
            ),
        ):
            time.sleep(1)
        assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == entry_mask
