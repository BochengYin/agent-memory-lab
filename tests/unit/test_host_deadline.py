import signal
import time

import pytest

from agent_memory_lab.execution.host_deadline import (
    HostDeadlineExpired,
    interrupt_at_host_deadline,
    require_host_deadline_interrupt_support,
)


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
