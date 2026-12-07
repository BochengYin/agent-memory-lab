"""Only the finite use protocol changes; source capture and admission stay v2."""
import copy

import pytest

from tests.unit.test_rsi_codex01591_memory import _config
from tools.rsi_memory_study.run_stage import validate_config


def config(variant):
    value = _config()
    value.pop('capture_format')
    value.update(schema='rsi-memory-v1.stage-config/v1', stage='stage2-paths-unit',
                 output='artifacts/rsi-memory-v1/paths-unit', purpose='Finite use protocol unit test')
    value['cells'][0].update(cell_id='target-r1', family='public-unit', repetition=1,
                            arm='matched', memory={
        'variant_id': variant,
        'cards': [{'root': 'artifacts/rsi-memory-v1/source',
                   'relative_path': 'stage1-source/memories/card.json', 'sha256': 'a' * 64}],
        'max_bytes': 6000, 'max_tokens': 2048})
    return value


@pytest.mark.parametrize('variant', ['transferable-lesson-v2', 'transferable-lesson-paths-v1',
                                    'transferable-lesson-parameter-v1'])
def test_runner_admits_only_finite_bank_protocols_with_existing_client(variant):
    value = config(variant)
    before = copy.deepcopy(value)
    validate_config(value)
    assert value == before


@pytest.mark.parametrize('variant', ['unregistered-protocol', 'transferable-lesson-v2.empty',
                                    'transferable-lesson-paths-v1.empty',
                                    'transferable-lesson-parameter-v1.empty'])
def test_runner_rejects_unregistered_and_result_only_protocol_ids(variant):
    with pytest.raises(ValueError, match='finite lesson use protocol'):
        validate_config(config(variant))


@pytest.mark.parametrize('variant', ['transferable-lesson-paths-v1',
                                    'transferable-lesson-parameter-v1'])
def test_new_use_protocol_does_not_create_a_new_capture_format_or_arbitrary_suffix(variant):
    value = config(variant)
    value['capture_format'] = variant
    with pytest.raises(ValueError, match='unknown source capture format'):
        validate_config(value)
    value = config(variant)
    value['cells'][0]['memory']['suffix'] = 'arbitrary instructions'
    with pytest.raises(ValueError, match='bounded transferable lesson bank'):
        validate_config(value)
