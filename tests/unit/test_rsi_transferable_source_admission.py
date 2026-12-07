import json
from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card
from tests.unit.test_memory_probe_memory_v2 import card as lesson_card
from tests.unit.test_rsi_source_evidence import source
from tools.rsi_memory_study import source_evidence as evidence


def write(path, value):
    path.write_text(json.dumps(value))


@pytest.fixture
def v2source(source):
    root, cell, work, old, _ = source
    card = replace(lesson_card(), memory_id=old.memory_id, source_task_id=old.source_task_id,
                   source_revision=old.source_revision, source_outcome=old.source_outcome)
    (root / cell['memory_file']).unlink()
    write_transferable_memory_card(root, cell['memory_file'], card)
    write(work / 'memory-state/run-one/memory-probe/capture.json', evidence._capture_payload(card))
    request = json.loads((root / 'request.json').read_bytes())
    request['capture_format'] = 'transferable-lesson-v2'; write(root / 'request.json', request)
    request_sha = evidence.safe._sha(evidence.safe._canonical(request))
    seal = json.loads((root / 'request-seal.json').read_bytes()); seal['request_sha256'] = request_sha
    write(root / 'request-seal.json', seal)
    plan = json.loads((root / cell['stage'] / 'plan.json').read_bytes())
    plan['config']['notes'].update(capture_format='transferable-lesson-v2', request_sha256=request_sha)
    plan['sha256'] = evidence.safe._sha(evidence.safe._canonical(plan['config']))
    write(root / cell['stage'] / 'plan.json', plan)
    telemetry = json.loads((work / 'telemetry.json').read_bytes())
    telemetry['capture_format'] = 'transferable-lesson-v2'; write(work / 'telemetry.json', telemetry)
    return root, cell, work, card


def admit(v2source, target='rel-222'):
    root, cell, _, card = v2source
    return evidence.admit_transferable_source_memory(root, cell['memory_file'], card.content_sha256,
        target_scenario_id=cell['scenario_id'], target_task_id=target,
        arm='matched', declared_edges_path=root / 'discovery.json')


def test_v2_actual_capture_is_required_and_concept_retrieval_is_not_limited_to_old_edge(v2source):
    expected = v2source[3]
    for target in ['rel-222', 'rel-333']:
        card, proof = admit(v2source, target)
        assert card == expected
        assert proof['source_target_passed'] is proof['source_regression_passed'] is True
        assert proof['schema_version'] == 'rsi-memory-v1.transferable-source-admission/v2'
        assert proof['selection_rule'] == 'public_concept_overlap'
        assert proof['declared_edge_id'] == ('fixture-transfer' if target == 'rel-222' else None)
    with pytest.raises(evidence.SourceEvidenceError):
        root, cell, _, card = v2source
        evidence.admit_source_memory(root, cell['memory_file'], card.content_sha256,
            target_scenario_id=cell['scenario_id'], target_task_id='rel-222',
            arm='matched', declared_edges_path=root / 'discovery.json')


@pytest.mark.parametrize('corrupt', ['telemetry_format', 'capture', 'source_failure', 'capture_tree'])
def test_v2_cannot_bypass_source_capture_lifecycle_or_immutable_snapshot(v2source, corrupt):
    root, _, work, _ = v2source
    if corrupt == 'capture':
        p = work / 'memory-state/run-one/memory-probe/capture.json'
        value = json.loads(p.read_bytes()); value['invariant'] = 'Changed after capture.'; write(p, value)
    elif corrupt == 'capture_tree':
        (work / 'private-candidate-snapshots/position-1/capture-after/package/core.py').write_text('changed')
    else:
        p = work / 'telemetry.json'; value = json.loads(p.read_bytes())
        if corrupt == 'telemetry_format':
            value['capture_format'] = 'original-card-v1'
        else:
            value['attempts'][-1]['regression_passed'] = False
        write(p, value)
    with pytest.raises(evidence.SourceEvidenceError):
        admit(v2source)
