"""Separately admitted source lessons plus executed public challenges.

The context is a frozen native-input component. Inclusion does not establish
provider user-message contents, model application, or semantic correctness.
"""
import json

from agent_memory_lab.experiment_orchestrator import memory_probe_codex_challenge_workflow as original
from agent_memory_lab.experiment_orchestrator.memory_probe_workflow_lesson_context import (
    WorkflowLessonContext, context_definition,
)

WORKFLOW_ID = "codex-lessons-public-challenges-v1"
RECEIPT_SCHEMA = "rsi-memory-v1.codex-lessons-public-challenges-workflow-receipt/v1"
CLIENT_ID = original.CLIENT_ID
PROFILE_ID = original.PROFILE_ID
IMAGE_ID = original.IMAGE_ID
PARAMETERS = dict(original.PARAMETERS)
GUIDANCE = original.GUIDANCE
BASE_SUFFIX = original.BASE_SUFFIX
IMPLEMENTER_SUFFIX = original.IMPLEMENTER_SUFFIX
HOST_CONTEXT_PREFIX = original.HOST_CONTEXT_PREFIX
HOST_CONTEXT_SUFFIX = original.HOST_CONTEXT_SUFFIX
MAX_HOST_REPORT_BYTES = original.MAX_HOST_REPORT_BYTES
MAX_NATIVE_INPUT_BYTES = original.MAX_NATIVE_INPUT_BYTES
MAX_WORKFLOW_RECEIPT_BYTES = original.MAX_WORKFLOW_RECEIPT_BYTES
AUTHOR_APPLICATION_TEXT = (
    "Judge any source lesson's applicability from the current public contract. If it applies, identify which "
    "combinations, nested forms, or calls through other public callers should preserve its invariant. Include and "
    "execute at least one such composition check where the public contract permits, and explain in the checker "
    "why its independently derived expected behavior follows from that contract. Also verify publicly relevant "
    "default types or assumptions and boundary cases. If a lesson does not apply, explain why from the public "
    "contract. Do not merely repeat a prior patch or match its symptom, invent requirements, or force an "
    "inapplicable lesson to fit. An absent or inapplicable lesson is not evidence of a defect. Preserve the "
    "authoring scope and use only the same shared time and request budget."
)
AUTHOR_APPLICATION_SUFFIX = ("\n\n[Source lesson application: v1]\n" + AUTHOR_APPLICATION_TEXT
                             + "\n[/Source lesson application: v1]")
AUTHOR_SUFFIX = original.AUTHOR_SUFFIX + AUTHOR_APPLICATION_SUFFIX


def baseline_descriptor():
    """Describe the unchanged common B; the assigned frame is separately bound."""
    return original.baseline_descriptor()


def _definition():
    result = original._definition()
    result.update(schema="rsi-memory-v1.codex-lessons-public-challenges-workflow/v1", workflow_id=WORKFLOW_ID,
        author_suffix_sha256=original._sha(AUTHOR_SUFFIX), author_suffix_bytes=len(AUTHOR_SUFFIX.encode()),
        workflow_context_definition=context_definition(),
        workflow_context_composition="B+optional_fixed_source_lesson_frame; same complete prefix for both fresh children",
        workflow_context_delivery_scope="native_argument_inclusion",
        provider_user_message_observation="not_observed", model_application="unknown",
        intervention_scope="source_admitted_context_plus_generic_executable_composition_author_protocol",
        old_arm_and_delivery="NONE; separate workflow context is not legacy memory or gateway injection")
    return result


def workflow_selection():
    return {"workflow_id": WORKFLOW_ID, "sha256": original._canonical(_definition())}


WORKFLOW_SELECTION = workflow_selection()


def workflow_descriptor(selection):
    if type(selection) is not dict or set(selection) != {"workflow_id", "sha256"} or selection != workflow_selection():
        raise ValueError("one exact source-lesson public-challenges workflow required")
    return {**_definition(), "sha256": selection["sha256"]}


def validate_workflow_config(config):
    if "agent_workflow" not in config:
        return
    workflow_descriptor(config["agent_workflow"])
    if type(config.get("workflow_context")) is not dict:
        raise ValueError("source-lesson workflow requires its separately frozen context specification")
    # The tools layer separately freezes/admit-checks the finite source context.
    # Reuse every original NONE/client/budget/task restriction without widening it.
    parent = {k: v for k, v in config.items() if k != "workflow_context"}
    parent["agent_workflow"] = original.workflow_selection()
    original.validate_workflow_config(parent)


