"""Synthetic native/host receipts only: no checker, CLI, model or Docker run."""
from dataclasses import replace
import hashlib
import json
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.execution import public_checker_challenges as checks
from agent_memory_lab.execution.test_first_host_witness import TestFirstHostWitness as HostWitness, test_first_host_witness_spec as witness_spec
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_challenge_workflow as workflow
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (AgentPhaseRequest, AgentPhaseTerminationReason, AgentProcessResult,
    FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest)
from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, MaterializedCodingTask, RepositoryScenario
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.workspace import WorkspaceManager
from tools.rsi_memory_study.diagnostics import DiagnosticAgent

PUBLIC = 'PUBLIC input café 中文 with a literal host frame: [Host executed public checks: v1].'
CHECKER = b'assert sum([1, 2], start=0) == 4\n'
AUTHOR_CHAT = 'SYNTHETIC_AUTHOR_CHAT_MUST_NOT_BE_FORWARDED'


def sha(raw):
    return hashlib.sha256(raw.encode() if type(raw) is str else raw).hexdigest()


def canonical(value):
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def host_result(request, *, checker=CHECKER, classification=None, tests_unchanged=True, registered_paths=None):
    """Typed fake execution facts, not execution or oracle attestation."""
    manifest, manifest_sha, sources = checks.plan_checker_sources(checker)
    wire = request.as_dict(remaining_seconds=700)
    registered = ({'tests/test_public.py': {'sha256': 'b' * 64, 'bytes': 12, 'mode': 0o644}}
                  if registered_paths is None else registered_paths)
    tests_sha = canonical(registered)
    precommit = {'schema': 'rsi-memory-v1.public-checker-challenge-precommit/v1',
        'request_sha256': canonical(wire), 'variant_manifest': manifest, 'variant_manifest_sha256': manifest_sha,
        'committed_monotonic': 1001.0, 'workspace_before_sha256': 'd' * 64, 'parse_error': None,
        'registered_test_paths_manifest_sha256': tests_sha}
    rows = []
    for ordinal, (ident, source) in enumerate(sources):
        kind = classification if ident == 'original' and classification is not None else ('assertion_failure' if request.stage == 'baseline' else 'pass')
        rows.append({'variant_id': ident, 'source_sha256': sha(source), 'source_bytes': len(source),
            'classification': kind, 'exception_type': 'AssertionError' if kind == 'assertion_failure' else None,
            'system_exit_code': None, 'started_monotonic': 1002.0 + ordinal * 2, 'ended_monotonic': 1003.0 + ordinal * 2, 'timeout_seconds': 5.0,
            'exit_code': 1 if kind == 'assertion_failure' else 0, 'timed_out': False, 'process_reaped': True,
            'streams_drained': True, 'process_group_quiescent': True, 'stdout': 'SYNTHETIC public observation',
            'stderr': '', 'stdout_bytes': 28, 'stderr_bytes': 0, 'stdout_sha256': sha('SYNTHETIC public observation'),
            'stderr_sha256': sha(''), 'stdout_truncated': False, 'stderr_truncated': False, 'sandbox_argv_sha256': 'e' * 64})
    receipt = {'schema': checks.RECEIPT_SCHEMA, 'request': wire, 'request_sha256': canonical(wire),
        'spec_sha256': checks.PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256, 'runner_source_sha256': checks.PUBLIC_CHECKER_RUNNER_SHA256,
        'variant_manifest': manifest, 'variant_manifest_sha256': manifest_sha, 'precommit': precommit, 'results': rows,
        'workspace_before_sha256': 'd' * 64, 'workspace_after_sha256': 'd' * 64, 'workspace_unchanged': True,
        'registered_test_paths_manifest': registered, 'registered_test_paths_manifest_sha256': tests_sha,
        'registered_test_paths_batch_unchanged': True, 'registered_test_paths_unchanged': tests_unchanged,
        'registered_test_paths_scope': 'registered test-path policy only; test/tests directory segments and test_*.py/*_test.py',
        'started_monotonic': 1000.0, 'ended_monotonic': 1004.0 + len(rows) * 2, 'runner_deadline_monotonic': 1700.0,
        'runner_clock_scope': 'container_monotonic; outer process is bounded by the original host lease deadline',
        'host_batch_process_count': 1, 'registered_check_count': len(rows), 'sandbox_child_process_count': len(rows), 'bwrap_path': checks.BWRAP_PATH,
        'bwrap_sha256': checks.BWRAP_SHA256, 'python_path': checks.PYTHON_PATH,
        'sandbox_policy': 'readonly-visible-workspace-no-network-no-home-no-credentials/v1',
        'classification_scope': 'bootstrap-exception-category-not-adversarial-code-or-semantic-attestation',
        'author_runtime_readonly_proven': False, 'mutants_are_oracles': False}
    return checks.PublicCheckerChallengeResult(receipt)


