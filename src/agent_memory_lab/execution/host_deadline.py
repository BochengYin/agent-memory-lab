"""Main-thread wall-clock interruption for bounded host-side lifecycle work."""

from __future__ import annotations

import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class HostDeadlineExpired(BaseException):
    """A host-side phase reached its wall-clock deadline."""


class HostDeadlineControlError(RuntimeError):
    """The process could not safely own or restore the deadline signal."""


def require_host_deadline_interrupt_support(*, phase_label: str) -> None:
    if not phase_label:
        raise ValueError("phase_label must not be empty")
    if threading.current_thread() is not threading.main_thread():
        raise HostDeadlineControlError(
            f"{phase_label} requires the main thread for deadline enforcement"
        )
    required = (
        "SIGALRM",
        "ITIMER_REAL",
        "getitimer",
        "setitimer",
        "pthread_sigmask",
        "sigpending",
        "sigwait",
    )
    if any(not hasattr(signal, name) for name in required):
        raise HostDeadlineControlError(f"this platform cannot enforce the {phase_label} deadline")
    try:
        delay, interval = signal.getitimer(signal.ITIMER_REAL)
        current_mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    except (OSError, ValueError) as error:
        raise HostDeadlineControlError(
            f"{phase_label} deadline timer control plane failed"
        ) from error
    if delay > 0 or interval > 0:
        raise HostDeadlineControlError(
            f"an existing process alarm prevents {phase_label} deadline enforcement"
        )
    if signal.SIGALRM in current_mask:
        raise HostDeadlineControlError(f"{phase_label} deadline signal is already blocked")


@contextmanager
def interrupt_at_host_deadline(
    *,
    deadline_monotonic: float,
    monotonic_clock: Callable[[], float],
    phase_label: str,
) -> Iterator[None]:
    remaining = deadline_monotonic - monotonic_clock()
    if remaining <= 0:
        raise HostDeadlineExpired(f"{phase_label} deadline expired")
    try:
        previous_handler = signal.getsignal(signal.SIGALRM)
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    except (OSError, ValueError) as error:
        raise HostDeadlineControlError(
            f"{phase_label} deadline signal control plane failed"
        ) from error
    if signal.SIGALRM in previous_mask:
        raise HostDeadlineControlError(f"{phase_label} deadline signal is already blocked")

    def raise_deadline(signum, frame) -> None:
        del signum, frame
        raise HostDeadlineExpired(f"{phase_label} deadline expired")

    try:
        delay, interval = signal.getitimer(signal.ITIMER_REAL)
    except (OSError, ValueError) as error:
        raise HostDeadlineControlError(
            f"{phase_label} deadline timer control plane failed"
        ) from error
    if delay > 0 or interval > 0:
        raise HostDeadlineControlError(
            f"an existing process alarm prevents {phase_label} deadline enforcement"
        )

    handler_installed = False
    timer_armed = False
    try:
        try:
            signal.signal(signal.SIGALRM, raise_deadline)
            handler_installed = True
            displaced_timer = signal.setitimer(signal.ITIMER_REAL, remaining)
            timer_armed = True
            if displaced_timer[0] > 0 or displaced_timer[1] > 0:
                timer_armed = False
                handler_installed = False
                _restore_displaced_deadline_signal(
                    previous_handler=previous_handler,
                    previous_mask=previous_mask,
                    displaced_timer=displaced_timer,
                    phase_label=phase_label,
                )
                raise HostDeadlineControlError(
                    f"an existing process alarm prevents {phase_label} deadline enforcement"
                )
        except (OSError, ValueError) as error:
            raise HostDeadlineControlError(
                f"{phase_label} deadline signal control plane failed"
            ) from error
        yield
    finally:
        if handler_installed or timer_armed:
            _restore_deadline_signal(
                previous_handler=previous_handler,
                previous_mask=previous_mask,
                timer_armed=timer_armed,
                handler_installed=handler_installed,
                phase_label=phase_label,
            )


def _restore_displaced_deadline_signal(
    *,
    previous_handler,
    previous_mask: set[signal.Signals],
    displaced_timer: tuple[float, float],
    phase_label: str,
) -> None:
    cleanup_errors: list[BaseException] = []
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
    except BaseException as error:
        cleanup_errors.append(error)
    try:
        signal.setitimer(signal.ITIMER_REAL, 0)
    except BaseException as error:
        cleanup_errors.append(error)
    try:
        signal.signal(signal.SIGALRM, previous_handler)
    except BaseException as error:
        cleanup_errors.append(error)
    try:
        signal.setitimer(signal.ITIMER_REAL, *displaced_timer)
    except BaseException as error:
        cleanup_errors.append(error)
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
    except BaseException as error:
        cleanup_errors.append(error)
    if not cleanup_errors:
        return
    control_plane_error = next(
        (error for error in cleanup_errors if isinstance(error, (OSError, ValueError))),
        None,
    )
    if control_plane_error is not None:
        raise HostDeadlineControlError(
            f"{phase_label} displaced deadline signal restoration failed"
        ) from control_plane_error
    raise cleanup_errors[0]


def _restore_deadline_signal(
    *,
    previous_handler,
    previous_mask: set[signal.Signals],
    timer_armed: bool,
    handler_installed: bool,
    phase_label: str,
) -> None:
    cleanup_errors: list[BaseException] = []
    signal_blocked_for_cleanup = False
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
        signal_blocked_for_cleanup = True
    except BaseException as error:
        cleanup_errors.append(error)
    if timer_armed:
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
        except BaseException as error:
            cleanup_errors.append(error)
    if signal_blocked_for_cleanup:
        try:
            while signal.SIGALRM in signal.sigpending():
                signal.sigwait({signal.SIGALRM})
        except BaseException as error:
            cleanup_errors.append(error)
    if handler_installed:
        try:
            signal.signal(signal.SIGALRM, previous_handler)
        except BaseException as error:
            cleanup_errors.append(error)
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
    except BaseException as error:
        cleanup_errors.append(error)
    if not cleanup_errors:
        return
    control_plane_error = next(
        (error for error in cleanup_errors if isinstance(error, (OSError, ValueError))),
        None,
    )
    if control_plane_error is not None:
        raise HostDeadlineControlError(
            f"{phase_label} deadline signal cleanup failed"
        ) from control_plane_error
    raise cleanup_errors[0]