def common_base_input(public_input):
    if type(public_input) is not str or not public_input or "\x00" in public_input:
        raise ValueError("original public input must be nonempty UTF-8 text")
    return public_input + BASE_SUFFIX


def _require_context(context):
    if type(context) is not WorkflowLessonContext:
        raise ValueError("exact immutable workflow lesson context required")
    context.__post_init__()
    return context


def compose_baseline(public_input, workflow_context):
    context = _require_context(workflow_context)
    common = common_base_input(public_input)
    if context.public_task_sha256 != original._sha(public_input):
        raise ValueError("workflow source context belongs to another original public input")
    return common + context.frame_text


class CodexLessonsPublicChallengesWorkflowWrapper(original.CodexPublicCheckerChallengesWorkflowWrapper):
    workflow_id = WORKFLOW_ID
    receipt_schema = RECEIPT_SCHEMA

    def __init__(self, selection, diagnostic_wrapper, *, receipt_path, workflow_context):
        self._workflow_context = _require_context(workflow_context)
        self._context_metadata = self._workflow_context.metadata()
        self._context_frame = self._workflow_context.frame_text
        super().__init__(selection, diagnostic_wrapper, receipt_path=receipt_path)

    @property
    def workflow_context(self):
        return self._workflow_context

    @staticmethod
    def describe_selection(selection):
        return workflow_descriptor(selection)

    def require_context(self):
        context = _require_context(self._workflow_context)
        if context.metadata() != self._context_metadata or context.frame_text != self._context_frame:
            raise ValueError("frozen workflow source context changed after binding")
        return context

    def compose_baseline(self, start):
        context = self.require_context()
        self._reject_public_bytes(context.frame_text.encode())
        return compose_baseline(start.initial_input, context)

    def author_suffix(self):
        return AUTHOR_SUFFIX

    def initial_receipt_facts(self, start, baseline):
        context = self.require_context()
        if baseline != compose_baseline(start.initial_input, context):
            raise ValueError("workflow context composition differs from its frozen full input")
        common = common_base_input(start.initial_input)
        return {"common_base_input_sha256": original._sha(common), "common_base_input_bytes": len(common.encode()),
            "workflow_context": json.loads(json.dumps(self._context_metadata, ensure_ascii=False, allow_nan=False))}


def require_workflow_execution(wrapper, *, task, plan, runtime_profile, agent_runtime, frozen_image,
        native_client_id, source, memory, memory_text, success_capture, allow_source_memory,
        delivery, diagnostic_idle_seconds, public_solver_hint, goal_control):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    if type(wrapper) is not CodexLessonsPublicChallengesWorkflowWrapper:
        raise ValueError("exact source-lesson public-challenges wrapper required")
    workflow_descriptor(wrapper.selection)
    wrapper.require_context()
    if (type(task) is not ProbeTask or not original.task_allowed(task.scenario_id, task.coding_task_id)
            or plan.agent_id != "codex" or plan.reader_effort != "medium"
            or native_client_id != CLIENT_ID or not sol61_medium_profile(runtime_profile)
            or runtime_profile.sidecar_program.server_source.count("// aml-codex01591-none-v1\n") != 1
            or {p.name: p.value for p in runtime_profile.model_runtime.model_request_parameters} != PARAMETERS
            or len(runtime_profile.model_runtime.model_request_parameters) != 4
            or type(runtime_profile.attempt_gateway_policy.model.max_provider_requests_per_attempt) is not int
            or runtime_profile.attempt_gateway_policy.model.max_provider_requests_per_attempt != 100
            or type(runtime_profile.attempt_gateway_policy.model.max_concurrent_provider_requests) is not int
            or runtime_profile.attempt_gateway_policy.model.max_concurrent_provider_requests != 4
            or type(agent_runtime.agent) is not CodexCodingAgent
            or type(agent_runtime.image) is not TrustedContainerImageAdmission
            or agent_runtime.image.image_content_id != IMAGE_ID or agent_runtime.image.platform != "linux/arm64"
            or type(frozen_image) is not TrustedContainerImageAdmission or frozen_image.image_content_id == IMAGE_ID
            or public_solver_hint is not None or goal_control is not None
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.evaluation_timeout_seconds,
                plan.source_max_attempts, diagnostic_idle_seconds) != (900, 900, 120, 2, 800)
            or source is not False or memory is not None or memory_text is not None
            or success_capture is not False or allow_source_memory is not False
            or type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START
            or delivery.spec.memory_text is not None or delivery.prompt_suffix != ""):
        raise ValueError("lesson challenges retain the exact MED/NONE image and one shared900 phase")


workflow_phase_projection = original.workflow_phase_projection