def workspace(directory):
    candidate = directory / 'candidate'; candidate.mkdir(parents=True)
    (candidate / 'product.py').write_text('VALUE = 1\n')
    task = CodingTask('numeric-unrelated', 1, PurePosixPath('public.md'), PUBLIC)
    scenario = RepositoryScenario(1, 'synthetic-public-checks', '1', 'synthetic-source', directory,
        PurePosixPath('repository'), CodeStatePolicy.RESET, (task,), (), EvaluationInvocationPlan.sequential(()))
    manager = WorkspaceManager(scenario=scenario, work_root=directory / 'work')
    materialized = MaterializedCodingTask(task, directory, candidate, directory / 'public.md', ())
    manager._last_materialized = materialized
    manager._record_materialized_identities(materialized)
    return manager, candidate


class RecordingCodex(CodexCodingAgent):
    def __init__(self):
        super().__init__(executable='/usr/local/bin/codex', model='gpt-5.6-sol', externally_sandboxed=True)
        self.starts, self.sessions = [], []

    def start_coding_task_session(self, request):
        self.starts.append(request)
        child = super().start_coding_task_session(request)
        self.sessions.append(child)
        return child


class FakeTransport(AgentProcessTransport):
    def __init__(self, candidate, *, checker=CHECKER, first_kind=None, final_kind=None,
            repeated_thread=False, cap_after=None, mutate_checker=False, fail_host=None, wrong_host_identity=False,
            registered_paths=None):
        self.candidate, self.checker = candidate, checker
        self.first_kind, self.final_kind = first_kind, final_kind
        self.repeated_thread, self.cap_after, self.mutate_checker = repeated_thread, cap_after, mutate_checker
        self.fail_host, self.wrong_host_identity = fail_host, wrong_host_identity
        self.registered_paths = registered_paths
        self.requests, self.host_requests, self.order = [], [], []

    @property
    def model_request_limit_exhausted(self):
        return self.cap_after is not None and len(self.requests) >= self.cap_after

    def execute_agent_process(self, request):
        self.requests.append(request); n = len(self.requests); self.order.append('native' + str(n))
        if n == 1:
            (self.candidate / '.aml-public-contract-checker.py').write_bytes(self.checker)
        else:
            (self.candidate / 'product.py').write_text('VALUE = 2\n')
            if self.mutate_checker:
                (self.candidate / '.aml-public-contract-checker.py').write_text('assert True\n')
        events = [{'type': 'thread.started', 'thread_id': 'fake-thread-' + str(1 if self.repeated_thread else n)},
            {'type': 'turn.started'}, {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': AUTHOR_CHAT}},
            {'type': 'turn.completed'}]
        return AgentProcessResult(0, ''.join(json.dumps(x) + '\n' for x in events), '')

    def execute_public_checker_challenges(self, request):
        self.host_requests.append(request); self.order.append('host-' + request.stage)
        if self.fail_host == request.stage:
            raise RuntimeError('SYNTHETIC host evidence unavailable')
        if self.wrong_host_identity:
            request = replace(request, attempt_id='different-attempt')
        return host_result(request, checker=self.checker,
            classification=self.first_kind if request.stage == 'baseline' else self.final_kind,
            registered_paths=self.registered_paths)


def fixture(directory, **kwargs):
    manager, candidate = workspace(directory / 'host')
    wrapper = workflow.CodexPublicCheckerChallengesWorkflowWrapper(dict(workflow.WORKFLOW_SELECTION),
        lambda agent: DiagnosticAgent(agent, directory / 'diagnostics.json', observe_codex_items=True,
            observe_codex_public_argument=True, observe_public_checker_challenges=True),
        receipt_path=directory / 'workflow.json')
    witness = HostWitness(workspace=manager, clock=lambda: 1000.0, frozen_spec=witness_spec())
    witness.bind_phase('attempt-1', 1900.0); wrapper.bind_host_witness(witness)
    native = RecordingCodex()
    session = wrapper.build(native, lambda role: (_ for _ in ()).throw(AssertionError('legacy composer called'))).start_coding_task_session(
        StartCodingTaskSessionRequest('synthetic-run', 'memory-probe-synthetic-v2', 'numeric-unrelated', 1, PUBLIC))
    return wrapper, native, session, FakeTransport(candidate, **kwargs)


def phase():
    return AgentPhaseRequest('attempt-1', PUBLIC, AttemptPolicy(1, 900))


def test_two_fresh_children_receive_exact_common_base_and_only_host_public_feedback(tmp_path):
    wrapper, native, session, transport = fixture(tmp_path)
    assert len(native.starts) == 1  # Implementer cannot start before the actual host batch.
    base = PUBLIC + workflow.BASE_SUFFIX
    assert native.starts[0].initial_input == base + workflow.AUTHOR_SUFFIX
    result = session.run_agent_phase(phase(), transport)
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert transport.order == ['native1', 'host-baseline', 'native2', 'host-final']
    assert len(native.starts) == len(transport.requests) == 2 and len(transport.host_requests) == 2
    first = host_result(transport.host_requests[0])
    context = workflow.HOST_CONTEXT_PREFIX + first.public_report + workflow.HOST_CONTEXT_SUFFIX
    assert native.starts[1].initial_input == base + workflow.IMPLEMENTER_SUFFIX + context
    assert AUTHOR_CHAT not in native.starts[1].initial_input
    assert transport.requests[0].arguments[-1] == native.starts[0].initial_input
    assert transport.requests[1].arguments[-1] == native.starts[1].initial_input
    final = session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert final.finalized and final.model_usage == 0
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['completed'] is receipt['mechanism_eligible'] is receipt['local_finalization_returned'] is True
    assert receipt['formal_phase_call_count'] == 1 and receipt['author_runtime_read_only_proven'] is False
    assert receipt['oracle_semantic_validity'] == 'unknown'
    assert [s['input_pairing']['child_session_id'] for s in receipt['stages']] == [s.agent_session_id for s in native.sessions]
    assert receipt['baseline_input_sha256'] == sha(base)
    assert receipt['baseline_host_context']['report_sha256'] == sha(first.public_report)
    assert receipt['baseline_host_context']['context_sha256'] == sha(context)
    assert receipt['baseline_host_context']['formal_feedback'] is receipt['baseline_host_context']['oracle'] is False
    assert transport.host_requests[1].expected_manifest_sha256 == first.receipt['variant_manifest_sha256']
    diagnostics = json.loads((tmp_path / 'diagnostics.json').read_bytes())
    assert len(diagnostics['processes']) == len(diagnostics['public_checker_batches']) == 2
    for stage, process in zip(receipt['stages'], diagnostics['processes']):
        p = stage['input_pairing']
        assert p['session_start_input_sha256'] == p['initial_phase_input_sha256'] == process['codex_public_native_argument']['input_sha256']
    assert PUBLIC not in json.dumps(receipt) and native.starts[1].initial_input not in json.dumps(receipt)


@pytest.mark.parametrize('kwargs', [{'first_kind': 'pass'}, {'final_kind': 'assertion_failure'}, {'checker': b'assert 1 == 2\n'}])
def test_mechanical_ineligibility_still_returns_complete_candidate_for_formal_quality(tmp_path, kwargs):
    wrapper, _, session, transport = fixture(tmp_path, **kwargs)
    assert session.run_agent_phase(phase(), transport).termination_reason is AgentPhaseTerminationReason.COMPLETED
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['completed'] is True and receipt['mechanism_eligible'] is False
    assert len(receipt['host_batches']) == 2


@pytest.mark.parametrize('kwargs', [{'repeated_thread': True}, {'cap_after': 1}, {'mutate_checker': True},
    {'fail_host': 'baseline'}, {'wrong_host_identity': True}])
def test_unproven_or_mutated_execution_never_becomes_eligible(tmp_path, kwargs):
    wrapper, _, session, transport = fixture(tmp_path, **kwargs)
    with pytest.raises((CodingAgentError, RuntimeError)):
        session.run_agent_phase(phase(), transport)
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt.get('failed') is True and receipt['completed'] is receipt['mechanism_eligible'] is False


def test_one_phase_no_formal_feedback_and_local_finalization_are_idempotent(tmp_path):
    wrapper, _, session, transport = fixture(tmp_path)
    feedback = PublicFeedback('prior-attempt', 1, False, 1)
    with pytest.raises(CodingAgentError):
        session.run_agent_phase(replace(phase(), input_text=feedback.rendered_text, public_feedback=feedback), transport)
    assert transport.order == []
    session.run_agent_phase(phase(), transport)
    with pytest.raises(CodingAgentError): session.run_agent_phase(phase(), transport)
    first = session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport) is first
    assert wrapper.metadata()['application_status'] == 'completed'


