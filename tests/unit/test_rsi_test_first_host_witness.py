"""Synthetic host endpoint observations only; no generated checker is executed."""
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution import test_first_host_witness as host
from agent_memory_lab.execution.learning_production_source import ProductionLearningPositionSource
from agent_memory_lab.workspace import WorkspaceManager
from tests.unit.test_rsi_codex_test_first_observed_workflow import _host_workspace


CHECKER = b'# synthetic checker; these unit tests never execute it\n'


def _new(tmp_path, *, clock=lambda: 10.0):
    workspace = _host_workspace(tmp_path / 'workspace')
    witness = host.TestFirstHostWitness(workspace=workspace, clock=clock, frozen_spec=host.test_first_host_witness_spec())
    witness.bind_phase('synthetic-attempt', 910.0)
    return workspace, witness


def _observe(witness, stage):
    return witness.observe(stage, 'synthetic-attempt').as_dict()


def _checker(workspace):
    path = workspace.candidate_source / host.CHECKER_RELATIVE_PATH
    path.write_bytes(CHECKER); path.chmod(0o644)
    return path


def test_three_real_host_endpoints_keep_only_summaries_and_allow_implementation_changes(tmp_path):
    workspace, witness = _new(tmp_path)
    initial = _observe(witness, 'baseline'); path = _checker(workspace)
    authored = _observe(witness, 'after_author')
    (workspace.candidate_source / 'product.py').write_text('VALUE = 2\n')
    final = _observe(witness, 'final')
    assert initial['baseline_checker_absent'] is True and initial['checker_sha256'] is None
    assert authored['author_only_checker_added'] is True and final['final_checker_matches_author'] is True
    assert authored['checker_sha256'] == final['checker_sha256'] == hashlib.sha256(CHECKER).hexdigest()
    assert authored['checker_bytes'] == final['checker_bytes'] == len(CHECKER)
    assert authored['checker_mode'] == final['checker_mode'] == 0o644
    assert authored['entry_count'] == initial['entry_count'] + 1
    assert authored['file_count'] == initial['file_count'] + 1
    assert authored['total_file_bytes'] == initial['total_file_bytes'] + len(CHECKER)
    assert path.read_bytes() == CHECKER
    assert str(workspace.candidate_source) not in str(final) and 'VALUE =' not in str(final)
    assert 'not_frozen' in final['scope'] and 'cooperative_deadline' in final['scope']
    with pytest.raises(host.TestFirstHostWitnessError): _observe(witness, 'final')


@pytest.mark.parametrize('damage', ['modify', 'remove', 'extra', 'root-mode'])
def test_author_may_only_add_checker_in_the_declared_noncache_tree(tmp_path, damage):
    workspace, witness = _new(tmp_path); _observe(witness, 'baseline'); _checker(workspace)
    product = workspace.candidate_source / 'product.py'
    if damage == 'modify': product.write_text('VALUE = 99\n')
    elif damage == 'remove': product.unlink()
    elif damage == 'extra': (workspace.candidate_source / 'extra.py').write_text('extra')
    else: workspace.candidate_source.chmod(0o755 if workspace.candidate_source.stat().st_mode & 0o777 != 0o755 else 0o750)
    with pytest.raises(host.TestFirstHostWitnessError, match='author_changed_more_than_checker'):
        _observe(witness, 'after_author')
    with pytest.raises(host.TestFirstHostWitnessError): _observe(witness, 'final')


@pytest.mark.parametrize('kind', ['regular', 'directory', 'symlink', 'dangling'])
def test_baseline_checker_must_be_absent_and_links_are_never_followed(tmp_path, kind):
    workspace, witness = _new(tmp_path); path = workspace.candidate_source / host.CHECKER_RELATIVE_PATH
    if kind == 'regular': path.write_bytes(CHECKER)
    elif kind == 'directory': path.mkdir()
    else: path.symlink_to(workspace.candidate_source / ('product.py' if kind == 'symlink' else 'missing'))
    with pytest.raises(host.TestFirstHostWitnessError): _observe(witness, 'baseline')


