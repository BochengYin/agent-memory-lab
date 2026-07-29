"""Pure, non-executable contract for a future authorized native-hook live check."""

from __future__ import annotations

import json
from typing import Any

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256,
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
)
from agent_memory_lab.execution.provider_hook_live_evidence import (
    PROJECT_OAUTH_PROVIDER_LIFECYCLE_EVIDENCE_SCHEMA_VERSION,
    PROVIDER_HOOK_DISPATCH_AUDIT_HANDLER_SHA256,
    PROVIDER_HOOK_DISPATCH_AUDIT_SCHEMA_VERSION,
    PROVIDER_HOOK_STRATEGY_EVIDENCE_FIELDS,
    expected_provider_hook_cadence,
)
from agent_memory_lab.execution.provider_process_control import (
    PROVIDER_PROCESS_CONTROL_CONTRACT_ID,
    PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID,
    PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256,
    PROVIDER_PROCESS_CONTROL_SCRIPT_SHA256,
    provider_process_control_invocation_descriptor,
)
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
    CODEX_DECLARED_GATEWAY_MODEL_ID,
    CODEX_DECLARED_GATEWAY_MODEL_PROVIDER,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
)
from agent_memory_lab.model_gateway import (
    GATEWAY_MODEL_RUNTIME_OBSERVATION_SCHEMA_VERSION,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from tools.feasibility_checks.container_execution_hook_init_only.codex_app_server_session import (
    CODEX_APP_SERVER_TAIL_NOTIFICATION_METHODS,
)
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
    PRIVATE_CONTEXT_NONCE_PATH,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    CADENCE_ONLY_PROBE_EVENTS,
    EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256,
    EXPECTED_HOOK_PROBE_HANDLER_SHA256,
    HOOK_PROBE_CONTRIBUTION_ID,
    HOOK_PROBE_HANDLER_RELATIVE_PATH,
    HOOK_PROBE_HOOK_IDS,
    probe_events_for_provider,
)

_PROJECT_OAUTH_PROFILES = {
    provider: build_project_oauth_materialization_profile(agent_provider)
    for provider, agent_provider in (
        ("claude", AgentProvider.CLAUDE_CODE),
        ("codex", AgentProvider.CODEX),
    )
}