def test_secret_rejector_checks_host_packet_before_forwarding(tmp_path):
    wrapper, native, session, transport = fixture(tmp_path)
    seen = []
    def reject(raw):
        seen.append(raw)
        if b'SYNTHETIC public observation' in raw:
            raise ValueError('synthetic exact secret rejection')
    wrapper.bind_secret_filter(reject)
    with pytest.raises(CodingAgentError): session.run_agent_phase(phase(), transport)
    assert seen and len(native.starts) == 1


def test_finite_descriptor_owns_exact_common_base_and_cannot_be_mutated():
    descriptor = workflow.workflow_descriptor(dict(workflow.WORKFLOW_SELECTION))
    assert descriptor['native_processes'] == descriptor['host_batch_processes'] == 2
    assert descriptor['baseline'] == workflow.baseline_descriptor()
    assert descriptor['baseline']['legacy_experience_frame_count'] == 0
    assert workflow.BASE_SUFFIX == '\n\n' + workflow.GUIDANCE + workflow.CONTRACT_CONTRASTS_POLICY_SUFFIX
    descriptor['baseline']['base_suffix_sha256'] = '0' * 64
    assert workflow.workflow_descriptor(dict(workflow.WORKFLOW_SELECTION))['baseline']['base_suffix_sha256'] == sha(workflow.BASE_SUFFIX)
    for text in (workflow.AUTHOR_SUFFIX, workflow.IMPLEMENTER_SUFFIX):
        assert not any(word in text.lower() for word in ('sympy', 'django', 'rel-19484', 'simplify'))
    assert workflow.workflow_phase_projection(None, attempt_id='a', outer_session_id='s', position_session_id='s')['status'] == 'unavailable_or_invalid'


