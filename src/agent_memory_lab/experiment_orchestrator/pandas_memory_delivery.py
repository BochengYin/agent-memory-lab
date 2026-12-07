"""Freeze R0's complete selection as one task-start exposure with bank provenance."""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import (
    BankSnapshot, PublicMemoryQuery, RetrievalResult, TokenCounter, retrieve,
)


@dataclass(frozen=True)
class FrozenPandasSelection:
    result: RetrievalResult

    def __post_init__(self):
        if type(self.result) is not RetrievalResult or not self.result.selected_ids or not self.result.body:
            raise ValueError("an exposed selection must contain at least one complete card")

    @property
    def body(self):
        return self.result.body

    def event(self, *, task_id, event_type, stage):
        return {"schema": "pandas-memory-exposure/v1", "task_id": task_id,
            "memory_ids": list(self.result.selected_ids),
            "bank_sha256": self.result.bank_sha256,
            "content_sha256": self.result.body_sha256,
            "proxy_tokens": self.result.tokens,
            "event_type": event_type, "stage": stage,
            "occurred_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "interpretation": "selected/exposed context; not evidence of use or benefit"}


def freeze_selection(bank: BankSnapshot, query: PublicMemoryQuery, token_count: TokenCounter):
    result = retrieve(bank, query, token_count)
    return (FrozenPandasSelection(result) if result.selected_ids else None), asdict(result)
