"""Finite generic LOW runtime admission using existing credential-free fixtures."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_review_workflow as w
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingSpec, ProbeTimingDelivery
from tests.unit.test_rsi_claude_lessons import _runtime, _profile, _plan
from tests.unit.test_trusted_container_image_admission import FakeDockerRunner, _admit


def arguments(tmp_path):
    return dict(task=ProbeTask('memory-probe-synthetic-v2', 'numeric-related-v1'), plan=_plan(),
        runtime_profile=_profile(tmp_path, 'claude-sonnet5-low'), agent_runtime=_runtime(tmp_path),
        frozen_image=_admit(tmp_path / 'frozen', FakeDockerRunner()), native_client_id=None,
        source=False, memory=None, memory_text=None, success_capture=False, allow_source_memory=False,
        delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, 'rsi-real-task', None), prompt_suffix=''),
        diagnostic_idle_seconds=800, public_solver_hint=None, goal_control=None)


def wrapper(tmp_path):
    return w.ClaudeReviewWorkflowWrapper(w.workflow_selection(), lambda a: a, receipt_path=tmp_path / 'receipt.json')


def test_generic_low_actual_profile_with_neutral_high_plan_is_the_new_admitted_path(tmp_path):
    args = arguments(tmp_path)
    assert args['plan'].reader_effort == 'high'
    assert {x.name: x.value for x in args['runtime_profile'].model_runtime.model_request_parameters} == w.PARAMETERS
    w.require_workflow_execution(wrapper(tmp_path), **args)
    w.require_workflow_execution(wrapper(tmp_path), **{**args, 'task': ProbeTask('swe-context-sympy-10', 'rel-19484')})


def test_effective_prefix_matches_the_existing_real_trusted_argument_transform(tmp_path):
    import uuid
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy
    from agent_memory_lab.models.agent import AgentProcessRequest
    from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
    from agent_memory_lab.models.learning_runtime import LearningWorkPhase
    profile = _profile(tmp_path, 'claude-sonnet5-low')
    sid = str(uuid.uuid4())
    # Production first inserts the neutral probe tier, then the existing policy
    # maps its one model/effort slot and prepends offline CLI arguments.
    incoming = AgentProcessRequest((w._NATIVE_PREFIX[0], '--effort', 'high',
        *w._NATIVE_PREFIX[1:], sid, '--', 'PUBLIC fixture'), environment=w._NATIVE_ENVIRONMENT)
    actual = apply_pandas_process_policy(incoming, profile, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    assert actual.arguments == (*w.EFFECTIVE_NATIVE_PREFIX, sid, '--', 'PUBLIC fixture')


@pytest.mark.parametrize('damage', ['source', 'memory', 'capture', 'hint', 'goal', 'task', 'idle',
    'client', 'typed_profile', 'medium', 'neutral_low', 'image', 'untyped_wrapper', 'delivery'])
def test_execution_cannot_borrow_693_or_expand_reader_conditions(tmp_path, damage):
    args = arguments(tmp_path); wrap = wrapper(tmp_path)
    if damage == 'source': args['source'] = True
    elif damage == 'memory': args['memory_text'] = 'undeclared optional memory'
    elif damage == 'capture': args['success_capture'] = True
    elif damage == 'hint': args['public_solver_hint'] = 'additional prompt'
    elif damage == 'goal': args['goal_control'] = object()
    elif damage == 'task': args['task'] = ProbeTask('memory-probe-synthetic-v2', 'numeric-unrelated')
    elif damage == 'idle': args['diagnostic_idle_seconds'] = 801
    elif damage == 'client': args['native_client_id'] = 'claude2185-lessons-v1'
    elif damage == 'typed_profile': args['runtime_profile'] = _profile(tmp_path, 'claude-sonnet5-low-lessons-v1')
    elif damage == 'medium': args['runtime_profile'] = _profile(tmp_path, 'claude-sonnet5-medium')
    elif damage == 'neutral_low': args['plan'] = replace(args['plan'], reader_effort='low')
    elif damage == 'image': args['agent_runtime'] = replace(args['agent_runtime'], image=args['frozen_image'])
    elif damage == 'untyped_wrapper': wrap = SimpleNamespace(selection=w.workflow_selection())
    elif damage == 'delivery': args['delivery'] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, 'rsi-real-task', None))
    with pytest.raises(ValueError): w.require_workflow_execution(wrap, **args)