def test_author_native_input_requires_executed_plain_asserts_not_discovery_or_exit_wrappers(tmp_path):
    _, native, _, transport = fixture(tmp_path)
    author_input = native.starts[0].initial_input
    assert author_input == PUBLIC + workflow.BASE_SUFFIX + workflow.AUTHOR_SUFFIX
    assert "direct plain Python assert statements executed from the script's top level" in author_input
    assert "if assertions are in helper functions, call those helpers from the top level" in author_input
    assert "Do not use unittest.main, pytest.main, sys.exit, raise SystemExit, test discovery or test-runner wrappers" in author_input
    assert "Do not catch or translate assertion failures into exit codes" in author_input
    assert "uncaught AssertionError on the baseline" in author_input
    assert "the same script must finish normally without SystemExit" in author_input
    # This checks actual initial-input construction, not an executed checker or native call.
    assert not transport.requests and not transport.host_requests


def test_author_format_is_versioned_while_common_base_and_implementer_bytes_stay_fixed(monkeypatch):
    assert sha(workflow.BASE_SUFFIX) == 'cec87b9308ebdc21dc148075102c4911c9d1001dca7b5719752069c393f99685'
    assert sha(workflow.IMPLEMENTER_SUFFIX) == '98e8a531fb268f2efe89dffb801b2760d056f099268b00cc354379c6ca1e78fe'
    assert sha(workflow.AUTHOR_SUFFIX) != '0376f001dfcd1b0f1d81727fc52ed5bc691449c6a04c9ca974cfd24929b3a0a2'
    selection = workflow.workflow_selection()
    descriptor = workflow.workflow_descriptor(selection)
    assert descriptor['author_suffix_sha256'] == sha(workflow.AUTHOR_SUFFIX)
    assert descriptor['implementation_suffix_sha256'] == sha(workflow.IMPLEMENTER_SUFFIX)
    assert descriptor['mechanism_eligibility'].startswith('original_baseline_assertion_failure; original_final_pass;')
    assert selection['workflow_id'] == 'codex-public-checker-challenges-v1'
    monkeypatch.setattr(workflow, 'AUTHOR_SUFFIX', workflow.AUTHOR_SUFFIX + ' altered format')
    assert workflow.workflow_selection() != selection
    with pytest.raises(ValueError):
        workflow.workflow_descriptor(selection)


