"""Keep historical archive checks separate from clean-checkout unit fixtures.

The listed unit test files are themselves hashed by some historical campaign
plans. Attach resource conditions here so their original assertions and source
bytes remain available for rechecking those plans.
"""

from pathlib import Path

import pytest


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CAMPAIGN_ROOT = Path("artifacts/memory-rule-search/mechanism-rsi-until-tgain-or-100-20261128-001")
_ARCHIVE_CASES = {
    "test_mechanism_campaign_fifth_continuation.py": (
        (_CAMPAIGN_ROOT / "rounds/round-050/prepare-001/plan.json",),
        {
            "test_actual_partial_science_keeps_formal_missing_and_separate_public_counts",
            "test_actual_scoped_absence_is_distinct_from_original_outer_false",
            "test_actual_stopped_segment_reconstructs_empty_roles_and_six_full_original_previews",
            "test_empty_prefix_top_only_is_fail_closed",
            "test_history_cannot_reuse_a_role_or_make_the_original_hole_scored",
            "test_known_owned_gate_refuses_partial_extra_or_fabricated_evidence",
            "test_report_audit_uses_relative_pins_and_absolute_native_audit",
        },
    ),
    "test_mechanism_campaign_fourth_continuation.py": (
        (_CAMPAIGN_ROOT / "rounds/round-042/prepare-001/plan.json",),
        {
            "test_actual_ordinary_history_keeps_archive_epoch_in_warm_and_fresh_namespace",
            "test_actual_original_pins_reject_bad_commitments_in_warm_and_isolated_namespaces",
            "test_actual_partial_science_and_root_readback_are_raw_bound_with_T_and_R_unset",
            "test_actual_preview_and_prepared_suffix_reuse_the_original_last_row",
            "test_actual_retained_native_roles_bind_two_empty_inputs_and_four_checker_receipts",
            "test_actual_role_and_checker_tuple_binding_rejects_tampered_copy",
            "test_charges_six_retained_roles_including_both_guard_hole_roles",
            "test_history_ledger_cannot_substitute_arithmetic_for_original_physical_accounting",
            "test_history_rejects_reused_missing_or_extra_actual_thread",
            "test_missing_new_exact_admission_refuses_at_the_admission_boundary",
            "test_partial_science_failure_blocks_admission_evidence",
            "test_permanent_hole_cannot_be_scored_relabelled_or_given_a_formal_attempt",
            "test_reporting_routes_absolute_and_relative_to_their_distinct_frozen_audit_leaves",
            "test_round42_still_requires_exact_existing_18_source_epoch",
            "test_saved_scope_verifier_rejects_substitution_or_overclaim",
            "test_saved_scoped_absence_preserves_old_failed_wait_and_native_pid_gap",
            "test_scored_prefix_outcomes_and_ownership_remain_exact",
            "test_selects_exact_saved_last_input_row_without_retraversing_old_slots",
            "test_source_freeze_adds_only_two_modules_and_preserves_auxiliary_inputs",
            "test_suffix_roster_cannot_retry_started_or_add_any_slot",
            "test_wrong_original_plan_coordinate_cannot_turn_a_started_cell_into_a_suffix",
        },
    ),
    "test_mechanism_campaign_second_continuation.py": (
        (_CAMPAIGN_ROOT / "rounds/round-023/prepare-001/plan.json",),
        {
            "test_arbitrary_equal_count_prior_sources_cannot_be_reblessed",
            "test_protected_actual_metadata_warm_and_fresh_namespace_never_cold_loads_runtime",
        },
    ),
    "test_mechanism_campaign_sixth_continuation.py": (
        (_CAMPAIGN_ROOT / "rounds/round-050/prepare-001/plan.json",),
        {
            "test_actual_freeze_extends_only_prior_sources_and_separately_bound_equipment",
            "test_actual_pre_e6_aggregate_keeps_unsettled_r50_out_of_all_known_denominator",
            "test_actual_prior_thread_rebuild_adds_only_the_second_protected_pair",
            "test_actual_qualification_keeps_the_capsule_separate_from_adapter_evidence",
            "test_role_profile_preserves_old_values_and_denies_exact_peer",
            "test_sidecars_check_plan_refs_against_actual_absolute_submissions",
            "test_two_original_stops_cannot_change_the_four_remaining_stdin",
        },
    ),
    "test_mechanism_campaign_third_continuation.py": (
        (_CAMPAIGN_ROOT / "rounds/round-024/prepare-001/plan.json",),
        {
            "test_actual_fixed_protected_reference_rejects_changed_commitment_in_warm_and_fresh_namespace",
            "test_actual_retained_role_stdin_threads_and_eight_checker_pins_are_verified",
            "test_historical_ordinary_warm_and_fresh_readback_use_their_actual_epoch",
            "test_partial_role_or_raw_checker_tampering_rejects_without_reblessing_fixed_inputs",
        },
    ),
    "test_mechanism_handoff_bindings_v1.py": (
        (
            Path("artifacts/memory-rule-search/mechanism-boundary-env-fourcell-20261127-001/environment/manifest.json"),
            _CAMPAIGN_ROOT / "engineering/pytest-temp-isolation-green-run-004/pytest-temp-extension.json",
        ),
        {"test_real_temp_session_handoff_preserves_file_behavior_and_local_entry_final"},
    ),
}


def pytest_collection_modifyitems(items):
    for item in items:
        resources, cases = _ARCHIVE_CASES.get(item.path.name, ((), ()))
        if getattr(item, "originalname", None) not in cases:
            continue
        unavailable = [str(path) for path in resources if not (_PROJECT_ROOT / path).is_file()]
        if unavailable:
            item.add_marker(pytest.mark.skip(
                reason="historical local research inputs unavailable: " + ", ".join(unavailable),
            ))
