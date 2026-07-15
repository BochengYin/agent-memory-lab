from __future__ import annotations

import pytest

from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.outcomes import BenchmarkRunDisposition, IncidentActor


def test_clean_verdict_rejects_protocol_fields() -> None:
    with pytest.raises(ValueError, match="Clean"):
        MemoryAuditVerdict(
            benchmark_run_id="run-1",
            status=MemoryAuditStatus.CLEAN,
            actor=IncidentActor.MECHANISM,
            disposition=BenchmarkRunDisposition.SCORED,
            earliest_affected_task_position=1,
            reason="not clean",
        )


def test_protocol_verdict_rejects_excluded_disposition() -> None:
    with pytest.raises(ValueError, match="ProtocolViolation"):
        MemoryAuditVerdict(
            benchmark_run_id="run-1",
            status=MemoryAuditStatus.PROTOCOL_VIOLATION,
            actor=IncidentActor.MECHANISM,
            disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
            earliest_affected_task_position=1,
            reason="protocol failure",
        )