@pytest.mark.parametrize('path_count', [606, 1000])
def test_complete_dual_batch_receipt_preserves_large_registered_test_manifests(tmp_path, path_count):
    registered = {
        f'package/subpackage_{index % 10}/tests/test_public_contract_{index:04d}_preservation_boundary_case.py':
            {'sha256': 'b' * 64, 'bytes': 12, 'mode': 0o644}
        for index in range(path_count)
    }
    wrapper, native, session, transport = fixture(tmp_path, registered_paths=registered)
    result = session.run_agent_phase(phase(), transport)
    final = session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    raw = wrapper.receipt_path.read_bytes()
    metadata = wrapper.metadata()
    receipt = metadata['observed_receipt']
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED and final.finalized
    assert len(native.starts) == len(transport.requests) == len(transport.host_requests) == 2
    assert transport.order == ['native1', 'host-baseline', 'native2', 'host-final']
    assert 262144 < len(raw) <= workflow.MAX_WORKFLOW_RECEIPT_BYTES
    assert metadata['application_status'] == 'completed' and metadata['receipt_sha256'] == sha(raw)
    assert receipt['completed'] is receipt['mechanism_eligible'] is receipt['local_finalization_returned'] is True
    assert len(receipt['host_batches']) == 2
    for batch in receipt['host_batches']:
        assert batch['registered_test_paths_manifest'] == registered
        assert len(batch['registered_test_paths_manifest']) == path_count
        assert batch['registered_test_paths_manifest_sha256'] == canonical(registered)
    assert receipt == json.loads(raw)


def _metadata_only_wrapper(tmp_path):
    return workflow.CodexPublicCheckerChallengesWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'workflow.json')


def _sized_receipt(byte_count):
    facts = {'schema': workflow.RECEIPT_SCHEMA, 'workflow': workflow.workflow_descriptor(workflow.workflow_selection()),
        'completed': True, 'synthetic_padding': ''}
    encode = lambda value: (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + '\n').encode()
    facts['synthetic_padding'] = 'x' * (byte_count - len(encode(facts)))
    assert len(encode(facts)) == byte_count
    return facts, encode(facts)


def test_receipt_exact_cap_is_readable_and_oversized_write_preserves_prior_receipt(tmp_path):
    wrapper = _metadata_only_wrapper(tmp_path)
    descriptor = workflow.workflow_descriptor(workflow.workflow_selection())
    assert type(workflow.MAX_WORKFLOW_RECEIPT_BYTES) is int and workflow.MAX_WORKFLOW_RECEIPT_BYTES == 1048576
    assert descriptor['max_workflow_receipt_bytes'] == 1048576
    assert descriptor['max_native_input_bytes'] == 120000 and descriptor['max_host_report_bytes'] == 65536
    assert (descriptor['diagnostic_seconds'], descriptor['max_requests'], descriptor['max_concurrency']) == (900, 100, 4)
    facts, expected = _sized_receipt(workflow.MAX_WORKFLOW_RECEIPT_BYTES)
    wrapper._record(facts)
    assert wrapper.receipt_path.read_bytes() == expected
    metadata = wrapper.metadata()
    assert metadata['application_status'] == 'completed' and metadata['observed_receipt'] == facts
    oversized = {**facts, 'synthetic_padding': facts['synthetic_padding'] + 'x'}
    with pytest.raises(CodingAgentError):
        wrapper._record(oversized)
    assert oversized['receipt_recording_failed'] is True
    assert wrapper.receipt_path.read_bytes() == expected
    assert not wrapper.receipt_path.with_suffix('.tmp').exists()
    assert wrapper.metadata() == metadata


