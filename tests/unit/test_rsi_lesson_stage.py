import copy
import hashlib
import json
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card
from tests.unit.test_memory_probe_memory_v2 import card
from tools.rsi_memory_study import lesson_stage as stage


@pytest.fixture(params=('transferable-lesson-v2', 'transferable-lesson-paths-v1',
                        'transferable-lesson-parameter-v1'))
def frozen(tmp_path, monkeypatch, request):
    root = tmp_path.resolve()
    public = root / 'public'
    spec = public / 'example/public/coding_tasks/rel-2.md'
    spec.parent.mkdir(parents=True)
    spec.write_text('Fix normalize_path with nested paths.')
    monkeypatch.setattr(stage.safe, 'PUBLIC_SCENARIO_ROOT', public)
    lesson = card()
    provenance = {'root': 'artifacts/rsi-memory-v1/source', 'relative_path': 'stage1-source/memories/lesson.json',
                  'sha256': lesson.content_sha256}
    source_root = root / provenance['root']
    source_root.mkdir(parents=True)
    write_transferable_memory_card(source_root, provenance['relative_path'], lesson)
    row = {'cell_id': 'lesson-r1', 'scenario_id': 'example', 'task_id': 'rel-2',
           'memory': {'variant_id': request.param, 'cards': [provenance], 'max_bytes': 6000, 'max_tokens': 3000}}
    admission = {'schema': 'rsi-memory-v1.transferable-bank-admission/v2', 'cards': [{
        'source_memory_sha256': lesson.content_sha256, 'source_memory_file': provenance['relative_path']}]}
    output = root / 'output'; output.mkdir()
    helpers = {name: Path('tools/rsi_memory_study', name).read_bytes()
               for name in ['lesson_stage.py', 'transferable_lessons.py']}
    for name, raw in helpers.items():
        (output / name).write_bytes(raw)
    encode = lambda text: list(range(len(text.split())))
    def freeze():
        return stage.freeze_lesson_cell(output, row, (lesson,), admission, root=root,
                   encode=encode, helper_bytes=helpers, tokenizer_id='test-proxy')
    def require(entry):
        return stage.require_lesson_cell(output, row, entry, admission, root=root,
                   encode=encode, tokenizer_id='test-proxy')
    return root, output, row, spec, freeze, require


def test_selection_round_trip_and_body_is_bound_to_source_and_public_query(frozen):
    _, output, row, _, freeze, require = frozen
    entry = json.loads(json.dumps(freeze()))
    body = require(entry)
    assert 'normalize_path' in body and entry['exposed'] is True
    assert hashlib.sha256(body.encode()).hexdigest() == entry['body_sha256']
    assert entry['selected_memory_ids'] == ['m-1']
    assert entry['mechanism_id'] == row['memory']['variant_id']
    (output / entry['body_path']).write_text(body.replace('normalize_path', 'other'))
    with pytest.raises(ValueError, match='archive changed'):
        require(entry)


def test_zero_overlap_returns_none_not_an_empty_memory_intervention(frozen):
    _, _, _, spec, freeze, require = frozen
    spec.write_text('A completely unrelated display setting.')
    entry = json.loads(json.dumps(freeze()))
    assert entry['exposed'] is False and entry['selected_memory_ids'] == []
    assert require(entry) is None


def test_retrieval_query_tamper_and_original_card_tamper_are_rejected(frozen):
    root, _, row, spec, freeze, require = frozen
    entry = json.loads(json.dumps(freeze()))
    before = spec.read_text(); spec.write_text('Changed normalize_path requirements')
    with pytest.raises(ValueError, match='query changed'):
        require(entry)
    spec.write_text(before)
    source = row['memory']['cards'][0]
    p = root / source['root'] / source['relative_path']
    p.write_bytes(p.read_bytes() + b' ')
    with pytest.raises(ValueError, match='source card changed'):
        require(entry)


def test_invalid_or_duplicate_bank_provenance_is_rejected(frozen):
    _, _, row, _, _, _ = frozen
    for mutate in [lambda m: m['cards'].append(m['cards'][0]),
                   lambda m: m['cards'][0].update(root='../outside'),
                   lambda m: m.update(max_bytes=10000)]:
        memory = copy.deepcopy(row['memory']); mutate(memory)
        with pytest.raises(ValueError):
            stage.validate_lesson_memory(memory)


def test_use_protocol_identity_cannot_be_relabelled_after_freeze(frozen):
    _, _, row, _, freeze, require = frozen
    entry = json.loads(json.dumps(freeze()))
    row['memory']['variant_id'] = ('transferable-lesson-paths-v1'
        if row['memory']['variant_id'] == 'transferable-lesson-v2' else 'transferable-lesson-v2')
    with pytest.raises(ValueError, match='identity or helper changed'):
        require(entry)


@pytest.mark.parametrize('variant', ['arbitrary-protocol', 'transferable-lesson-v2.empty',
                                    'transferable-lesson-paths-v1.empty',
                                    'transferable-lesson-parameter-v1.empty', None])
def test_unknown_or_result_only_variant_is_not_a_selectable_protocol(frozen, variant):
    _, _, row, _, _, _ = frozen
    row['memory']['variant_id'] = variant
    assert not stage.is_lesson_memory(row['memory'])
    with pytest.raises(ValueError):
        stage.validate_lesson_memory(row['memory'])