@pytest.mark.parametrize('damage', ['bytes', 'mode', 'remove', 'hardlink'])
def test_final_checker_endpoint_must_match_author_bytes_type_mode_and_single_link(tmp_path, damage):
    workspace, witness = _new(tmp_path); _observe(witness, 'baseline'); path = _checker(workspace)
    _observe(witness, 'after_author')
    if damage == 'bytes': path.write_bytes(CHECKER + b'# changed\n')
    elif damage == 'mode': path.chmod(0o600)
    elif damage == 'remove': path.unlink()
    else: os.link(path, workspace.candidate_source / 'checker-alias')
    with pytest.raises(host.TestFirstHostWitnessError): _observe(witness, 'final')


def test_declared_caches_and_temporary_change_restore_are_explicitly_outside_the_claim(tmp_path):
    workspace, witness = _new(tmp_path); root = workspace.candidate_source
    cache = root / '.pytest_cache'; cache.mkdir(); (cache / 'state').write_text('initial')
    initial = _observe(witness, 'baseline')
    product = root / 'product.py'; original = product.read_bytes()
    product.write_text('temporary change'); product.write_bytes(original)
    (cache / 'state').write_text('cache changed'); (root / '__pycache__').mkdir()
    path = _checker(workspace); authored = _observe(witness, 'after_author')
    path.write_bytes(CHECKER + b'# temporary\n'); path.write_bytes(CHECKER)
    final = _observe(witness, 'final')
    assert authored['entry_count'] == initial['entry_count'] + 1
    assert final['checker_sha256'] == authored['checker_sha256']
    assert 'not_frozen_not_quiescent' in final['scope']  # Endpoints cannot attest runtime immutability.


def test_file_mutation_during_fd_hash_is_rejected_without_leaking_paths(tmp_path, monkeypatch):
    workspace, witness = _new(tmp_path)
    original = os.read; mutated = False
    def changing_read(fd, size):
        nonlocal mutated
        chunk = original(fd, size)
        if chunk and not mutated:
            mutated = True; (workspace.candidate_source / 'product.py').write_text('VALUE = 999\n')
        return chunk
    monkeypatch.setattr(host.os, 'read', changing_read)
    with pytest.raises(host.TestFirstHostWitnessError) as caught: _observe(witness, 'baseline')
    assert str(workspace.candidate_source) not in str(caught.value)
    with pytest.raises(host.TestFirstHostWitnessError): _observe(witness, 'baseline')


def test_checker_bound_clock_identity_order_and_spec_fail_closed(tmp_path):
    workspace, witness = _new(tmp_path); _observe(witness, 'baseline')
    path = _checker(workspace); path.write_bytes(b'x' * (64 * 1024 + 1))
    with pytest.raises(host.TestFirstHostWitnessError, match='file_byte_bound_exceeded'):
        _observe(witness, 'after_author')
    workspace2 = _host_workspace(tmp_path / 'other')
    spec = host.test_first_host_witness_spec(); spec['excluded_directory_names'].append('production')
    with pytest.raises(host.TestFirstHostWitnessError):
        host.TestFirstHostWitness(workspace=workspace2, clock=lambda: 1, frozen_spec=spec)
    expired = host.TestFirstHostWitness(workspace=workspace2, clock=lambda: 910.0, frozen_spec=host.test_first_host_witness_spec())
    with pytest.raises(host.TestFirstHostWitnessError): expired.bind_phase('synthetic-attempt', 910.0)
    _, wrong = _new(tmp_path / 'wrong')
    with pytest.raises(host.TestFirstHostWitnessError): wrong.observe('baseline', 'wrong-attempt')
    with pytest.raises(host.TestFirstHostWitnessError): wrong.bind_phase('synthetic-attempt', 910.0)


def test_source_owner_creates_one_probe_only_capability_before_diagnostic(tmp_path):
    workspace = _host_workspace(tmp_path / 'owner')
    state = SimpleNamespace(_owner=SimpleNamespace(_probe_mode=True), _closed=False,
        _active_diagnostic_operation=None, _last_phase_evidence=None, _test_first_host_witness=None,
        _workspace=workspace, _clock=lambda: 10.0)
    created = ProductionLearningPositionSource.create_test_first_host_witness(state, host.test_first_host_witness_spec())
    assert type(created) is host.TestFirstHostWitness and state._test_first_host_witness is created
    with pytest.raises(Exception): ProductionLearningPositionSource.create_test_first_host_witness(state, host.test_first_host_witness_spec())
    state._test_first_host_witness = None; state._owner._probe_mode = False
    with pytest.raises(Exception): ProductionLearningPositionSource.create_test_first_host_witness(state, host.test_first_host_witness_spec())