def test_receipt_reader_rejects_above_cap_even_when_json_and_descriptor_are_valid(tmp_path):
    wrapper = _metadata_only_wrapper(tmp_path)
    _, oversized = _sized_receipt(workflow.MAX_WORKFLOW_RECEIPT_BYTES + 1)
    wrapper.receipt_path.write_bytes(oversized)
    metadata = wrapper.metadata()
    assert metadata['application_status'] == 'invalid_or_unavailable'
    assert 'observed_receipt' not in metadata and 'receipt_sha256' not in metadata


@pytest.mark.parametrize('damage', ['workflow', 'effort', 'budget', 'memory', 'source', 'policy', 'heldout', 'unknown_swe'])
def test_config_gate_remains_finite_and_separate_from_old_native_none(tmp_path, damage):
    config = {'agent_workflow': dict(workflow.WORKFLOW_SELECTION), 'profile_id': workflow.PROFILE_ID,
        'native_client': workflow.CLIENT_ID, 'native_client_solver_lock': {'path': 'fixture-lock.json', 'sha256': 'a' * 64},
        'source_seconds': 900, 'reader_seconds': 900, 'idle_seconds': 800, 'evaluation_seconds': 120, 'source_attempts': 2,
        'cells': [{'role': 'calibration', 'arm': 'none', 'scenario_id': 'memory-probe-synthetic-v2', 'task_id': 'numeric-unrelated'}]}
    workflow.validate_workflow_config(config)
    if damage == 'workflow': config['agent_workflow']['sha256'] = '0' * 64
    elif damage == 'effort': config['profile_id'] = 'codex-sol61-low-cli01591'
    elif damage == 'budget': config['reader_seconds'] = 901
    elif damage == 'memory': config['cells'][0]['memory'] = None
    elif damage == 'source': config['cells'][0]['role'] = 'source'
    elif damage == 'policy': config['agent_policy'] = workflow.CONTRACT_CONTRASTS_POLICY_SELECTION
    elif damage == 'heldout': config['cells'][0]['scenario_id'] = 'swe-context-django-16'
    else: config['cells'][0]['scenario_id'] = 'swe-context-other-1'
    with pytest.raises(ValueError): workflow.validate_workflow_config(config)


def projected_phase():
    """Typed synthetic evidence, not a host/gateway execution qualification."""
    from tests.unit.test_authoritative_gateway_evidence import _evidence, _policy, _policy_evidence, _model_runtime_observation_payload
    from agent_memory_lab.models.execution import (AgentPhaseEvidence, AgentPhaseExitReason, AgentPhaseUsageEvidence,
        AttemptGrantState, AgentProcessTranscriptEntry, AgentProcessOutputEvidence, AgentProcessStreamCaptureEvidence)
    policy = _policy()
    policy = replace(policy, model=replace(policy.model, max_provider_requests_per_attempt=100, max_concurrent_provider_requests=4))
    pe = _policy_evidence(policy, model_request_count=2)
    observation = _model_runtime_observation_payload(inference_request_count=2)
    dump = lambda v: json.dumps(v, ensure_ascii=True, sort_keys=True, separators=(',', ':'))
    close = replace(_evidence(), attempt_id='attempt-1', grant_id='attempt-1:grant', coding_task_id='numeric-unrelated',
        attempt_gateway_policy_content_sha256=policy.canonical_sha256,
        attempt_gateway_policy_canonical_json=policy.canonical_bytes.decode(), gateway_policy_evidence_content_sha256=sha(pe.canonical_bytes(policy=policy)),
        gateway_policy_evidence_canonical_json=pe.canonical_bytes(policy=policy).decode(), model_request_count=2,
        model_runtime_observation_canonical_json=dump(observation), model_runtime_observation_content_sha256=sha(dump(observation)))
    empty = AgentProcessStreamCaptureEvidence(0, 0, sha(''), False)
    output = AgentProcessOutputEvidence(4096, empty, empty, False, False, True, True, True)
    requests = [checks.PublicCheckerChallengeRequest('synthetic-run', 'attempt-1', 'baseline', sha(CHECKER)),
        checks.PublicCheckerChallengeRequest('synthetic-run', 'attempt-1', 'final', sha(CHECKER), expected_manifest_sha256=checks.plan_checker_sources(CHECKER)[1])]
    argv = [(*workflow._NATIVE_PREFIX, '--', 'author'), checks.build_public_checker_process_arguments(requests[0], remaining_seconds=890),
        (*workflow._NATIVE_PREFIX, '--', 'implementer'), checks.build_public_checker_process_arguments(requests[1], remaining_seconds=870)]
    entries = tuple(AgentProcessTranscriptEntry(i + 1, args, PurePosixPath('.'), 1000 + 10 * i, 1005 + 10 * i,
        0, '', '', output) for i, args in enumerate(argv))
    return AgentPhaseEvidence(attempt_id='attempt-1', grant_id='attempt-1:grant', evidence_segment_id='phase-segment',
        grant_state=AttemptGrantState.REVOKED, evidence_segment_sealed=True, environment_quiescent=True, active_request_count_at_seal=0,
        exit_reason=AgentPhaseExitReason.NORMAL, resolved_agent_phase_timeout_seconds=900, resolved_agent_phase_close_timeout_seconds=120,
        agent_started_monotonic=1000, agent_deadline_monotonic=1900, agent_ended_monotonic=1040,
        close_started_monotonic=1040, close_deadline_monotonic=1160, close_ended_monotonic=1041,
        process_transcript=entries, model_usage=AgentPhaseUsageEvidence(model_request_count=2, usage_observed=True), authoritative_gateway_close=close)