_CONTRACT: dict[str, Any] = {
    "schema_version": "agent-memory-lab.provider-native-hook-live-runner/v12",
    "authorization": {
        "formal_benchmark_run": False,
        "fresh_model_call_authorization_required": True,
        "host_credential_path_accepted": False,
        "isolated_provider_session_required": True,
    },
    "live_entrypoint": {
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
    },
    "pins": {
        "claude_cli": "2.1.185",
        "codex_cli": "0.144.1",
        "codex_declared_gateway_invocation_profile_sha256": (
            CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
        ),
        "codex_workspace_write_seccomp_contract_id": (CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID),
        "codex_workspace_write_seccomp_profile_content_sha256": (
            CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256
        ),
        "provider_process_control_contract_id": (PROVIDER_PROCESS_CONTROL_CONTRACT_ID),
        "provider_process_control_content_sha256": (PROVIDER_PROCESS_CONTROL_SCRIPT_SHA256),
        "provider_process_control_invocation": (provider_process_control_invocation_descriptor()),
        "provider_process_control_invocation_contract_id": (
            PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID
        ),
        "provider_process_control_invocation_sha256": (PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256),
        "production_gateway_sidecar_source_sha256": (
            PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
        ),
    },
    "offline_contract_inputs": {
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
    },
    "probe_assets": {
        "configuration_sha256": EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256,
        "contribution_id": HOOK_PROBE_CONTRIBUTION_ID,
        "handler_relative_path": str(HOOK_PROBE_HANDLER_RELATIVE_PATH),
        "handler_sha256": EXPECTED_HOOK_PROBE_HANDLER_SHA256,
        "single_executable_required": True,
        "registrations_by_provider": {
            provider: [
                {
                    "hook_id": hook_id,
                    "native_event": event,
                    "native_matcher": "Bash" if event == "PostToolUse" else None,
                }
                for hook_id, event in zip(
                    HOOK_PROBE_HOOK_IDS[: len(probe_events_for_provider(provider))],
                    probe_events_for_provider(provider),
                    strict=True,
                )
            ]
            for provider in ("claude", "codex")
        },
        "context_effect_events": list(CONTEXT_EFFECT_EVENTS),
        "cadence_only_events": list(CADENCE_ONLY_PROBE_EVENTS),
        "private_context_nonce": {
            "path": PRIVATE_CONTEXT_NONCE_PATH,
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
    },
    "dispatch_audit": {
        "schema_version": PROVIDER_HOOK_DISPATCH_AUDIT_SCHEMA_VERSION,
        "audit_handler_sha256": PROVIDER_HOOK_DISPATCH_AUDIT_HANDLER_SHA256,
        "relay_profile_sha256": (
            "3f55cf987d62106bf157a16c111aaec14dd308c4b42adfb0047eaf7a3b657d5b"
        ),
        "identity_binding_fields": [
            "provider",
            "provider_id",
            "native_hook_contract_version",
            "implementation_strategy",
            "coding_task_identity_sha256",
        ],
        "distinct_dispatch_count": 2,
        "unique_hook_dispatch_id_count": 2,
        "handler_execution_count": 2,
        "same_dispatch_transport_retry_replayed": True,
        "identical_payload_dispatches_not_merged": True,
        "retry_left_append_only_ledger_unchanged": True,
        "provider_exactly_once_claimed": False,
        "raw_provider_payload_persisted": False,
        "provider_payload_base64_persisted": False,
        "transient_ledger_and_counter_destroyed": True,
        "root_only_sealed_tombstone_required": True,
        "nested_preimage_and_canonical_hash_required": True,
    },
    "gateway_model_runtime_observation": {
        "schema_version": GATEWAY_MODEL_RUNTIME_OBSERVATION_SCHEMA_VERSION,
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
    },
    "model_gateway_policy_evidence": {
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
    },
    "safety": {
        "ambient_provider_credential_source_read": False,
        "dangerously_bypass_hook_trust": False,
        "hard_timeout_seconds_per_provider": 300,
        "host_credential_source_mounted": False,
        "host_mounts": [],
        "hook_handler_model_access": "none",
        "hook_handler_network_mode": "none",
        "maximum_model_turns_per_strategy": 5,
        "maximum_model_turns_per_run": 16,
        "network_mode": "declared_provider_gateways_only",
        "project_credential_source_persisted": True,
        "project_credential_source_read": True,
        "raw_credential_values_persisted_in_run_artifacts": False,
        "raw_provider_output_persisted": False,
        "sanitized_fixed_schema_only": True,
    },
    "project_oauth_source_lifecycle": {
        "schema_version": (PROJECT_OAUTH_PROVIDER_LIFECYCLE_EVIDENCE_SCHEMA_VERSION),
        "source_runtime_profile": {
            "contract_id": PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
            "content_sha256": "bind_exact_runtime_configuration",
            "runtime_lock_cross_check_required": True,
        },
        "materialization_profile_by_provider": {
            provider: {
                "contract_id": profile.profile_contract_id,
                "content_sha256": profile.profile_content_sha256,
            }
            for provider, profile in _PROJECT_OAUTH_PROFILES.items()
        },
        "ordered_states": [
            "READY_preflight",
            "IN_USE_initial_writeback",
            "IN_USE_cli_resume_writeback",
            "IN_USE_long_lived_process_writeback",
            "READY_release",
        ],
        "coding_task_id_by_provider": {
            provider: f"h2-{provider}-hook-probe" for provider in ("claude", "codex")
        },
        "initial_writeback": {
            "immediately_after_materialization": True,
            "registered_value_count_positive": True,
            "durable_commit_required": True,
        },
        "attempt_writebacks": {
            "exact_strategy_order": [
                "cli_resume",
                "long_lived_process",
            ],
            "attempt_id_template": ("h2-{provider}-{implementation_strategy}-attempt"),
            "registered_value_count_positive": True,
            "after_agent_process_stop": True,
            "before_agent_phase_seal": True,
            "durable_commit_required": True,
        },
        "release": {
            "materialization_destruction_proven": True,
            "rotation_writeback_completed": True,
            "state": "READY",
        },
        "generation_sequence": (
            "readiness,+1_initial,+1_cli_resume," "+1_long_lived_process,same_generation_release"
        ),
        "credential_source_truth": {
            "ambient_provider_credential_source_read": False,
            "project_credential_source_read": True,
            "host_credential_source_mounted": False,
            "project_credential_source_persisted": True,
            "raw_credential_values_persisted_in_run_artifacts": False,
        },
        "canonical_provider_commitment_required": True,
        "provider_cadence_digest_binds_source_commitment": True,
    },
    "provider_contracts": {
        "claude": {
            "cli_resume_arguments": [
                "--print",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-hook-events",
                "--model",
                "claude-sonnet-4-5",
                "--resume",
            ],
            "supported_events": [
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
                "SessionEnd",
            ],
            "registered_probe_events": list(probe_events_for_provider("claude")),
            "session_end_native_hook_status": "native_hook_delivery_required",
            "shell_matcher": "Bash",
            "model_runtime": {
                "requested_model_id": "claude-sonnet-4-5",
                "resolved_model_id": "claude-sonnet-4-5-20250929",
                "request_parameters": {
                    "max_tokens": 32000,
                    "thinking_budget_tokens": 31999,
                },
            },
            "long_lived_process": {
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
            },
        },
        "codex": {
            "cli_resume_arguments": [
                "exec",
                "resume",
                "--json",
                "--skip-git-repo-check",
                "--model",
                CODEX_DECLARED_GATEWAY_MODEL_ID,
            ],
            "project_hook_trust": {
                "applies_to": "ready_source_materialization_only",
                "explicit_enrollment_destroyed_agent_touched_after_close": False,
                "sequence_after_oauth_materialization": [
                    "project_root_preparation",
                    "hook_configuration_materialization",
                    "exact_current_hash_trust",
                ],
                "project_or_hook_configuration_visible_during_oauth": False,
                "project_root": "/workspace",
                "project_root_created_with_git_init": True,
                "project_root_verified_with_git_rev_parse": True,
                "isolated_codex_home_config_loaded": True,
                "official_app_server_methods": [
                    "config/batchWrite",
                    "hooks/list",
                ],
                "project_trust_level": "trusted",
                "expected_app_server_event_names": [
                    "postToolUse",
                    "sessionStart",
                    "stop",
                    "userPromptSubmit",
                ],
                "exact_project_unmanaged_hook_count": 4,
                "source_path": "/workspace/.codex/hooks.json",
                "current_hash_format": "sha256:<lowercase_sha256>",
                "trusted_hash_source": "hooks/list.currentHash",
                "trust_status_after_reload": "trusted",
                "raw_hook_commands_persisted_in_evidence": False,
                "bounded_app_server_stream_bytes": 1024 * 1024,
                "app_server_stream_buffers_zeroed": True,
            },
            "supported_events": ["SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"],
            "registered_probe_events": list(CONTEXT_EFFECT_EVENTS),
            "session_end_native_hook_status": "native_event_unavailable",
            "session_end_capability_gate": "codex_session_end_native_event_unavailable",
            "app_server_terminal_turn_identity": {
                "authoritative_turn_id_path": "params.turn.id",
                "outer_thread_id_required": True,
                "redundant_outer_turn_id_optional": True,
                "redundant_outer_turn_id_must_match_when_present": True,
            },
            "app_server_terminal_tail_policy": {
                "allowed_notification_methods": list(
                    CODEX_APP_SERVER_TAIL_NOTIFICATION_METHODS
                ),
                "parsed_pending_notifications_share_validation": True,
                "turn_start_response_may_follow_notifications": True,
                "unknown_or_mismatched_notification_action": "fail_closed",
            },
            "app_server_stderr_close_policy": {
                "bounded_by_process_output_limit": True,
                "content_schema_required": False,
                "cleared_before_return": True,
                "persisted_in_provider_result": False,
            },
            "cli_resume_second_process_native_hook_status": (
                "native_hook_delivery_observed"
            ),
            "cli_resume_second_process_provider_thread_continuity_required": True,
            "provider_lifecycle_end_evidence": "required_but_not_native_hook_cadence",
            "feature": "features.hooks",
            "shell_matcher": "Bash",
            "model_provider": CODEX_DECLARED_GATEWAY_MODEL_PROVIDER,
            "agent_container_seccomp": {
                "contract_id": CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
                "profile_content_sha256": (CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256),
                "scope": "h2_codex_agent_create_only",
                "seccomp_unconfined_allowed": False,
                "source_initializer_uses_profile": False,
                "hook_sidecar_uses_profile": False,
                "claude_agent_uses_profile": False,
            },
            "model_runtime": {
                "requested_model_id": CODEX_DECLARED_GATEWAY_MODEL_ID,
                "resolved_model_id": CODEX_DECLARED_GATEWAY_MODEL_ID,
                "request_parameters": {
                    "parallel_tool_calls": False,
                    "reasoning_effort": "high",
                    "verbosity": "low",
                },
            },
        },
    },
    "scenarios": {
        "cli_resume_cadence": {
            "attempts": ["initial_task", "public_feedback"],
            "capture_exact_event_order_and_counts": True,
            "exact_event_order_by_provider": {
                provider: list(
                    expected_provider_hook_cadence(provider, "cli_resume")[0]
                )
                for provider in ("claude", "codex")
            },
            "providers": ["claude", "codex"],
            "same_provider_session_required": True,
            "native_session_cadence_events": ["SessionStart", "SessionEnd"],
            "unsupported_native_event_requires_hash_bound_capability_finding": True,
        },
        "long_lived_process_cadence": {
            "attempts": ["initial_task", "public_feedback"],
            "capture_exact_event_order_and_counts": True,
            "exact_event_order_by_provider": {
                provider: list(
                    expected_provider_hook_cadence(
                        provider,
                        "long_lived_process",
                    )[0]
                )
                for provider in ("claude", "codex")
            },
            "providers": ["claude", "codex"],
            "single_process_required": True,
            "native_session_cadence_events": ["SessionStart", "SessionEnd"],
            "unsupported_native_event_requires_hash_bound_capability_finding": True,
        },
        "context_injection": {
            "agent_must_echo_each_unprompted_event_marker": True,
            "events": list(CONTEXT_EFFECT_EVENTS),
            "nonce_must_not_appear_in_prompt": True,
            "marker_values_must_not_appear_in_prompt": True,
            "per_event_effect_evidence_required": True,
            "post_tool_matcher": "Bash",
            "record_payload_key_sets": True,
        },
        "stop_block": {
            "block_once_then_allow": True,
            "events": ["Stop"],
            "same_dispatch_retry_owner": "hook_dispatch_relay_ledger",
            "same_dispatch_retry_reexecutes_handler": False,
            "must_observe_additional_agent_turn": True,
            "providers": ["claude", "codex"],
        },
        "dispatch_identity_fallback": {
            "effect_policy": "context_only_read_only",
            "handler_execution_count_for_two_identical_provider_deliveries": 2,
            "identical_payload_hashes_are_never_a_deduplication_key": True,
            "new_unique_hook_dispatch_id_per_provider_delivery": True,
            "provider_exactly_once_claimed": False,
            "same_dispatch_transport_retry_handler_execution_count": 1,
            "same_dispatch_transport_retry_identity": "hook_dispatch_id",
        },
    },
    "acceptance": {
        "all_declared_provider_contract_requirements_required": True,
        "codex_trust_source": "preseeded_exact_hash_only",
        "cadence_and_repeated_dispatch_effect_evidence_required": True,
        "immutable_config_and_handler_hashes_required": True,
        "immutable_probe_config_and_handler_hashes_required": True,
        "interactive_trust_forbidden": True,
        "missing_or_extra_native_events_fail": True,
        "mutating_hook_without_native_event_id": "fail_closed",
        "payload_hash_deduplication_allowed": False,
        "provider_exactly_once_claimed": False,
        "provider_session_continuity_required": True,
        "requested_and_resolved_model_ids_required": True,
        "inference_parameter_capture_complete_required": True,
        "gateway_observed_model_runtime_required": True,
        "safety_and_model_runtime_byte_bound": True,
        "sanitized_payload_key_sets_required": True,
        "private_context_nonce_creation_and_absence_proof_required": True,
        "per_event_context_marker_digest_and_effect_required": True,
        "native_session_end_dependency_requires_observed_delivery": True,
        "provider_lifecycle_end_evidence_required": True,
        "provider_lifecycle_end_is_not_native_hook_cadence": True,
        "supported_provider_contract_result_only": True,
        "unsupported_event_capability_finding_is_not_delivery": True,
        "unsupported_native_event_requires_hash_bound_capability_finding": True,
    },
    "sanitized_evidence_fields": list(PROVIDER_HOOK_STRATEGY_EVIDENCE_FIELDS),
}


def build_contract() -> dict[str, Any]:
    """Return an isolated JSON-compatible copy without performing any live action."""

    return json.loads(json.dumps(_CONTRACT, separators=(",", ":")))
