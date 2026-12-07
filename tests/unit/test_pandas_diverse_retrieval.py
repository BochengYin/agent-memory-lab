from dataclasses import replace

from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import (
    SourceEvidence, MemoryCard, StoredCard, BankSnapshot, PublicMemoryQuery,
)
from agent_memory_lab.experiment_orchestrator.pandas_memory_delivery import freeze_selection
from agent_memory_lab.experiment_orchestrator.pandas_diverse_retrieval import freeze_diverse_selection
from agent_memory_lab.experiment_orchestrator.pandas_accumulation_run import tokens


def card(identity, task):
    source = SourceEvidence(task, 'a' * 64, 'b' * 64, 'session', ('verified',), True, True)
    return MemoryCard(identity, 'pandas', 'rev', ('pandas/core/x.py',), ('f',),
                      ('pandas', 'function', 'implementation'), ('Only when f is missing.',), None,
                      'Check dtype handling.', ('Existing behavior.',), ('Unrelated functions.',), (source,))


def query():
    return PublicMemoryQuery('pandas', 'rev', ('pandas/core/x.py',), ('f',), ('function', 'implementation'))


def test_diversity_adds_eligible_new_source_without_changing_single_source_readout():
    old = tuple(StoredCard(card('a' + str(i), 'source-old')) for i in range(3))
    fixed = BankSnapshot('fixed', old)
    _, r0 = freeze_selection(fixed, query(), tokens)
    _, r1 = freeze_diverse_selection(fixed, query(), tokens)
    assert r0['body_sha256'] == r1['body_sha256']
    append = BankSnapshot('append', old + (StoredCard(card('z', 'source-new')),))
    _, r1 = freeze_diverse_selection(append, query(), tokens)
    assert r1['selected_ids'] == ('a0', 'z', 'a1')
    assert r1['tokens'] <= 1200


def test_diversity_never_bypasses_scope_or_disputed_state():
    old = StoredCard(card('a', 'source-old'))
    unrelated = StoredCard(replace(card('z', 'source-new'), paths=('elsewhere.py',), symbols=('other',)))
    disputed = replace(StoredCard(card('y', 'source-new')), state='disputed')
    _, result = freeze_diverse_selection(BankSnapshot('append', (old, unrelated, disputed)), query(), tokens)
    assert result['selected_ids'] == ('a',)