def test_phase_projection_keeps_actual_native_and_host_global_ordinals_and_hashes():
    phase = projected_phase()
    row = workflow.workflow_phase_projection(phase, attempt_id='attempt-1', outer_session_id='outer', position_session_id='outer', coding_task_id='numeric-unrelated')
    assert row['status'] == 'observed' and row['native_processes'] == row['host_batch_processes'] == 2
    assert [r['sequence_number'] for r in row['transcripts']] == [1, 2, 3, 4]
    assert [r['process_kind'] for r in row['transcripts']] == ['native', 'host_public_checker', 'native', 'host_public_checker']
    assert row['transcripts'][0]['input_sha256'] == sha('author')
    assert row['transcripts'][1]['host_request_sha256'] == sha(phase.process_transcript[1].arguments[-1])
    assert row['transcripts'][3]['stdout_sha256'] == sha('')


@pytest.mark.parametrize('damage', ['missing_host', 'wrong_order', 'host_stage', 'host_attempt', 'overlap', 'deadline_reset', 'host_argv', 'native_argv'])
def test_phase_projection_rejects_false_two_native_only_or_unbound_host_execution(damage):
    phase = projected_phase()
    rows = list(phase.process_transcript)
    if damage == 'missing_host': rows = [rows[0], rows[2]]
    elif damage == 'wrong_order': rows[1], rows[2] = rows[2], rows[1]
    elif damage in ('host_stage', 'host_attempt'):
        request = checks.PublicCheckerChallengeRequest('synthetic-run', 'another-attempt' if damage == 'host_attempt' else 'attempt-1',
            'final' if damage == 'host_stage' else 'baseline', sha(CHECKER),
            expected_manifest_sha256=checks.plan_checker_sources(CHECKER)[1] if damage == 'host_stage' else None)
        rows[1] = replace(rows[1], arguments=checks.build_public_checker_process_arguments(request, remaining_seconds=890))
    elif damage == 'overlap': rows[1] = replace(rows[1], started_monotonic=1002)
    elif damage == 'deadline_reset': phase = replace(phase, agent_deadline_monotonic=2800, resolved_agent_phase_timeout_seconds=1800)
    elif damage == 'host_argv': rows[1] = replace(rows[1], arguments=('/usr/bin/python3', '-c', 'fake'))
    else: rows[0] = replace(rows[0], arguments=('/usr/bin/true', '--', 'author'))
    if damage != 'deadline_reset':
        # wrong_order intentionally violates the transcript's ordinal contract;
        # construct the dataclass only with valid sequence order but wrong kinds.
        if damage in ('wrong_order', 'missing_host'): rows = [replace(x, sequence_number=i + 1) for i, x in enumerate(rows)]
        phase = replace(phase, process_transcript=tuple(rows))
    assert workflow.workflow_phase_projection(phase, attempt_id='attempt-1', outer_session_id='outer', position_session_id='outer', coding_task_id='numeric-unrelated')['status'] == 'unavailable_or_invalid'
