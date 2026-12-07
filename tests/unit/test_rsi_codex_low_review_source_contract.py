"""PRIVATE UNEXECUTED supplement: first offline source/AST compatibility check.

Run only after the actual C modules and D helper are applied under root GO.
Reads real module bytes; no synthetic source snippets, native processes, phase
fixtures, report quality flags, providers, or archived-code execution.
"""
from pathlib import Path

from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_low as binding
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_low_review_workflow as flow
from tools.rsi_memory_study import codex_low_review_workflow_report as proof

REPO = Path(__file__).resolve().parents[2]


def test_actual_low_workflow_source_ast_contract_before_any_phase_fixture():
    # This includes actual workflow, binder, policy, Codex gateway, Docker and
    # production lease sources. Do not substitute hand-written constant fixtures.
    raws = {name: (REPO / "src/agent_memory_lab" / name).read_bytes()
            for name in proof.MODULES}
    env, selection, descriptor = proof._frozen(raws)
    assert selection == flow.workflow_selection()
    assert descriptor == flow.workflow_descriptor(selection)
    assert env["BASE_SUFFIX"] == flow.BASE_SUFFIX
    assert env["SDK_PREFIX"] == binding.SDK_PREFIX
    assert env["MAX_WORKFLOW_RECEIPT_BYTES"] == 65536
    assert env["MAX_NATIVE_INPUT_BYTES"] == 120000
    public = "Source contract only: preserve café 中文 and final punctuation."
    for suffix in (flow.IMPLEMENTATION_SUFFIX, flow.REVIEW_SUFFIX):
        full = public + flow.BASE_SUFFIX + suffix
        # Separate SDK argv from the actual gateway/LOW/offline transformed argv.
        assert proof._arguments(env, full, "sdk") == (*binding.SDK_PREFIX, "--", full)
        effective = binding.expected_effective_arguments(full)
        assert proof._arguments(env, full, "effective") == effective
        sdk_observation = flow.codex_low_review_native_argument_observation(
            (*binding.SDK_PREFIX, "--", full), layer="sdk")
        effective_observation = flow.codex_low_review_native_argument_observation(
            effective, layer="effective")
        assert proof._argument_proof(sdk_observation, env, full, "sdk")
        assert proof._argument_proof(effective_observation, env, full, "effective")
        assert sdk_observation["argv_sha256"] != effective_observation["argv_sha256"]
        assert sdk_observation["input_sha256"] == effective_observation["input_sha256"]
