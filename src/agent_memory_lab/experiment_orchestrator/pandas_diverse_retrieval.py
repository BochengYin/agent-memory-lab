"""R1 keeps R0 eligibility and budget, then round-robins eligible source tasks."""
from dataclasses import asdict, replace
import hashlib

from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import retrieve, render_card, RetrievalResult, _WRAPPER
from agent_memory_lab.experiment_orchestrator.pandas_memory_delivery import FrozenPandasSelection


def freeze_diverse_selection(bank, query, token_count):
    original = retrieve(bank, query, token_count)
    cards = {entry.card.id: entry.card for entry in bank.entries}
    eligible = [d for d in original.decisions if d.reason in ('selected', 'card_limit', 'token_budget')]
    groups = {}
    for decision in sorted(eligible, key=lambda d: (-d.score, d.card_id)):
        # A merged example remains one item, deterministically assigned to its first source.
        source = min(s.source_task for s in cards[decision.card_id].sources)
        groups.setdefault(source, []).append(decision)
    order = sorted(groups, key=lambda s: (-groups[s][0].score, groups[s][0].card_id, s))
    selected, body = [], ''
    while len(selected) < 3 and any(groups.values()):
        for source in order:
            if not groups[source] or len(selected) >= 3:
                continue
            decision = groups[source].pop(0)
            trial = (_WRAPPER if not body else body + '\n\n') + render_card(cards[decision.card_id])
            if token_count(trial) <= 1200:
                selected.append(decision.card_id)
                body = trial
    eligible_ids = {d.card_id for d in eligible}
    decisions = tuple(replace(d, reason='selected' if d.card_id in selected else 'source_diversity_card_limit')
                      if d.card_id in eligible_ids else d for d in original.decisions)
    result = RetrievalResult(query, bank.content_sha256, tuple(selected), decisions, body,
                             hashlib.sha256(body.encode()).hexdigest(), token_count(body))
    return (FrozenPandasSelection(result) if selected else None), asdict(result)
