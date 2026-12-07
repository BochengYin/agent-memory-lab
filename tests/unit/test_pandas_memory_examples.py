from dataclasses import replace

from agent_memory_lab.experiment_orchestrator.pandas_memory_examples import extract_examples, example_banks
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import SourceEvidence
from agent_memory_lab.experiment_orchestrator.pandas_accumulation_run import tokens


def source(task='source-one'):
    return SourceEvidence(task, 'a' * 64, 'b' * 64, 'session', ('verified-source',), True, True)


def trees(tmp_path, old, new):
    before, after = tmp_path / 'before', tmp_path / 'after'
    for root, code in ((before, old), (after, new)):
        path = root / 'pandas/core/example.py'
        path.parent.mkdir(parents=True)
        path.write_text(code)
    return before, after


def test_extracts_changed_qualified_method_without_same_name_collision(tmp_path):
    old = 'class A:\n def f(self): return 1\nclass B:\n def f(self): return 9\n'
    a, b = trees(tmp_path, old, old.replace('return 1', 'return 2'))
    cards, skipped = extract_examples(a, b, source(), repo='pandas', revision='revision', token_count=tokens)
    assert len(cards) == 1 and not skipped
    assert 'A.f' in cards[0].symbols and 'B.f' not in cards[0].symbols
    assert 'return 2' in cards[0].correction and 'return 9' not in cards[0].correction


def test_whole_oversized_example_is_skipped_without_truncation(tmp_path):
    a, b = trees(tmp_path, 'def f(): return 0\n', 'def f():\n' + ''.join(f'    variable_{n} = {n}\n' for n in range(300)))
    cards, skipped = extract_examples(a, b, source(), repo='pandas', revision='revision', token_count=tokens)
    assert not cards and len(skipped) == 1


def test_maintenance_quarantines_conflicting_examples_and_deduplicates_exact_code(tmp_path):
    a, b = trees(tmp_path, 'def f(): return 0\n', 'def f(): return 1\n')
    cards, _ = extract_examples(a, b, source(), repo='pandas', revision='revision', token_count=tokens)
    first = cards[0]
    duplicate = replace(first, id='duplicate', sources=(source('source-two'),))
    banks, decisions = example_banks((first,), (duplicate,))
    assert len(banks['append'].entries) == 2 and len(banks['maintained'].entries) == 1
    assert decisions[0]['action'] == 'deduplicate_identical'
    conflict = replace(duplicate, correction=first.correction.replace('return 1', 'return 2'))
    banks, decisions = example_banks((first,), (conflict,))
    assert len(banks['maintained'].entries) == 2
    assert all(e.state == 'disputed' for e in banks['maintained'].entries)
    assert decisions[0]['action'] == 'quarantine'
