from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.provider_hook_live_evidence import (
    PROJECT_OAUTH_PROVIDER_LIFECYCLE_EVIDENCE_SCHEMA_VERSION,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
)
from agent_memory_lab.model_gateway import PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
from tools.feasibility_checks.container_execution_hook_init_only import (
    live_runner_contract,
    offline_contract,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
OFFLINE_CHECK = (
    REPOSITORY_ROOT
    / "tools/feasibility_checks/container_execution_hook_init_only/offline_contract.py"
)

EXPECTED_HOOKS = [
    {
        "handler_content_sha256": (
            "4f339551703b4cf812a14a0aeb0be87ff1a83e41f3b61595bb0e0b908504a605"
        ),
        "handler_input_fields": [],
        "handler_path": "self-improvement-loop-hooks/pre-flight.sh",
        "hook_id": "self-improvement-pre-flight",
        "context_output": "plain_stdout",
        "native_event": "SessionStart",
        "native_matcher": None,
        "timeout_seconds": 5,
    },
    {
        "handler_content_sha256": (
            "a3851f4db5df500b93dbdc444ca17efb650831edd1693197b12fff8f22279133"
        ),
        "handler_input_fields": [],
        "handler_path": "self-improvement-loop-hooks/activator.sh",
        "hook_id": "self-improvement-activator",
        "context_output": "plain_stdout",
        "native_event": "UserPromptSubmit",
        "native_matcher": None,
        "timeout_seconds": 5,
    },
    {
        "handler_content_sha256": (
            "e5a7b7394dd6a73b17165d6abd5183eb02a3fdf66ced0f3980365625db8cf866"
        ),
        "handler_input_fields": ["tool_name", "tool_response"],
        "handler_path": "self-improvement-loop-hooks/error-detector.sh",
        "hook_id": "self-improvement-error-detector",
        "context_output": "hookSpecificOutput.additionalContext",
        "native_event": "PostToolUse",
        "native_matcher": "Bash",
        "timeout_seconds": 5,
    },
]


def _expected_hooks(provider_id: str) -> list[dict[str, object]]:
    dispatch_policy = {
        "cadence_effect_evidence": None,
        "deduplication_policy": "same_dispatch_id_transport_retry_only",
        "effect_policy": "context_only_read_only",
        "formal_admission_ready": False,
        "identity_source": "harness_dispatch_id",
        "provider_exactly_once_claimed": False,
    }
    return [
        {
            **hook,
            "dispatch_policy": dispatch_policy,
            "relay_command": [
                "/opt/agent-memory-lab/bin/hook-dispatch-relay",
                "--provider-id",
                provider_id,
                "--contribution-id",
                "self-improvement-loop-hooks",
                "--hook-id",
                hook["hook_id"],
            ],
        }
        for hook in EXPECTED_HOOKS
    ]


def test_offline_contract_pins_production_renderers_and_transformed_handlers() -> None:
    result = offline_contract.run_check()

    assert result == {
        "schema_version": "agent-memory-lab.provider-native-hook-offline/v2",
        "status": "passed",
        "gate": "none",
        "expected": {
            "claude_cli": "2.1.185",
            "codex_cli": "0.144.1",
            "mechanism_id": "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
            "scope": "credential_free_offline_contract",
        },
        "resolved": {
            "claude": {
                "config_path": ".claude/settings.json",
                "configuration_sha256": (
                    "721b67034fc32fdc57bb421b8c9260eca1a28e5ac830bf856f4b37fd4533dac1"
                ),
                "hooks": _expected_hooks("claude-code"),
                "native_hook_contract_version": "claude-code-2.1.185-hooks",
                "relay_entrypoint": "/opt/agent-memory-lab/bin/hook-dispatch-relay",
                "required_feature_flags": [],
                "supported_provider_events": [
                    "SessionStart",
                    "UserPromptSubmit",
                    "PreToolUse",
                    "PostToolUse",
                    "Stop",
                    "SessionEnd",
                ],
                "unsupported_provider_events": [],
            },
            "codex": {
                "config_path": ".codex/hooks.json",
                "configuration_sha256": (
                    "02d971fbbb39e4ca3b2a9097bd5d4e24b88d08f018b718c9b6b0b5290a7558cb"
                ),
                "hooks": _expected_hooks("codex"),
                "native_hook_contract_version": "codex-cli-0.144.1-hooks",
                "relay_entrypoint": "/opt/agent-memory-lab/bin/hook-dispatch-relay",
                "required_feature_flags": ["features.hooks"],
                "supported_provider_events": [
                    "SessionStart",
                    "UserPromptSubmit",
                    "PreToolUse",
                    "PostToolUse",
                    "Stop",
                ],
                "trust_surface": {
                    "bypass_flag_allowed": False,
                    "headless_approval_command_supported": False,
                    "project_config_requires_project_trust": True,
                    "unmanaged_handler_requires_exact_trusted_hash": True,
                },
                "unsupported_provider_events": ["SessionEnd"],
            },
        },
        "checks": {
            "activator_context_exact": True,
            "candidate_visible_ledger_rejected": True,
            "configuration_hashes_exact": True,
            "dispatch_policy_exact": True,
            "error_detector_context_exact": True,
            "error_detector_non_error_silent": True,
            "handler_hashes_exact": True,
            "identical_payload_dispatches_not_merged": True,
            "ledger_claim_precedes_each_completion": True,
            "native_event_matcher_mapping_exact": True,
            "pre_flight_context_exact": True,
            "replayed_handler_io_deterministic": True,
            "replayed_handler_state_unchanged": True,
            "same_dispatch_transport_retry_replayed": True,
            "supported_event_surface_exact": True,
            "unsupported_event_surface_rejected": True,
        },
        "requires_live_session": {
            "claude_cli_resume_cadence": True,
            "claude_long_lived_process_cadence": True,
            "claude_native_context_injection_effect": True,
            "claude_stop_block_effect": True,
            "codex_cli_resume_cadence": True,
            "codex_exact_hook_hash_trust_activation": True,
            "codex_long_lived_process_cadence": True,
            "codex_native_context_injection_effect": True,
            "codex_project_trust_activation": True,
            "codex_stop_block_effect": True,
            "provider_cadence_and_repeated_dispatch_effect_evidence": True,
        },
        "relay_profile": {
            "content_sha256": ("3f55cf987d62106bf157a16c111aaec14dd308c4b42adfb0047eaf7a3b657d5b"),
            "implementation_id": "agent-memory-lab-hook-dispatch-relay",
            "implementation_version": "1",
            "model_access": "none",
            "network_mode": "none",
        },
    }


def test_offline_contract_cli_emits_only_the_fixed_sanitized_result() -> None:
    completed = subprocess.run(
        [sys.executable, str(OFFLINE_CHECK)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        cwd=REPOSITORY_ROOT,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
    )

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert json.loads(completed.stdout) == offline_contract.run_check()
    assert "fatal: synthetic failure" not in completed.stdout
    assert "synthetic-command" not in completed.stdout
    assert "<error-detected>" not in completed.stdout


def test_live_runner_contract_is_exact_pure_and_requires_fresh_authorization() -> None:
    contract = live_runner_contract.build_contract()

    assert contract["schema_version"] == "agent-memory-lab.provider-native-hook-live-runner/v12"
    assert contract["authorization"] == {
        "formal_benchmark_run": False,
        "fresh_model_call_authorization_required": True,
        "host_credential_path_accepted": False,
        "isolated_provider_session_required": True,
    }
    assert contract["live_entrypoint"] == {
        "exact_argument_order": [
            ("--acknowledge-real-claude-and-codex-native-hooks-and-" "up-to-sixteen-model-turns"),
            "--project-oauth-helper-executable",
            "<absolute_path>",
            "--project-oauth-helper-content-sha256",
            "<lowercase_sha256>",
            "--project-oauth-lock-root",
            "<absolute_path>",
        ],
        "source_runtime_profile_contract_id": (PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID),
        "ambient_environment_configuration_allowed": False,
        "default_host_path_allowed": False,
        "implicit_enrollment_allowed": False,
        "user_interaction_allowed": False,
    }
    assert contract["pins"] == {
        "claude_cli": "2.1.185",
        "codex_cli": "0.144.1",
        "codex_declared_gateway_invocation_profile_sha256": (
            "98c6609aeebfc2fc7c0011f07c38b342365c72c38b7b9121ef5f2dea6f3a90af"
        ),
        "codex_workspace_write_seccomp_contract_id": ("codex-workspace-write-minimal-seccomp-v1"),
        "codex_workspace_write_seccomp_profile_content_sha256": (
            "fd92c7b02d40c3a0d813df4ec69e4142cd411692050377f052ce84192a830b50"
        ),
        "provider_process_control_content_sha256": (
            "d25dc29eebf0e9118892fbd2691df3350444714c6f590c141d29131358a09d1f"
        ),
        "provider_process_control_contract_id": (
            "agent-memory-lab-linux-provider-process-control-v1"
        ),
        "provider_process_control_invocation": {
            "contract_id": ("agent-memory-lab-linux-provider-process-control-invocation-v1"),
            "interpreter": "/usr/local/bin/python",
            "interpreter_flags": ["-I", "-c"],
            "modes": {
                "observe_count": "observe-count",
                "stop_count": "stop-count",
                "stop_silent": "stop-silent",
            },
            "script_sha256": ("d25dc29eebf0e9118892fbd2691df3350444714c6f590c141d29131358a09d1f"),
        },
        "provider_process_control_invocation_contract_id": (
            "agent-memory-lab-linux-provider-process-control-invocation-v1"
        ),
        "provider_process_control_invocation_sha256": (
            "c873ac29b734d8f4d76e1e799b2779981886ce9ef4f0eb4167bed5f7f6d96afb"
        ),
        "production_gateway_sidecar_source_sha256": (
            PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
        ),
    }
    assert contract["safety"]["network_mode"] == "declared_provider_gateways_only"
    assert contract["safety"]["ambient_provider_credential_source_read"] is False
    assert contract["safety"]["project_credential_source_read"] is True
    assert contract["safety"]["host_credential_source_mounted"] is False
    assert contract["safety"]["project_credential_source_persisted"] is True
    assert contract["safety"]["raw_credential_values_persisted_in_run_artifacts"] is False
    assert contract["safety"]["raw_provider_output_persisted"] is False
    assert contract["safety"]["dangerously_bypass_hook_trust"] is False
    assert contract["safety"]["host_mounts"] == []
    assert contract["safety"]["hook_handler_network_mode"] == "none"
    assert contract["safety"]["hook_handler_model_access"] == "none"
    assert contract["safety"]["maximum_model_turns_per_strategy"] == 5
    assert contract["safety"]["maximum_model_turns_per_run"] == 16
    source_lifecycle = contract["project_oauth_source_lifecycle"]
    assert source_lifecycle["schema_version"] == (
        PROJECT_OAUTH_PROVIDER_LIFECYCLE_EVIDENCE_SCHEMA_VERSION
    )
    assert source_lifecycle["source_runtime_profile"] == {
        "contract_id": PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
        "content_sha256": "bind_exact_runtime_configuration",
        "runtime_lock_cross_check_required": True,
    }
    assert source_lifecycle["ordered_states"] == [
        "READY_preflight",
        "IN_USE_initial_writeback",
        "IN_USE_cli_resume_writeback",
        "IN_USE_long_lived_process_writeback",
        "READY_release",
    ]
    assert source_lifecycle["coding_task_id_by_provider"] == {
        "claude": "h2-claude-hook-probe",
        "codex": "h2-codex-hook-probe",
    }
    assert source_lifecycle["materialization_profile_by_provider"] == {
        provider: {
            "contract_id": profile.profile_contract_id,
            "content_sha256": profile.profile_content_sha256,
        }
        for provider, profile in (
            (
                "claude",
                build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE),
            ),
            (
                "codex",
                build_project_oauth_materialization_profile(AgentProvider.CODEX),
            ),
        )
    }
    assert source_lifecycle["attempt_writebacks"] == {
        "exact_strategy_order": ["cli_resume", "long_lived_process"],
        "attempt_id_template": ("h2-{provider}-{implementation_strategy}-attempt"),
        "registered_value_count_positive": True,
        "after_agent_process_stop": True,
        "before_agent_phase_seal": True,
        "durable_commit_required": True,
    }
    assert source_lifecycle["release"] == {
        "materialization_destruction_proven": True,
        "rotation_writeback_completed": True,
        "state": "READY",
    }
    assert source_lifecycle["provider_cadence_digest_binds_source_commitment"] is True
    assert contract["offline_contract_inputs"] == {
        "configuration_sha256": {
            "claude": "721b67034fc32fdc57bb421b8c9260eca1a28e5ac830bf856f4b37fd4533dac1",
            "codex": "02d971fbbb39e4ca3b2a9097bd5d4e24b88d08f018b718c9b6b0b5290a7558cb",
        },
        "handler_sha256": {
            "self-improvement-activator": (
                "a3851f4db5df500b93dbdc444ca17efb650831edd1693197b12fff8f22279133"
            ),
            "self-improvement-error-detector": (
                "e5a7b7394dd6a73b17165d6abd5183eb02a3fdf66ced0f3980365625db8cf866"
            ),
            "self-improvement-pre-flight": (
                "4f339551703b4cf812a14a0aeb0be87ff1a83e41f3b61595bb0e0b908504a605"
            ),
        },
        "relay_profile": {
            "content_sha256": ("3f55cf987d62106bf157a16c111aaec14dd308c4b42adfb0047eaf7a3b657d5b"),
            "implementation_id": "agent-memory-lab-hook-dispatch-relay",
            "implementation_version": "1",
        },
        "schema_version": "agent-memory-lab.provider-native-hook-offline/v2",
    }
    assert contract["probe_assets"] == {
        "configuration_sha256": {
            "claude": ("b9b29ea8f94abc9792ce2770ae435464aef6b3c56e945c07ba36f84bd13af956"),
            "codex": ("2ec2b50b517136d7ab5d2b02fa36beb2ee54784e03c2dba3428c4c71eb8c832d"),
        },
        "contribution_id": "agent-memory-lab-context-stop-probe",
        "handler_relative_path": ("agent-memory-lab-feasibility-hooks/hook_probe.py"),
        "handler_sha256": ("b85f26c1c7cc443db0b3a37c90a4dc3e9c0c7e675d34bae3e658daf86f27c208"),
        "single_executable_required": True,
        "registrations_by_provider": {
            "claude": [
                {
                    "hook_id": "synthetic-session-start-context",
                    "native_event": "SessionStart",
                    "native_matcher": None,
                },
                {
                    "hook_id": "synthetic-user-prompt-context",
                    "native_event": "UserPromptSubmit",
                    "native_matcher": None,
                },
                {
                    "hook_id": "synthetic-post-tool-context",
                    "native_event": "PostToolUse",
                    "native_matcher": "Bash",
                },
                {
                    "hook_id": "synthetic-stop-block-once",
                    "native_event": "Stop",
                    "native_matcher": None,
                },
                {
                    "hook_id": "synthetic-session-end-cadence",
                    "native_event": "SessionEnd",
                    "native_matcher": None,
                },
            ],
            "codex": [
                {
                    "hook_id": "synthetic-session-start-context",
                    "native_event": "SessionStart",
                    "native_matcher": None,
                },
                {
                    "hook_id": "synthetic-user-prompt-context",
                    "native_event": "UserPromptSubmit",
                    "native_matcher": None,
                },
                {
                    "hook_id": "synthetic-post-tool-context",
                    "native_event": "PostToolUse",
                    "native_matcher": "Bash",
                },
                {
                    "hook_id": "synthetic-stop-block-once",
                    "native_event": "Stop",
                    "native_matcher": None,
                },
            ],
        },
        "context_effect_events": [
            "SessionStart",
            "UserPromptSubmit",
            "PostToolUse",
            "Stop",
        ],
        "cadence_only_events": ["SessionEnd"],
        "private_context_nonce": {
            "path": "/run/agent-memory-lab/hook-dispatch/context-nonce",
            "file_content": "exact-base-nonce-plus-lf",
            "file_mode": "0600",
            "owner": "root:root",
            "creation": ["O_EXCL", "O_NOFOLLOW"],
            "durability": ["file_fsync", "parent_fsync"],
            "visibility": "sidecar-private-tmpfs-only",
            "topology_check_schema": (
                "agent-memory-lab.provider-native-hook-private-state-mount/v1"
            ),
            "destruction": ["unlink", "parent_fsync", "lstat_absence"],
        },
        "private_stop_state": {
            "path": "/run/agent-memory-lab/hook-dispatch/stop-probe-fired",
            "scope": "one-strategy-only",
            "before_each_strategy": ["reset_if_present", "parent_fsync", "lstat_absence"],
            "after_each_strategy": ["unlink_if_present", "parent_fsync", "lstat_absence"],
        },
    }
    assert tuple(contract["scenarios"]) == (
        "cli_resume_cadence",
        "long_lived_process_cadence",
        "context_injection",
        "stop_block",
        "dispatch_identity_fallback",
    )
    assert contract["scenarios"]["cli_resume_cadence"]["exact_event_order_by_provider"] == {
        "claude": [
            "SessionStart",
            "UserPromptSubmit",
            "PostToolUse",
            "Stop",
            "Stop",
            "SessionEnd",
            "SessionStart",
            "UserPromptSubmit",
            "PostToolUse",
            "Stop",
            "SessionEnd",
        ],
            "codex": [
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
                "Stop",
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
            ],
    }
    assert contract["scenarios"]["long_lived_process_cadence"][
        "exact_event_order_by_provider"
    ] == {
        "claude": [
            "SessionStart",
            "UserPromptSubmit",
            "PostToolUse",
            "Stop",
            "Stop",
            "UserPromptSubmit",
            "PostToolUse",
            "Stop",
            "SessionEnd",
        ],
        "codex": [
            "SessionStart",
            "UserPromptSubmit",
            "PostToolUse",
            "Stop",
            "Stop",
            "UserPromptSubmit",
            "PostToolUse",
            "Stop",
        ],
    }
    assert contract["acceptance"]["all_declared_provider_contract_requirements_required"] is True
    assert contract["acceptance"]["codex_trust_source"] == "preseeded_exact_hash_only"
    assert contract["acceptance"]["payload_hash_deduplication_allowed"] is False
    assert contract["acceptance"]["provider_exactly_once_claimed"] is False
    assert contract["acceptance"]["mutating_hook_without_native_event_id"] == "fail_closed"
    assert contract["provider_contracts"]["claude"]["registered_probe_events"] == [
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "SessionEnd",
    ]
    assert contract["provider_contracts"]["claude"]["long_lived_process"] == {
        "docker_exec_interactive": True,
        "input_format": "stream-json",
        "input_message_schema": {
            "message": {
                "content": [{"text": "<prompt>", "type": "text"}],
                "role": "user",
            },
            "type": "user",
        },
        "single_process_required": True,
        "two_jsonl_user_messages": True,
    }
    assert contract["provider_contracts"]["codex"]["session_end_capability_gate"] == (
        "codex_session_end_native_event_unavailable"
    )
    assert contract["provider_contracts"]["codex"]["app_server_terminal_turn_identity"] == {
        "authoritative_turn_id_path": "params.turn.id",
        "outer_thread_id_required": True,
        "redundant_outer_turn_id_optional": True,
        "redundant_outer_turn_id_must_match_when_present": True,
    }
    assert contract["provider_contracts"]["codex"]["app_server_terminal_tail_policy"] == {
        "allowed_notification_methods": [
            "configWarning",
            "deprecationNotice",
            "guardianWarning",
            "thread/closed",
            "thread/status/changed",
            "thread/tokenUsage/updated",
            "warning",
        ],
        "parsed_pending_notifications_share_validation": True,
        "turn_start_response_may_follow_notifications": True,
        "unknown_or_mismatched_notification_action": "fail_closed",
    }
    assert contract["provider_contracts"]["codex"]["app_server_stderr_close_policy"] == {
        "bounded_by_process_output_limit": True,
        "content_schema_required": False,
        "cleared_before_return": True,
        "persisted_in_provider_result": False,
    }
    assert contract["provider_contracts"]["codex"][
        "cli_resume_second_process_native_hook_status"
    ] == "native_hook_delivery_observed"
    assert contract["scenarios"]["cli_resume_cadence"]["exact_event_order_by_provider"][
        "codex"
    ] == [
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "Stop",
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
    ]
    assert contract["provider_contracts"]["claude"]["model_runtime"] == {
        "requested_model_id": "claude-sonnet-4-5",
        "resolved_model_id": "claude-sonnet-4-5-20250929",
        "request_parameters": {
            "max_tokens": 32000,
            "thinking_budget_tokens": 31999,
        },
    }
    assert contract["provider_contracts"]["codex"]["model_runtime"] == {
        "requested_model_id": "gpt-5.6-sol",
        "resolved_model_id": "gpt-5.6-sol",
        "request_parameters": {
            "parallel_tool_calls": False,
            "reasoning_effort": "high",
            "verbosity": "low",
        },
    }
    assert contract["provider_contracts"]["codex"]["model_provider"] == ("aml_local")
    assert contract["provider_contracts"]["codex"]["agent_container_seccomp"] == {
        "contract_id": "codex-workspace-write-minimal-seccomp-v1",
        "profile_content_sha256": (
            "fd92c7b02d40c3a0d813df4ec69e4142cd411692050377f052ce84192a830b50"
        ),
        "scope": "h2_codex_agent_create_only",
        "seccomp_unconfined_allowed": False,
        "source_initializer_uses_profile": False,
        "hook_sidecar_uses_profile": False,
        "claude_agent_uses_profile": False,
    }
    assert contract["acceptance"]["provider_lifecycle_end_is_not_native_hook_cadence"] is True
    assert contract["acceptance"]["supported_provider_contract_result_only"] is True
    assert contract["acceptance"]["unsupported_event_capability_finding_is_not_delivery"] is True
    assert contract["gateway_model_runtime_observation"] == {
        "schema_version": ("agent-memory-lab.gateway-model-runtime-observation/v3"),
        "closed_inference_parameter_vocabulary": [
            "max_output_tokens",
            "max_tokens",
            "parallel_tool_calls",
            "reasoning_effort",
            "reasoning_summary",
            "seed",
            "service_tier",
            "temperature",
            "thinking_budget_tokens",
            "top_k",
            "top_p",
            "verbosity",
        ],
        "wire_contract_by_provider": {
            "claude": {
                "max_output_tokens": ["$.max_output_tokens", False],
                "max_tokens": ["$.max_tokens", True],
                "parallel_tool_calls": ["$.parallel_tool_calls", False],
                "reasoning_effort": ["$.reasoning_effort", False],
                "reasoning_summary": ["$.reasoning_summary", False],
                "seed": ["$.seed", False],
                "service_tier": ["$.service_tier", True],
                "temperature": ["$.temperature", True],
                "thinking_budget_tokens": [
                    "$.thinking.budget_tokens",
                    True,
                ],
                "top_k": ["$.top_k", True],
                "top_p": ["$.top_p", True],
                "verbosity": ["$.verbosity", False],
            },
            "codex": {
                "max_output_tokens": ["$.max_output_tokens", True],
                "max_tokens": ["$.max_tokens", False],
                "parallel_tool_calls": ["$.parallel_tool_calls", True],
                "reasoning_effort": ["$.reasoning.effort", True],
                "reasoning_summary": ["$.reasoning.summary", True],
                "seed": ["$.seed", True],
                "service_tier": ["$.service_tier", True],
                "temperature": ["$.temperature", True],
                "thinking_budget_tokens": [
                    "$.thinking.budget_tokens",
                    False,
                ],
                "top_k": ["$.top_k", False],
                "top_p": ["$.top_p", True],
                "verbosity": ["$.text.verbosity", True],
            },
        },
        "undeclared_or_mismatched_parameter_action": (
            "local_model_runtime_mismatch_denial_before_provider_write"
        ),
        "claude_thinking_budget_companion": {
            "object_path": "$.thinking",
            "exact_object_keys": ["budget_tokens", "type"],
            "type_path": "$.thinking.type",
            "required_type_value": "enabled",
            "budget_path": "$.thinking.budget_tokens",
            "type_or_budget_without_declaration_allowed": False,
        },
        "request_observation_bound_bytes": 1024 * 1024,
        "response_event_observation": {
            "claude_max_event_bytes": 4 * 1024 * 1024,
            "codex_selective_streaming": True,
            "codex_maximum_json_nesting_depth": 256,
            "codex_maximum_selected_string_bytes": 4096,
            "codex_maximum_number_bytes": 128,
            "codex_utf8_decoding": "fatal_streaming",
            "codex_path_identity": "json_stringified_component_array",
            "codex_json_whitespace_codepoints": [9, 10, 13, 32],
            "raw_event_persisted": False,
        },
        "request_envelope_observed_before_provider_write": True,
        "provider_forwarding_body": {
            "source": "json_stringify_of_validated_parsed_envelope",
            "normalization_scope": ("parsed_json_semantics_not_raw_byte_preservation_or_key_sort"),
            "original_raw_bytes_forwarded": False,
            "duplicate_json_key_parse_forward_ambiguity_closed": True,
            "upstream_content_length_source": ("normalized_forwarding_buffer_byte_length"),
            "upstream_accept_encoding": "identity",
            "observation_buffer_zeroed_before_provider_write": True,
        },
        "requested_model_and_declared_parameters_match_exactly": True,
        "malformed_mismatched_or_oversize_request_never_reaches_provider": True,
        "pre_forward_request_is_active_and_cancelled_during_revoking": True,
        "resolution_source_by_provider": {
            "claude": "response_envelope",
            "codex": "request_model_identity",
        },
        "abnormal_response_model_fails_terminal_seal": True,
        "codex_catalog_fallback": {
            "exact_target": ("/backend-api/codex/models?client_version=0.144.1"),
            "local_response_status": 404,
            "denial_category": "local_catalog_fallback",
            "recorded_as_declared_route_denials": True,
            "counts_as_received_request": True,
            "counts_as_denied_request": True,
            "provider_forwarded": False,
            "counts_as_inference_request": False,
            "counts_as_provider_request": False,
            "authoritative_nested_fields": [
                "local_catalog_fallback_request_count",
                ("local_catalog_fallback_request_counts_before_" "inference_request"),
            ],
            "exact_counts_by_strategy": {
                "claude.cli_resume": {
                    "total": 0,
                    "before_inference_request": [0],
                },
                "claude.long_lived_process": {
                    "total": 0,
                    "before_inference_request": [0, 0, 0, 0, 0],
                },
                "codex.cli_resume": {
                    "total": 5,
                    "before_inference_request": [2, 0, 0, 3, 0],
                },
                "codex.long_lived_process": {
                    "total": 3,
                    "before_inference_request": [2, 0, 0, 1, 0],
                },
            },
        },
        "raw_request_body_persisted": False,
        "nested_preimage_and_canonical_hash_required": True,
    }
    assert contract["model_gateway_policy_evidence"] == {
        "authoritative_source": ("gateway_usage_seal.attempt_gateway_policy_evidence.model"),
        "strategy_fields": [
            "model_received_request_count",
            "model_provider_request_count",
            "model_denied_request_count",
            "model_denial_category_counts",
        ],
        "exact_by_strategy": {
            "claude.cli_resume": {
                "received": 5,
                "provider": 5,
                "denied": 0,
                "denial_categories": {},
            },
            "claude.long_lived_process": {
                "received": 5,
                "provider": 5,
                "denied": 0,
                "denial_categories": {},
            },
            "codex.cli_resume": {
                "received": 10,
                "provider": 5,
                "denied": 5,
                "denial_categories": {"local_catalog_fallback": 5},
            },
            "codex.long_lived_process": {
                "received": 8,
                "provider": 5,
                "denied": 3,
                "denial_categories": {"local_catalog_fallback": 3},
            },
        },
        "catalog_total_must_equal_local_catalog_denial_count": True,
        "nested_preimage_and_canonical_hash_required": True,
    }
    assert contract["sanitized_evidence_fields"][-9:] == [
        "model_runtime",
        "model_runtime_observation_sha256",
        "model_runtime_observation",
        "model_received_request_count",
        "model_provider_request_count",
        "model_denied_request_count",
        "model_denial_category_counts",
        "safety",
        "canonical_evidence_sha256",
    ]

    canonical = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(canonical).hexdigest() == (
        "1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773"
    )

    mutated = live_runner_contract.build_contract()
    mutated["safety"]["host_mounts"].append("/host")
    assert live_runner_contract.build_contract()["safety"]["host_mounts"] == []


def test_live_runner_contract_has_no_execution_entrypoint_or_credential_locator() -> None:
    source = Path(live_runner_contract.__file__).read_text(encoding="utf-8")

    assert "subprocess" not in source
    assert "Keychain" not in source
    assert "security-framework" not in source
    assert "~/.codex" not in source
    assert "~/.claude" not in source
    assert "auth.json" not in source
    assert ".credentials.json" not in source
