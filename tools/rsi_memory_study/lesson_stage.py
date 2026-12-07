"""Sealed v2 bank selection and task-start exposure; no target-private inputs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
from tools.rsi_memory_study.transferable_lessons import (
    LESSON_VARIANT_IDS,
    render_transferable_lessons,
)

VARIANT_ID = 'transferable-lesson-v2'


def is_lesson_memory(memory):
    return isinstance(memory, dict) and memory.get('variant_id') in LESSON_VARIANT_IDS


def validate_lesson_memory(memory):
    if (type(memory) is not dict or set(memory) != {'variant_id', 'cards', 'max_bytes', 'max_tokens'}
            or memory['variant_id'] not in LESSON_VARIANT_IDS or type(memory['cards']) is not list
            or not 1 <= len(memory['cards']) <= 16
            or type(memory['max_bytes']) is not int or not 256 <= memory['max_bytes'] <= 6000
            or type(memory['max_tokens']) is not int or not 16 <= memory['max_tokens'] <= 16384):
        raise ValueError('invalid bounded transferable lesson bank')
    seen = set()
    for card in memory['cards']:
        if type(card) is not dict or set(card) != {'root', 'relative_path', 'sha256'}:
            raise ValueError('lesson cards require exact source provenance')
        root, relative = Path(card['root']), Path(card['relative_path'])
        if (root.is_absolute() or root.parts[:2] != ('artifacts', 'rsi-memory-v1')
                or '..' in root.parts or relative.is_absolute() or '..' in relative.parts
                or 'memories' not in relative.parts or not safe._HASH.fullmatch(card['sha256'])
                or card['sha256'] in seen):
            raise ValueError('unsafe or duplicate lesson source')
        seen.add(card['sha256'])


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n')


def _metadata(rendered):
    value = rendered.to_dict()
    value.pop('body', None)
    return json.loads(json.dumps(value, ensure_ascii=False))


def _render(cards, public_text, row, encode, tokenizer_id):
    spec = row['memory']
    return render_transferable_lessons(tuple(cards), public_text, encode=encode,
        tokenizer_id=tokenizer_id, max_bytes=spec['max_bytes'], max_tokens=spec['max_tokens'],
        variant_id=spec['variant_id'])


def freeze_lesson_cell(output, row, cards, admission, *, root, encode, helper_bytes, tokenizer_id):
    validate_lesson_memory(row['memory'])
    if len(cards) != len(row['memory']['cards']) or len(cards) != len(admission['cards']):
        raise ValueError('bank does not match source admission')
    public_raw = safe._read(safe.PUBLIC_SCENARIO_ROOT,
        f"{row['scenario_id']}/public/coding_tasks/{row['task_id']}.md", safe.MAX_ISSUE_BYTES)
    public_text = public_raw.decode('utf-8')
    rendered = _render(cards, public_text, row, encode, tokenizer_id)
    directory = output / 'memory-renders' / row['cell_id']
    directory.mkdir(parents=True, exist_ok=False)
    files = {}
    for index, (card, spec, proof) in enumerate(zip(cards, row['memory']['cards'], admission['cards'])):
        if (card.content_sha256 != spec['sha256'] or proof['source_memory_sha256'] != spec['sha256']
                or proof['source_memory_file'] != spec['relative_path']):
            raise ValueError('lesson source identity differs')
        raw = safe._read(root / spec['root'], spec['relative_path'], safe.MAX_JSON_BYTES)
        if read_transferable_memory_card(root / spec['root'], spec['relative_path']) != card:
            raise ValueError('lesson card changed after admission')
        name = f'card-{index}.json'
        (directory / name).write_bytes(raw)
        files[name] = _sha(raw)
    (directory / 'public-task.txt').write_bytes(public_raw)
    (directory / 'body.txt').write_text(rendered.body, encoding='utf-8')
    _dump(directory / 'source-admissions.json', admission)
    for name in ('public-task.txt', 'body.txt', 'source-admissions.json'):
        files[name] = _sha((directory / name).read_bytes())
    metadata = _metadata(rendered)
    manifest = {'schema': 'rsi-memory-v1.transferable-lesson-render/v2',
        'cell_id': row['cell_id'], 'scenario_id': row['scenario_id'], 'task_id': row['task_id'],
        'mechanism_id': row['memory']['variant_id'], 'render_config': row['memory'], 'files': files,
        'renderer_helper': 'transferable_lessons.py',
        'renderer_sha256': _sha(helper_bytes['transferable_lessons.py']),
        'stage_helper_sha256': _sha(helper_bytes['lesson_stage.py']),
        'public_task_sha256': _sha(public_raw), 'body_sha256': _sha(rendered.body.encode()),
        'render_metadata': metadata, 'exposed': rendered.exposed,
        'interpretation': 'Development mechanism; design influenced by disclosed sympy target. Not held-out evidence.'}
    _dump(directory / 'manifest.json', manifest)
    prefix = directory.relative_to(output).as_posix() + '/'
    return {'mechanism_id': row['memory']['variant_id'], 'manifest_path': prefix + 'manifest.json',
        'manifest_sha256': _sha((directory / 'manifest.json').read_bytes()),
        'body_path': prefix + 'body.txt', 'body_sha256': manifest['body_sha256'],
        'bank_sha256': metadata['bank_sha256'], 'selected_memory_ids': metadata['selected_memory_ids'],
        'exposed': rendered.exposed}


def require_lesson_cell(output, row, entry, admission, *, root, encode, tokenizer_id):
    validate_lesson_memory(row['memory'])
    prefix = f"memory-renders/{row['cell_id']}/"
    if entry['manifest_path'] != prefix + 'manifest.json' or entry['body_path'] != prefix + 'body.txt':
        raise ValueError('lesson manifest path differs')
    raw = safe._read(output, entry['manifest_path'], safe.MAX_JSON_BYTES)
    if _sha(raw) != entry['manifest_sha256']:
        raise ValueError('lesson manifest changed')
    manifest = json.loads(raw)
    if (manifest['schema'] != 'rsi-memory-v1.transferable-lesson-render/v2'
            or manifest['cell_id'] != row['cell_id'] or manifest['render_config'] != row['memory']
            or manifest['mechanism_id'] != row['memory']['variant_id']
            or entry['mechanism_id'] != row['memory']['variant_id']
            or manifest['renderer_sha256'] != _sha(safe._read(output, 'transferable_lessons.py', safe.MAX_FILE_BYTES))
            or manifest['stage_helper_sha256'] != _sha(safe._read(output, 'lesson_stage.py', safe.MAX_FILE_BYTES))):
        raise ValueError('lesson identity or helper changed')
    for name, digest in manifest['files'].items():
        if '/' in name or name.startswith('.') or _sha(safe._read(output, prefix + name, safe.MAX_JSON_BYTES)) != digest:
            raise ValueError('lesson archive changed')
    if safe._json(output, prefix + 'source-admissions.json') != admission:
        raise ValueError('lesson admissions changed')
    cards = []
    for index, spec in enumerate(row['memory']['cards']):
        original = safe._read(root / spec['root'], spec['relative_path'], safe.MAX_JSON_BYTES)
        if original != safe._read(output, prefix + f'card-{index}.json', safe.MAX_JSON_BYTES):
            raise ValueError('original source card changed')
        card = read_transferable_memory_card(root / spec['root'], spec['relative_path'])
        if card.content_sha256 != spec['sha256']:
            raise ValueError('source content changed')
        cards.append(card)
    public_raw = safe._read(output, prefix + 'public-task.txt', safe.MAX_ISSUE_BYTES)
    if (public_raw != safe._read(safe.PUBLIC_SCENARIO_ROOT,
            f"{row['scenario_id']}/public/coding_tasks/{row['task_id']}.md", safe.MAX_ISSUE_BYTES)
            or _sha(public_raw) != manifest['public_task_sha256']):
        raise ValueError('public retrieval query changed')
    rendered = _render(cards, public_raw.decode('utf-8'), row, encode, tokenizer_id)
    metadata = _metadata(rendered)
    body_raw = safe._read(output, prefix + 'body.txt', 6000)
    if (body_raw != rendered.body.encode() or metadata != manifest['render_metadata']
            or _sha(body_raw) != entry['body_sha256'] or rendered.exposed is not entry['exposed']
            or metadata['bank_sha256'] != entry['bank_sha256']
            or metadata['selected_memory_ids'] != entry['selected_memory_ids']):
        raise ValueError('lesson selection/body no longer matches its seal')
    return rendered.body if rendered.exposed else None
