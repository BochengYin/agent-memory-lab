"""Propose delivery-limit experiments from the existing assessed retrieval gate."""

from __future__ import annotations

from collections.abc import Iterable

from .retrieval import RetrievalRequest, retrieve

_UNRESOLVED = frozenset({
    "unassessed", "uncertain", "missing_action_or_evidence", "unverified_quote",
    "cross_repository_code_evidence_required",
})


def _payload(result: dict) -> list[str]:
    return [item["memory_id"] for item in result["selected"]]


def propose_delivery(
    requests: Iterable[tuple[RetrievalRequest, object]], *, current_limit: int = 1
) -> dict:
    """Replay +1/-1 on the same inputs and keep delivery decisions pending paired T."""
    if type(current_limit) is not int or not 1 <= current_limit <= 8:
        raise ValueError("delivery limit must be between 1 and 8")
    cases = tuple(requests)
    baseline = [retrieve(request, assessments, limit=current_limit)
                for request, assessments in cases]
    unresolved_tasks = sum(any(item["status"] in _UNRESOLVED for item in result["audit"])
                           for result in baseline)
    proposals = []
    for candidate_limit in (current_limit + 1, current_limit - 1):
        if not 1 <= candidate_limit <= 8:
            continue
        alternative = [retrieve(request, assessments, limit=candidate_limit)
                       for request, assessments in cases]
        rows = []
        for (request, _), left, right in zip(cases, baseline, alternative, strict=True):
            before, after = _payload(left), _payload(right)
            if before != after:
                rows.append({"repository": request.context.repository,
                             "task_id": request.context.task_id,
                             "request_sha256": request.request_sha256,
                             "baseline": before, "candidate": after})
        if rows:
            status = "ready_for_paired_t"
        elif unresolved_tasks:
            status = "needs_applicability_evidence"
        else:
            status = "no_distinct_payload"
        proposals.append({
            "setting": "delivery_limit", "from": current_limit, "to": candidate_limit,
            "reason": ("Test the additional applicable card without replacing the first card."
                       if candidate_limit > current_limit
                       else "Test whether removing the last card preserves repaired T."),
            "status": status, "changed_tasks": rows, "unresolved_tasks": unresolved_tasks,
        })
    return {"current_limit": current_limit, "retained_limit": current_limit,
            "tasks": len(cases), "proposals": proposals, "paired_t_measured": False}
