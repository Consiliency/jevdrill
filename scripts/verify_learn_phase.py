"""Collect one native LEARN receipt with the pinned companion, or reduce one run's receipts.

A receipt is collected on a hosted runner of one `learn.yml` run. In a fixed order it holds one
unmodified call of the HOST collector, started from the environment the workflow step gave this
collector (declared change 12), and then LEARN's own part: LEARN's command, the installed control,
the companion extras and a static check, each in a child of its own with HOST's child allowlist,
an empty home and values added by name. The HOST call keeps HOST's own bounds; LEARN's part is
bounded at 600 seconds. The reduction accepts exactly three receipts of the workflow run it is
part of. A local collection is a diagnostic: it is never uploaded and no reduction accepts it.

Every HOST count, total and bound is read from the HOST verifier, never copied.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "evidence/LEARN"
_host_spec = importlib.util.spec_from_file_location(
    "learn_inherited_host", ROOT / "scripts/verify_host_phase.py"
)
host = importlib.util.module_from_spec(_host_spec)
_host_spec.loader.exec_module(host)
route = host.route

# Schema 2 is this re-cut: one HOST call, then LEARN's part. The held schema 1 is rejected.
SCHEMA_VERSION = 2
MATRIX = host.MATRIX
PLATFORMS = host.PLATFORMS
# LEARN's part: everything in a collection outside the HOST call (LEARN plan, "It must check").
LEARN_BOUND_SECONDS = 600
# How long the HOST collector itself may run past its own limit once a part's bound is reached:
# in each of its two parts it waits up to KILLED_CHILD_WAIT_SECONDS for a child it killed, and
# it then reads both checkouts and digests its inputs. The watchdog below stops the HOST call
# only after that, so that HOST's own deadline handling runs and its receipt keeps its timeout
# output. A call the watchdog stopped is a rejection.
HOST_AFTER_DEADLINE_READS_SECONDS = 60
HOST_CALL_WATCHDOG_GRACE_SECONDS = (
    2 * host.KILLED_CHILD_WAIT_SECONDS + HOST_AFTER_DEADLINE_READS_SECONDS
)
# The president's cap on that grace (LEARN SL-4 scope note, section 5).
MAX_HOST_CALL_WATCHDOG_GRACE_SECONDS = 120
# How much longer than the HOST receipt's own collection a HOST call may be: its interpreter's
# start, loading the HOST and ROUTE verifiers, writing the receipt and stopping the call's
# process tree. It is LEARN's own allowance, never measured on a hosted runner, and no HOST
# figure. The reducer rejects a longer call, so that no more of LEARN's time than this can be
# reported inside the HOST call (LEARN SL-4 round 1, vendor blocker 1).
HOST_CALL_OVERHEAD_SECONDS = 60

# The one value every LEARN child gets by name besides HOST's allowlist and an empty home: it
# makes `keyring` load its fail backend, which `archive_key` does not allow, so a child that
# reaches the default key provider (src/jevdrill/maintenance.py:28) gets "no key" on every
# platform and never opens the macOS Keychain, the Windows Credential Locker or the Secret
# Service. Every value is a constant here; nothing from the runner is passed through.
KEY_STORE_VARIABLES = {"PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring"}
# The installed control's three: the companion checkout and interpreter, as HOST's command gets
# them, and the file the installed test writes its witness to.
INSTALLED_VARIABLES = (
    "JEVDRILL_AGENT_HARNESS_ROOT",
    "JEVDRILL_AGENT_HARNESS_PYTHON",
    "JEVDRILL_LEARN_WITNESS",
)
# The extras' one: the companion's sources and tests first on the path, as HOST's companion
# command has them.
EXTRAS_VARIABLES = ("PYTHONPATH",)
# Names no LEARN child may be given, whatever a constant above says.
FORBIDDEN_PREFIXES = ("GITHUB_", "RUNNER_", "ACTIONS_")
# What child_environment always sets besides the allowlist.
_HOME_VARIABLES = ("HOME", "USERPROFILE", "NO_PROXY", "no_proxy")
CHILD_VARIABLES = {
    "learn": tuple(KEY_STORE_VARIABLES),
    "installed": (*KEY_STORE_VARIABLES, *INSTALLED_VARIABLES),
    "extras": EXTRAS_VARIABLES,
    "static": (),
    "probe": tuple(KEY_STORE_VARIABLES),
}

INSTALLED_CONTROL = (
    "tests/application/test_learning.py::"
    "test_installed_discovery_host_tasks_reports_analysis_and_entered_denials"
)
WITNESS_ORIGIN = "installed_discovery_host_tasks_reports_analysis"
EXTRA_FILES = ("tests/test_windows_locking.py", "tests/test_launcher_liveness.py")
WINDOWS_EXTRA_FILES = ("tests/test_windows_processes.py", "tests/test_windows_storage.py")
EXTRA_COMMAND = ("-m", "pytest", "-q", *EXTRA_FILES)
LEARN_STATIC = ("-m", "ruff", "check", "tests/analysis", "tests/maintenance", "tests/retention")
# Module provenance (declared change 10): the LEARN modules, and the archive integration that
# holds the lock and encryption of EC-LEARN-2 and 3.
PROVENANCE_MODULES = (
    "application",
    "storage",
    "analysis",
    "maintenance",
    "contracts",
    "integrations.archive",
)

_O = "tests/analysis/test_observations.py::"
_AL = "tests/application/test_learning.py::"
_LIM = "tests/application/test_learning_limits.py::"
_M = "tests/maintenance/test_maintenance.py::"
_F = "tests/maintenance/test_lifecycle_faults.py::"
_REC = "tests/maintenance/test_recovery.py::"
_RET = "tests/retention/test_retention.py::"
_CLI = "tests/cli/test_learning.py::"
_SL = "tests/storage/test_learning.py::"
_LIN = "tests/storage/test_learning_lineage.py::"
_WAL = "tests/storage/test_wal_erasure.py::"
_ERA = "tests/storage/test_discovery_erasure.py::"
_SH = "tests/privacy/test_shared_records.py::"
_V = "tests/verification/test_learn_phase.py::"

_INCOMPATIBLE = _O + "test_incompatible_contexts_never_aggregate_across_domains"
_METRIC = _O + "test_metric_revisions_units_methods_remain_separate"
_SUBSTITUTION = _O + "test_substitution_preference_and_evaluation_are_distinct"
_MISSING = _O + "test_missing_failed_canceled_corrected_and_unknown_observations"
_BATCH = _AL + "test_analysis_batch_interval_objective_history_and_immutable_replay"
_SETTINGS = _AL + "test_settings_optout_exclusions_and_disabled_model_analysis_enter_application"
_NO_POLICY = (_LIM + "test_analysis_writes_no_policy_record", 1)
_FOLLOW_UP = (_LIM + "test_maintenance_follow_up_analysis_writes_no_policy_record", 2)
_CURSOR = _M + "test_bounded_resumable_cursor_pause_cancel_and_interactive_contention"
_SCHEDULER = _CLI + "test_native_scheduler_argv_enters_installed_maintenance_and_host_contention"
_KEY_FAILURES = _RET + "test_key_failures_keep_pending_active_content_and_notice"
_ACTIVE = _RET + "test_active_grace_encrypted_archive_one_year_expiry_and_measurement_persistence"
_TAMPER = _RET + "test_archive_tamper_cannot_restore"
_NATIVE_RESTORE = _REC + "test_native_archive_restore_and_portable_archive_export"
_PORTABLE = (
    _REC + "test_portable_export_backup_import_preserves_lineage_and_deletion_precedes_sources"
)
_IMPORTED_OPTOUT = _REC + "test_imported_optout_never_reenables_analysis_or_policy_validation"
_DELETION_PRESERVES = (
    _SL + "test_deletion_preserves_unrelated_project_evidence_and_objective_history"
)
_PRIVACY = "tests/privacy/test_learning.py::test_default_workspace_scope_and_explicit_redacted_user_wide_consent"

# The "D new" controls (requirement 7): the ids the lanes landed, by collection on `main` at the
# cut, each with its exact count. The plan's labels stay in evidence/LEARN/coverage.json.
_SL2_RESUME = ((_F + "test_the_cursor_survives_a_reopened_store", 1),)
_SL2_SCHEDULER = (
    (_F + "test_the_generated_entry_recurs", 1),
    (_F + "test_the_generated_command_imports_nothing_from_the_working_directory", 1),
)
_SL2_EXPIRY = (
    (_F + "test_a_failing_item_is_reported_and_retried_without_stopping_the_others", 1),
    (_F + "test_a_healthy_item_is_reached_within_the_bound_however_many_fail", 3),
    (_F + "test_from_a_cursor_left_part_way_the_bound_is_one_run_more", 2),
    (_F + "test_the_expiry_notice_says_re_archived_content_keeps_its_first_expiry", 1),
)
_SL8_EXPIRY = (
    (_F + "test_125_restored_copy_archived_after_its_archive_expired_is_kept", 2),
    (_F + "test_125_copy_and_archive_reached_in_different_runs", 4),
    (_F + "test_125_a_run_exactly_at_the_archive_deadline", 2),
    (_F + "test_125_copy_archived_again_before_the_archive_expires_keeps_its_expiry", 1),
    (_F + "test_125_copy_kept_when_its_new_archive_fails_durable_verification", 2),
    (_F + "test_128_archive_outside_the_page_is_announced_by_the_first_run_in_its_last_week", 2),
    (_F + "test_128_a_run_that_yields_part_way_has_written_the_notices", 1),
    (_F + "test_128_a_run_that_does_nothing_writes_none_and_the_next_run_does", 5),
    (_F + "test_128_the_notice_is_written_by_the_first_eligible_run_not_the_second", 1),
    (_F + "test_128_an_expired_archive_with_no_notice_is_retired_by_the_run_that_reaches_it", 1),
    (_F + "test_128_no_notice_for_an_archive_the_run_does_not_admit", 3),
    (_F + "test_128_a_wave_of_25_archives_is_announced_in_one_run", 1),
    (_F + "test_128_a_wave_cut_off_part_way_keeps_its_notices_and_the_next_run_finishes", 2),
    (_F + "test_128_no_notice_for_an_archive_erased_after_the_wave_was_read", 1),
)
_SL2_DELETION = (
    (_WAL + "test_deletion_is_not_reported_finished_while_a_reader_holds_the_log", 1),
    (_WAL + "test_the_repeated_request_finishes_the_erasure_once_the_reader_closes", 1),
    (_WAL + "test_an_archived_copy_is_gone_after_the_task_is_deleted", 1),
    (_WAL + "test_with_no_other_reader_deletion_finishes_at_once", 1),
    (_WAL + "test_the_command_line_answers_a_storage_failure_then_deleted", 1),
)
_SL9_DELETION = (
    (_ERA + "test_1_requested_deletion_erases_metadata_and_notices", 1),
    (_ERA + "test_2_imported_deletion_erases_metadata_and_notices", 1),
    (_ERA + "test_1_and_2_finished_deletion_leaves_no_digest_of_the_discovery_record", 2),
    (_ERA + "test_1_and_2_every_discovery_of_the_objective_is_erased", 2),
    (_ERA + "test_a_repeat_of_a_deleted_discovery_request_under_its_key_is_refused", 1),
    (_ERA + "test_3_requested_deletion_is_unfinished_while_a_reader_holds_the_log", 1),
    (
        _ERA
        + "test_3_import_applying_a_deletion_record_is_unfinished_while_a_reader_holds_the_log",
        1,
    ),
    (_ERA + "test_3_import_applying_none_answers_as_on_main_while_a_reader_holds_the_log", 2),
    (_ERA + "test_3_import_repeated_under_the_same_reader_is_still_unfinished", 1),
    (_ERA + "test_3_backup_with_an_applied_deletion_record_answers_imported_with_no_reader", 1),
    (
        _ERA
        + "test_3_backup_with_an_applied_deletion_record_is_unfinished_while_a_reader_holds_the_log",
        1,
    ),
    (
        _ERA + "test_3_import_erasing_what_an_applied_tombstone_left_is_unfinished_while_a_reader"
        "_holds_the_log",
        1,
    ),
    (
        _ERA
        + "test_3_import_newly_tombstoning_a_discovery_is_unfinished_while_a_reader_holds_the_log",
        1,
    ),
    (_ERA + "test_4_delete_discovery_command_answers_a_storage_failure_then_deleted", 1),
    (_ERA + "test_4_recovery_import_command_answers_a_storage_failure_then_imported", 1),
    (_ERA + "test_5_nothing_else_goes", 2),
    (
        _ERA
        + "test_6_no_notice_is_written_for_a_discovery_deleted_while_an_archive_key_is_pending",
        2,
    ),
    (_ERA + "test_7_a_replayed_export_does_not_restore_a_deleted_discoverys_item", 3),
)
_SL3_RESTORE = ((_LIM + "test_restored_bytes_equal_the_original", 9),)
_SL3_DELETION_RECORDS = ((_LIM + "test_backup_deletion_records_are_honoured_in_a_fresh_store", 3),)
_SL3_STALE = ((_LIM + "test_deleted_supporting_data_restores_no_earlier_verified_policy", 1),)
_SL3_IDENTICAL = ((_LIM + "test_identical_inputs_give_the_same_later_discovery_and_route", 2),)
_SL2_NOTICES = ((_F + "test_notices_survive_a_reopened_store", 1),)
_SL1_SL7 = (
    (_SH + "test_user_wide_source_names_no_producer_identity", 1),
    (_SH + "test_values_differ_from_main_and_from_another_store_with_the_same_inputs", 1),
    (_SH + "test_two_requesters_receive_different_values", 1),
    (_SH + "test_a_requester_keeps_its_values_across_analyses_and_reopening", 1),
    (_SH + "test_one_discovery_shares_a_group_and_the_batch_counts_new_references", 1),
    (_SH + "test_local_observations_are_unchanged", 1),
    (_SH + "test_an_exported_bundle_does_not_contain_the_key", 1),
    (_SH + "test_revisions_value_needs_the_store_key", 1),
    (_SH + "test_revisions_value_differs_between_requesters_and_stores", 1),
    (_SH + "test_revisions_value_is_stable_for_a_requester", 1),
    (_SH + "test_equal_revisions_get_equal_values_and_unequal_ones_differ", 1),
    (_SH + "test_one_discovery_still_shares_a_group_with_all_three_values_keyed", 1),
    (_SH + "test_local_revisions_values_are_unchanged", 1),
)

# Every control the clause tables name, with its exact count on every platform (requirement 7
# and declared change 6). A changed count is a declared change.
CONTROL_COUNTS = {
    _INCOMPATIBLE: 6,
    _METRIC: 1,
    _SUBSTITUTION: 1,
    _MISSING: 1,
    _O + "test_source_digest_recheck_prevents_deleted_analysis_commit": 1,
    _O + "test_terminal_applied_ids_corrections_and_unrelated_runs_remain_authoritative": 1,
    _O
    + "test_no_guidance_discoveries_keep_authoritative_boundaries_despite_forged_family_labels": 1,
    _BATCH: 1,
    _SETTINGS: 1,
    INSTALLED_CONTROL: 1,
    _M + "test_process_owned_nonoverlap_and_exit_release": 1,
    _CURSOR: 1,
    _M + "test_pause_and_interactive_start_are_rechecked_between_production_items": 1,
    _M + "test_os_key_store_failure_is_bounded_without_plaintext_fallback": 1,
    _SCHEDULER: 1,
    _CLI + "test_installed_cli_analyze_notices_recovery_and_reject_unknown_claims": 1,
    _RET + "test_clock_rollback_and_corruption_enter_production_retention": 1,
    _KEY_FAILURES: 3,
    _ACTIVE: 1,
    _RET + "test_archive_crash_retry_keeps_source_until_durable_verification": 1,
    _TAMPER: 1,
    _NATIVE_RESTORE: 1,
    _PORTABLE: 1,
    _REC + "test_malformed_or_conflicting_import_rejects_transactionally": 6,
    _IMPORTED_OPTOUT: 1,
    _DELETION_PRESERVES: 1,
    _SL + "test_restart_migration_evidence_history_and_optout": 1,
    _LIN + "test_forged_learning_link_enters_storage_and_is_rejected": 4,
    _LIN + "test_cross_producer_objective_tombstone_suppresses_analysis_but_keeps_task_reports": 1,
    _PRIVACY: 1,
    "tests/privacy/test_round41_learning.py::test_report_sensitive_map_key_rejects_before_persistence": 1,
    "tests/promotion/test_lifecycle.py::test_deleted_supporting_data_invalidates_active_policy": 1,
    **dict(
        (_NO_POLICY, _FOLLOW_UP)
        + _SL2_RESUME
        + _SL2_SCHEDULER
        + _SL2_EXPIRY
        + _SL8_EXPIRY
        + _SL2_DELETION
        + _SL9_DELETION
        + _SL3_RESTORE
        + _SL3_DELETION_RECORDS
        + _SL3_STALE
        + _SL3_IDENTICAL
        + _SL2_NOTICES
        + _SL1_SL7
    ),
}


def _nodes(*items):
    """Control ids, in order and each once, from ids, (id, count) pairs and tuples of pairs."""
    out = []
    for item in items:
        if isinstance(item, str):
            ids = [item]
        elif isinstance(item[0], str):
            ids = [item[0]]
        else:
            ids = [node for node, _count in item]
        out.extend(node for node in ids if node not in out)
    return tuple(out)


COVERED, NOT_COVERED, DEFERRED = "covered", "not_covered", "deferred"
# The one clause that may be deferred (declared change 13), and the passage of the roadmap
# without which it may not be: its opening words and the sha256 of its eight lines. A deferred
# clause is not a covered one.
DEFERRED_CLAUSE = "EC-LEARN-5/evidence-informs-later-discovery-and-selection"
AMENDMENT_OPENING = "**Runner-stamped amendment for HOST and LEARN.**"
AMENDMENT_SHA256 = "058df0641eb9f64a2e7a72b3931c099ee1fa9244edc2303f1b2c12582454dd84"
# The clause tables: (criterion, status, controls). Every control is in CONTROL_COUNTS.
CLAUSES = {
    "EC-LEARN-1/versioned-comparable-groups": (
        "EC-LEARN-1",
        COVERED,
        _nodes(_INCOMPATIBLE, _METRIC),
    ),
    "EC-LEARN-1/batches-and-triggers": ("EC-LEARN-1", COVERED, _nodes(_BATCH, _SETTINGS)),
    "EC-LEARN-1/under-existing-policy": (
        "EC-LEARN-1",
        COVERED,
        _nodes(_SETTINGS, _NO_POLICY, _FOLLOW_UP),
    ),
    "EC-LEARN-1/reassessment-without-counterfactuals": (
        "EC-LEARN-1",
        COVERED,
        _nodes(_BATCH, _SUBSTITUTION),
    ),
    "EC-LEARN-1/missing-failed-canceled-explicit": ("EC-LEARN-1", COVERED, _nodes(_MISSING)),
    "EC-LEARN-2/prevents-overlap": (
        "EC-LEARN-2",
        COVERED,
        _nodes(_M + "test_process_owned_nonoverlap_and_exit_release"),
    ),
    "EC-LEARN-2/resumes-safely": ("EC-LEARN-2", COVERED, _nodes(_CURSOR, _SL2_RESUME)),
    "EC-LEARN-2/yields-to-interactive-work": (
        "EC-LEARN-2",
        COVERED,
        _nodes(
            _CURSOR,
            _M + "test_pause_and_interactive_start_are_rechecked_between_production_items",
            _SCHEDULER,
        ),
    ),
    "EC-LEARN-2/scheduler-pause-cancel-three-platforms": (
        "EC-LEARN-2",
        COVERED,
        _nodes(_SCHEDULER, _CURSOR, _SL2_SCHEDULER),
    ),
    "EC-LEARN-2/deterministic-analysis-default": ("EC-LEARN-2", COVERED, _nodes(_SETTINGS)),
    "EC-LEARN-2/model-assisted-requires-capability-and-budgets": (
        "EC-LEARN-2",
        COVERED,
        _nodes(_SETTINGS),
    ),
    "EC-LEARN-3/clock-and-key-failure-fixtures": (
        "EC-LEARN-3",
        COVERED,
        _nodes(
            _RET + "test_clock_rollback_and_corruption_enter_production_retention",
            _KEY_FAILURES,
            _M + "test_os_key_store_failure_is_bounded_without_plaintext_fallback",
        ),
    ),
    "EC-LEARN-3/active-retention-and-archive-grace": ("EC-LEARN-3", COVERED, _nodes(_ACTIVE)),
    "EC-LEARN-3/encrypted-archival": (
        "EC-LEARN-3",
        COVERED,
        _nodes(
            _ACTIVE,
            _KEY_FAILURES,
            _RET + "test_archive_crash_retry_keeps_source_until_durable_verification",
            _TAMPER,
        ),
    ),
    "EC-LEARN-3/one-year-expiry-notices": (
        "EC-LEARN-3",
        COVERED,
        _nodes(_ACTIVE, _SL2_EXPIRY, _SL8_EXPIRY),
    ),
    "EC-LEARN-3/restoration": (
        "EC-LEARN-3",
        COVERED,
        _nodes(_NATIVE_RESTORE, _TAMPER, _SL3_RESTORE),
    ),
    "EC-LEARN-3/deletion-propagation": (
        "EC-LEARN-3",
        COVERED,
        _nodes(
            _ACTIVE,
            _NATIVE_RESTORE,
            _O + "test_source_digest_recheck_prevents_deleted_analysis_commit",
            _DELETION_PRESERVES,
            _SL2_DELETION,
            _SL9_DELETION,
        ),
    ),
    "EC-LEARN-3/missing-credentials-keep-content-pending": (
        "EC-LEARN-3",
        COVERED,
        _nodes(_KEY_FAILURES),
    ),
    "EC-LEARN-3/export-import-backup-integrity": (
        "EC-LEARN-3",
        COVERED,
        _nodes(_PORTABLE, _REC + "test_malformed_or_conflicting_import_rejects_transactionally"),
    ),
    "EC-LEARN-3/deletion-records-before-analysis": (
        "EC-LEARN-3",
        COVERED,
        _nodes(_PORTABLE, _IMPORTED_OPTOUT, _SL3_DELETION_RECORDS),
    ),
    "EC-LEARN-3/redacted-measurements-persist-until-deletion": (
        "EC-LEARN-3",
        COVERED,
        _nodes(
            _ACTIVE,
            "tests/privacy/test_round41_learning.py::test_report_sensitive_map_key_rejects_before_persistence",
        ),
    ),
    "EC-LEARN-3/policy-validation-stale-without-rollback": (
        "EC-LEARN-3",
        COVERED,
        _nodes(
            _IMPORTED_OPTOUT,
            "tests/promotion/test_lifecycle.py::test_deleted_supporting_data_invalidates_active_policy",
            _SL3_STALE,
        ),
    ),
    "EC-LEARN-4/persistent-local-notices": (
        "EC-LEARN-4",
        COVERED,
        _nodes(_KEY_FAILURES, _SL2_NOTICES),
    ),
    "EC-LEARN-4/opt-out-and-exclusion": (
        "EC-LEARN-4",
        COVERED,
        _nodes(_SETTINGS, _PRIVACY, _SL + "test_restart_migration_evidence_history_and_optout"),
    ),
    "EC-LEARN-4/project-scoped-sharing-by-default": ("EC-LEARN-4", COVERED, _nodes(_PRIVACY)),
    "EC-LEARN-4/user-wide-learning-redacted": ("EC-LEARN-4", COVERED, _nodes(_SL1_SL7)),
    "EC-LEARN-4/assessments-retain-source-metrics-and-history": (
        "EC-LEARN-4",
        COVERED,
        _nodes(_METRIC, _MISSING, _BATCH, _DELETION_PRESERVES),
    ),
    "EC-LEARN-5/observations-link-choices-to-outcomes": (
        "EC-LEARN-5",
        COVERED,
        _nodes(
            _O + "test_terminal_applied_ids_corrections_and_unrelated_runs_remain_authoritative",
            _O
            + "test_no_guidance_discoveries_keep_authoritative_boundaries_despite_forged_family_labels",
            _LIN + "test_forged_learning_link_enters_storage_and_is_rejected",
            _LIN
            + "test_cross_producer_objective_tombstone_suppresses_analysis_but_keeps_task_reports",
            INSTALLED_CONTROL,
        ),
    ),
    DEFERRED_CLAUSE: ("EC-LEARN-5", DEFERRED, ()),
    "EC-LEARN-5/missing-preference-substitution-failure-distinct": (
        "EC-LEARN-5",
        COVERED,
        _nodes(_SUBSTITUTION, _MISSING),
    ),
    "EC-LEARN-5/reclassification-preserves-measurements": ("EC-LEARN-5", COVERED, _nodes(_BATCH)),
    "EC-LEARN-5/no-whole-skill-or-cross-domain-claims": (
        "EC-LEARN-5",
        COVERED,
        _nodes(
            _INCOMPATIBLE,
            _SUBSTITUTION,
            _CLI + "test_installed_cli_analyze_notices_recovery_and_reject_unknown_claims",
        ),
    ),
    "EC-LEARN-5/policy-writes-limited-no-learned-navigation": (
        "EC-LEARN-5",
        COVERED,
        _nodes(_SL3_IDENTICAL, _NO_POLICY, _FOLLOW_UP),
    ),
}
CLAUSE_STATUSES = (COVERED, NOT_COVERED, DEFERRED)

# The gate row "LEARN reducer rejects invalid receipts (plan-level)": this verifier's own tests,
# counted from LEARN's command. The counts are those of tests/verification/test_learn_phase.py,
# which a test there checks against its own parameter lists.
GATE_CONTROL_COUNTS = {
    _V + "test_reducer_rejects_missing_stale_wrong_origin_and_boolean_substitutes": 44,
    _V + "test_reducer_accepts_complete_synthetic_input": 1,
    _V + "test_reducer_binds_sorted_groups_and_applied_alternatives_to_authoritative_runs": 3,
    _V + "test_windows_extra_command_requires_process_and_storage_controls": 1,
    _V + "test_reducer_rejects_missing_inherited_route_parameter": 8,
}
ALL_CONTROL_COUNTS = {**CONTROL_COUNTS, **GATE_CONTROL_COUNTS}

HOST_CALL, LEARN, INSTALLED = "host_call", "learn", "installed"


def route_call_paths():
    """Every path the ROUTE collector's test command selects (the same on any platform)."""
    command = route.commands_for("<python>", Path("<temporary>"), "Linux")["tests"]
    return tuple(sorted({part for part in command if part.startswith("tests/")}))


def host_call_paths():
    """Every path the HOST call's commands select: the ROUTE collector's test command and
    HOST's own command."""
    return tuple(sorted({*route_call_paths(), *host.HOST_TEST_PATHS}))


def _selected(file, paths):
    return any(file == path or file.startswith(path.rstrip("/") + "/") for path in paths)


def control_source(node):
    """The one command each control is counted from (declared change 12). A control whose file the
    HOST call already selects is counted from the HOST receipt and its file is not in LEARN's
    command; the installed control has its own command; every other is LEARN's command's."""
    if node == INSTALLED_CONTROL:
        return INSTALLED
    return HOST_CALL if _selected(node.split("::")[0], host_call_paths()) else LEARN


def learn_test_paths():
    """LEARN's command selects exactly the files of the controls counted from it."""
    return tuple(
        sorted({n.split("::")[0] for n in ALL_CONTROL_COUNTS if control_source(n) == LEARN})
    )


def extra_files(os_name):
    """The files the extras command names on `os_name`, in the command's order."""
    return (*EXTRA_FILES, *(WINDOWS_EXTRA_FILES if os_name == "Windows" else ()))


def extra_arguments(os_name):
    """The extras command's arguments after the interpreter (the plan's "Verification")."""
    return [*EXTRA_COMMAND, *(WINDOWS_EXTRA_FILES if os_name == "Windows" else ())]


# How long one test may run before pytest writes every thread's stack to the command's output
# (`faulthandler_timeout`). It is a diagnostic for a test that hangs, and it stops nothing.
# HOST's command and the ROUTE test command use 30. LEARN's slowest test has taken up to 60
# seconds on a hosted runner, so 30 very likely asked for the dump in most runs. On Windows the
# interpreter crashed once while such a dump was being written (Consiliency/jevdrill#251); that
# the dump caused the crash is not shown. 180 is three times the slowest time seen. A test that
# begins to hang in about the first 420 seconds of LEARN's part still gets its dump before the
# bound; one that begins later is stopped without it. The EXPERIMENT verifier's own command
# takes its flags from `learn_command`.
TEST_DUMP_SECONDS = 180


def learn_command(python, temporary):
    """LEARN's own command: its controls' files, with the flags HOST's command uses and LEARN's
    own dump limit; the installed control is left out by name and runs in a command of its own."""
    return [
        str(python),
        "-m",
        "pytest",
        "-q",
        "-o",
        f"faulthandler_timeout={TEST_DUMP_SECONDS}",
        *learn_test_paths(),
        "--deselect",
        INSTALLED_CONTROL,
        f"--junitxml={Path(temporary) / 'learn.xml'}",
        f"--basetemp={Path(temporary) / 'learn-tests'}",
    ]


def installed_command(python, temporary):
    return [
        str(python),
        "-m",
        "pytest",
        "-q",
        "-o",
        f"faulthandler_timeout={TEST_DUMP_SECONDS}",
        INSTALLED_CONTROL,
        f"--junitxml={Path(temporary) / 'installed.xml'}",
        f"--basetemp={Path(temporary) / 'installed-tests'}",
    ]


def extras_command(python, temporary, os_name):
    return [str(python), *extra_arguments(os_name), f"--junitxml={Path(temporary) / 'extras.xml'}"]


def expected_commands(os_name):
    """Each LEARN command as the reducer rebuilds it from these constants, normalized."""
    temporary = "<temporary>"
    return {
        "learn": host.normalized_command(learn_command("<python>", temporary), "learn", temporary),
        "installed": host.normalized_command(
            installed_command("<python>", temporary), "installed", temporary
        ),
        "extras": host.normalized_command(
            extras_command("<python>", temporary, os_name), "extras", temporary
        ),
        "static": ["<python>", *LEARN_STATIC],
    }


# Run by this collector's own interpreter: one call of the unmodified HOST collector, whose receipt
# (or its collection error) is written to the file named third.
HOST_CALL_SOURCE = r"""
import importlib.util, json, sys
from pathlib import Path
root, companion, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
spec = importlib.util.spec_from_file_location("host_collection", root / "scripts/verify_host_phase.py")
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
try:
    receipt = host.collect(root, companion)
except host.CollectionError as error:
    receipt = {"collection_error": str(error)}
out.write_text(json.dumps(receipt), encoding="utf-8")
"""
HOST_CALL_COMMAND = (
    "<python>",
    "-c",
    "<host-call>",
    "<jevdrill>",
    "<companion>",
    "<temporary>/host.json",
)


def host_call_normalized(launched, root, companion_root, temporary):
    """The HOST call as launched, with its interpreter, source and paths named; nothing else."""
    names = {
        HOST_CALL_SOURCE: "<host-call>",
        str(root): "<jevdrill>",
        str(companion_root): "<companion>",
        str(Path(temporary) / "host.json"): "<temporary>/host.json",
    }
    return [
        "<python>" if index == 0 else names.get(part, part) for index, part in enumerate(launched)
    ]


# Run under a LEARN child's environment: where each LEARN module loads from, and its digest (LF).
PROVENANCE_PROBE = r"""
import hashlib, importlib, json, sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
paths = {n: Path(importlib.import_module("jevdrill." + n).__file__).resolve() for n in json.loads(sys.argv[2])}
print(json.dumps({
    "modules": {n: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest() for n, p in paths.items()},
    "source_root_matches": all(p.is_relative_to(root / "src") for p in paths.values()),
}))
"""


def input_digest(root):
    """HOST's inputs (and through them ROUTE's: every script and test) plus LEARN's records."""
    learn = {}
    for pattern in (
        "evidence/LEARN/coverage.json",
        "evidence/LEARN/spec-delta.json",
        "evidence/HOST/companion/extra-*.json",
        "plans/phase-plan-v1-LEARN.md",
        ".github/workflows/learn.yml",
    ):
        learn.update(
            {
                p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.glob(pattern)
                if p.is_file()
            }
        )
    return host.digest_value({"host_source": host.input_digest(root), "learn_sources": learn})


def child_environment(home, kind, **values):
    """A LEARN child's whole environment: HOST's allowlist, an empty home and its named values."""
    if set(values) != set(CHILD_VARIABLES[kind]) - set(KEY_STORE_VARIABLES):
        raise ValueError("a LEARN child is given exactly its named values")
    named = {k: v for k, v in KEY_STORE_VARIABLES.items() if k in CHILD_VARIABLES[kind]}
    return host.child_environment(home, **named, **values)


def environment_errors(names, kind):
    """A child's recorded names: the allowlist, the home, its named values, nothing else."""
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return [f"{kind}: no recorded environment"]
    allowed = {*host.INHERITED_VARIABLES, *_HOME_VARIABLES, *CHILD_VARIABLES[kind]}
    errors = []
    if any(n.startswith(FORBIDDEN_PREFIXES) for n in names) or not set(names) <= allowed:
        errors.append(f"{kind}: child saw a name outside the allowlist and its named values")
    if not {*_HOME_VARIABLES, *CHILD_VARIABLES[kind]} <= set(names):
        errors.append(f"{kind}: child lacked its empty home or a named value")
    return errors


def _now():
    return time.monotonic()


def _command_record(launched, report, tmp, code, output, expired, seconds, env, assertions):
    normalized = host.normalized_command(
        launched[0] if launched else [], report, temporary=tmp, os_name=platform.system()
    )
    return {
        "command": normalized,
        "command_sha256": host.digest_value(normalized),
        "exit_code": code,
        "deadline_expired": expired,
        "output_sha256": hashlib.sha256(output).hexdigest(),
        "assertions": assertions,
        "assertions_sha256": host.digest_value(assertions),
        "duration_seconds": seconds,
        "environment": sorted(env),
    }


def _assertions(path, root):
    try:
        return host.assertions_from(path, root)
    except OSError, ET.ParseError:
        return []


def collect(root, companion_root):
    """Collect one receipt: the HOST call, then LEARN's command, the installed control, the
    extras, the static check and the provenance probe, on the collection's one clock."""
    # The environment the workflow step gave this collector, before anything else is done.
    given = dict(os.environ)
    started = _now()
    run = {
        "run_id": given.get("GITHUB_RUN_ID"),
        "run_attempt": given.get("GITHUB_RUN_ATTEMPT"),
        "repository": given.get("GITHUB_REPOSITORY"),
    }
    if not run["run_id"]:
        print(
            "LEARN collection outside CI: the HOST call is stopped after "
            f"{host.TOTAL_LIMIT_SECONDS + HOST_CALL_WATCHDOG_GRACE_SECONDS} seconds and LEARN's "
            f"part after {LEARN_BOUND_SECONDS}; a receipt over either bound is rejected.",
            flush=True,
        )
    configured = given.get("JEVDRILL_AGENT_HARNESS_PYTHON")
    if not configured or not Path(configured).is_file():
        raise host.CollectionError(
            "JEVDRILL_AGENT_HARNESS_PYTHON must name the companion interpreter"
        )
    python = Path(configured)
    runtime = companion_root / "phase-loop-runtime"
    if not runtime.is_dir():
        raise host.CollectionError("the companion checkout is missing")
    before = input_digest(root)
    companion_before = host.source_digest(runtime)
    host_call_seconds = 0.0

    def learn_remaining():
        return LEARN_BOUND_SECONDS - (_now() - started - host_call_seconds)

    with (
        tempfile.TemporaryDirectory(
            prefix="jevdrill-learn-", dir=given.get("RUNNER_TEMP"), ignore_cleanup_errors=True
        ) as temporary,
        host.workflow_commands_stopped(),
    ):
        tmp = Path(temporary)
        home = tmp / "home"
        home.mkdir()
        jevdrill = host.checkout_state(root, child_environment(home, "static"))
        companion = host.checkout_state(companion_root, child_environment(home, "static"))
        # 1. One unmodified call of the HOST collector, from the environment the step gave.
        host_env = dict(os.environ)
        host_receipt = tmp / "host.json"
        call_launched = []
        call_started = _now()
        call_code, _, call_expired = host._run(
            [
                sys.executable,
                "-c",
                HOST_CALL_SOURCE,
                str(root),
                str(companion_root),
                str(host_receipt),
            ],
            cwd=root,
            env=host_env,
            timeout=host.TOTAL_LIMIT_SECONDS + HOST_CALL_WATCHDOG_GRACE_SECONDS,
            capture=False,
            launched=call_launched,
        )
        host_call_seconds = _now() - call_started
        print(
            f"HOST call: {'returned' if call_code == 0 else 'FAILED'}"
            + (" (stopped by the collector's watchdog)" if call_expired else ""),
            flush=True,
        )
        try:
            inherited = json.loads(host_receipt.read_text(encoding="utf-8"))
        except OSError, ValueError:
            inherited = None
        if not isinstance(inherited, dict):
            inherited = {}
        records = {}
        # 2. LEARN's own controls.
        for kind, command, cwd, values, junit, junit_root in (
            ("learn", learn_command(sys.executable, tmp), root, {}, tmp / "learn.xml", root),
            (
                "installed",
                installed_command(sys.executable, tmp),
                root,
                dict(
                    zip(
                        INSTALLED_VARIABLES,
                        (str(companion_root), str(python), str(tmp / "witness.json")),
                        strict=True,
                    )
                ),
                tmp / "installed.xml",
                root,
            ),
            (
                "extras",
                extras_command(python, tmp, platform.system()),
                runtime,
                {"PYTHONPATH": os.pathsep.join([str(runtime / "src"), str(runtime / "tests")])},
                tmp / "extras.xml",
                runtime,
            ),
        ):
            env = child_environment(home, kind, **values)
            launched = []
            child_started = _now()
            code, output, expired = host._run(
                command, cwd=cwd, env=env, timeout=learn_remaining(), launched=launched
            )
            seconds = _now() - child_started
            print(f"LEARN {kind}: {'passed' if code == 0 else 'FAILED'}", flush=True)
            if code:
                print(output.decode(errors="replace")[-20000:], flush=True)
            records[kind] = _command_record(
                launched,
                kind,
                tmp,
                code,
                output,
                expired,
                seconds,
                env,
                _assertions(junit, junit_root),
            )
        static_env = child_environment(home, "static")
        static_code, static_output, _ = host._run(
            [sys.executable, *LEARN_STATIC], cwd=root, env=static_env, timeout=learn_remaining()
        )
        probe_env = child_environment(home, "probe")
        probe_code, probe_output, _ = host._run(
            [
                sys.executable,
                "-c",
                PROVENANCE_PROBE,
                str(root),
                json.dumps(list(PROVENANCE_MODULES)),
            ],
            cwd=root,
            env=probe_env,
            timeout=min(30, learn_remaining()),
        )
        try:
            provenance = json.loads(probe_output) if probe_code == 0 else None
        except ValueError:
            provenance = None
        jevdrill_after = host.checkout_state(
            root, child_environment(home, "static"), expected_config=jevdrill["git_config_sha256"]
        )
        companion_after = host.checkout_state(
            companion_root,
            child_environment(home, "static"),
            expected_config=companion["git_config_sha256"],
        )
        try:
            witness = json.loads((tmp / "witness.json").read_text(encoding="utf-8"))
        except OSError, ValueError:
            witness = None
        prefixes = sorted(
            {
                (str(path), name)
                for location, name in (
                    (tmp, "<temporary>"),
                    (given.get("RUNNER_TEMP"), "<runner-temp>"),
                    (tempfile.gettempdir(), "<system-temp>"),
                    (companion_root, "<companion>"),
                    (root, "<jevdrill>"),
                    (Path.home(), "<home>"),
                )
                if location
                for path in (Path(location), Path(location).as_posix())
            },
            key=lambda item: -len(item[0]),
        )
        witness = host._redacted(witness, prefixes)
    companion_stable = host.source_digest(runtime) == companion_before
    stable = input_digest(root) == before
    duration = _now() - started
    learn_seconds = duration - host_call_seconds
    return {
        "schema_version": SCHEMA_VERSION,
        "phase": "LEARN",
        "execution_kind": "native",
        "os": platform.system(),
        "architecture": platform.machine(),
        "python_minor": f"{sys.version_info.major}.{sys.version_info.minor}",
        "python_version": platform.python_version(),
        "runner_identity": run["run_id"] or "local",
        "workflow_run": run,
        "jevdrill": jevdrill,
        "companion": {**companion, "digest": companion_before, "source_stable": companion_stable},
        "input_digest": before,
        "source_stable": stable,
        "host_call": {
            "command": host_call_normalized(
                call_launched[0] if call_launched else [], root, companion_root, tmp
            ),
            "source_sha256": hashlib.sha256(HOST_CALL_SOURCE.encode()).hexdigest(),
            "exit_code": call_code,
            "deadline_expired": call_expired,
            "environment_unchanged": host_env == given,
            "seconds": host_call_seconds,
        },
        "inherited_host": inherited,
        "learn_controls": records["learn"],
        "installed_control": records["installed"],
        "witness": witness,
        "witness_sha256": host.digest_value(witness),
        "companion_extras": records["extras"],
        "learn_static": {
            "command": ["<python>", *LEARN_STATIC],
            "exit_code": static_code,
            "output_sha256": hashlib.sha256(static_output).hexdigest(),
            "environment": sorted(static_env),
        },
        "module_provenance": {
            **(provenance if isinstance(provenance, dict) else {}),
            "environment": sorted(probe_env),
        },
        "checkouts_after": {"jevdrill": jevdrill_after, "companion": companion_after},
        "parts": {
            "host_call_seconds": host_call_seconds,
            "learn_seconds": learn_seconds,
            "learn_command_seconds": records["learn"]["duration_seconds"],
            "installed_seconds": records["installed"]["duration_seconds"],
            "extras_seconds": records["extras"]["duration_seconds"],
        },
        "duration_seconds": duration,
        "proof_cost_target_exceeded": duration > host.PROOF_COST_TARGET_SECONDS,
    }


# ---- The reduction ----------------------------------------------------------------------------

_dict, _rows, _count, _matching, _seconds, _is_digest = (
    host._dict,
    host._rows,
    host._count,
    host._matching,
    host._seconds,
    host._is_digest,
)


def control_count(node, os_name):
    """A control's exact count on `os_name`. Every LEARN control runs on all three platforms."""
    return ALL_CONTROL_COUNTS[node] if os_name in PLATFORMS else 0


def witness_errors(witness):
    """The installed control's witness, checked against itself (the held reducer's checks)."""
    if not isinstance(witness, dict) or witness.get("origin") != WITNESS_ORIGIN:
        return ["missing installed LEARN lineage observation"]
    errors = []
    groups = witness.get("observed_groups")
    if not isinstance(groups, list) or len(groups) != 2:
        return ["missing independent task observations"]
    try:
        from jevdrill.contracts import parse_contract

        for group in groups:
            parse_contract("EvidenceGroup", group)
        sources = [g["sources"][0] for g in groups]
        if any(
            g["evidence_scope"] != "observed_task_group" or g["completed_count"] != 1
            for g in groups
        ):
            errors.append("invalid applied task observation")
        runs = witness["run_observations"]
        if len(runs) != len(groups):
            errors.append("missing authoritative run observations")
        for group in groups:
            source = group["sources"][0]
            records = [r for r in runs if r["source"] == source]
            if len(records) != 1:
                errors.append("missing or unrelated authoritative run")
                continue
            record = records[0]
            argv = record["inspection_command"]
            if (
                argv[1:4] != ["-m", "jevdrill.cli", "--storage"]
                or argv[5:8] != ["inspect", "--decision-id", source["routing_decision_id"]]
                or record["inspection_exit_code"] != 0
            ):
                errors.append("wrong authoritative inspection command")
            reported = record["report_command"]
            if (
                reported[1:3]
                != [
                    "-c",
                    "import json,sys;from pathlib import Path;from jevdrill.storage import SQLiteStorage;print(json.dumps(SQLiteStorage(Path(sys.argv[1])).project_run(json.loads(sys.argv[2]),sys.argv[3])))",
                ]
                or reported[3] != argv[4]
                or reported[5] != source["execution_run_id"]
                or reported[4] != argv[9]
                or record["report_exit_code"] != 0
            ):
                errors.append("wrong authoritative report command")
            lifecycle = record["lifecycle"]
            if any(event["payload"]["kind"] != "lifecycle" for event in lifecycle):
                errors.append("wrong report payload kind")
            if (
                not lifecycle
                or len({e["event_id"] for e in lifecycle}) != len(lifecycle)
                or any(
                    e[k] != source[k]
                    for e in lifecycle
                    for k in ("task_id", "routing_decision_id", "execution_run_id")
                )
                or not any(e["payload"]["event_type"] == "completed" for e in lifecycle)
            ):
                errors.append("missing or unrelated lifecycle reports")
            applied = [
                e["payload"]["applied_plan_id"]
                for e in lifecycle
                if e["payload"]["applied_plan_id"] is not None
            ]
            verified = bool(applied) and all(p == record["selected_plan_id"] for p in applied)
            expected_configuration = (
                group["conditions"]["selected_configuration"] if verified else "unknown"
            )
            reason = (
                "reported_selected_plan"
                if verified
                else "different_plan"
                if applied
                else "not_reported"
            )
            if (
                group["conditions"]["applied_configuration"] != expected_configuration
                or group["conditions"]["applied_configuration_reason"] != reason
                or group["applied_unknown_count"] != int(not verified)
            ):
                errors.append("unsupported applied configuration alternative")
        if (
            sources[0]["discovery_ref"] is None
            or sources[0]["discovery_ref"] != sources[1]["discovery_ref"]
            or len({s["task_id"] for s in sources}) != 2
            or len({s["routing_decision_id"] for s in sources}) != 2
            or len({s["execution_run_id"] for s in sources}) != 2
        ):
            errors.append("unlinked or reused task identities")
        if len({g["conditions"]["selected_model"] for g in groups}) != 2:
            errors.append("missing independent task constraints")
        required = {
            "planning.build_launch_request",
            "planning.build_launch_spec",
            "planning.executor",
            "task.build_launch_request",
            "task.build_launch_spec",
            "task.executor",
        }
        if not required <= set(witness["construction_events"]):
            errors.append("missing production host construction")
        commands = witness["commands"]
        if [r["control"] for r in commands] != [
            "record_task",
            "record_task",
            "analyze_observations",
            "missing_discovery_ref",
            "forged_discovery_ref",
            "whole_skill_claim",
            "delete_objective",
            "deleted_objective_analysis",
        ]:
            errors.append("missing control-specific installed faults")
        for index in (0, 1):
            bound = [s for s in sources if s["task_id"] == commands[index]["lineage"]["task_id"]]
            if len(bound) != 1 or commands[index]["lineage"] != {
                k: bound[0][k] for k in ("task_id", "routing_decision_id", "discovery_ref")
            }:
                errors.append("installed record lineage mismatch")
        first = next(s for s in sources if s["task_id"] == commands[0]["lineage"]["task_id"])
        if (
            commands[3]["lineage"]["task_id"] != first["task_id"]
            or commands[3]["lineage"]["routing_decision_id"] != first["routing_decision_id"]
            or commands[3]["lineage"]["discovery_ref"] is not None
        ):
            errors.append("missing entered missing-link fault")
        forged = commands[4]["lineage"]
        if (
            forged["task_id"] != first["task_id"]
            or forged["routing_decision_id"] != first["routing_decision_id"]
            or forged["discovery_ref"] != dict(first["discovery_ref"], trace_digest="0" * 64)
        ):
            errors.append("missing entered forged-link fault")
        if commands[5]["claim_scope"] != "whole_skill":
            errors.append("missing entered whole-skill fault")
        deletion = commands[6]["command"]
        if (
            deletion[deletion.index("--work-objective-id") + 1]
            != sources[0]["discovery_ref"]["work_objective_id"]
        ):
            errors.append("wrong deleted objective")
        if [r["response_status"] for r in commands] != [
            "recorded",
            "recorded",
            "updated",
            "invalid",
            "invalid",
            "invalid",
            "deleted",
            "not_due",
        ]:
            errors.append("missing entered installed denial commands")
        for index, record in enumerate(commands):
            argv = record["command"]
            if (
                argv[1:4] != ["-m", "jevdrill.cli", "--storage"]
                or argv[5] != ("delete-discovery" if index == 6 else "analyze")
                or record["exit_code"] != (2 if 3 <= index <= 5 else 0)
            ):
                errors.append("wrong installed command or outcome")
        if (
            witness["deleted_groups"] != []
            or witness["performance_claims"] != "insufficient_evidence"
        ):
            errors.append("unsupported learning claim or deletion")
    except KeyError, TypeError, ValueError, IndexError, StopIteration, AttributeError:
        errors.append("malformed installed lineage observations")
    return errors


def _list_id(value):
    """An id as the extras' JUnit names it: HOST's test-id shape, whose parameter may be empty
    (`test_contention_preserves_bytes_and_offset[]` at the pin)."""
    if not isinstance(value, str):
        return False
    base, bracket, rest = value.partition("[")
    return bool(host._TEST_ID.fullmatch(base)) and (not bracket or rest.endswith("]"))


def extra_list(root, os_name):
    """SL-5's expected-test list for `os_name`: None while it is not on `main`, else its ids.

    A list names the repository, commit and platform and holds unique ids; anything else in its
    place is malformed and raises ValueError."""
    path = root / "evidence/HOST/companion" / f"extra-{os_name}.json"
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    handoff = host._handoff(root)
    ids = value.get("ids") if isinstance(value, dict) else None
    if (
        not isinstance(value, dict)
        or set(value) != {"repository", "commit", "platform", "ids"}
        or value["repository"] != handoff["repository"]
        or value["commit"] != handoff["commit"]
        or value["platform"] != os_name
        or not isinstance(ids, list)
        or not ids
        or not all(_list_id(i) for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError(f"malformed expected-test list for {os_name}")
    return sorted(ids)


def missing_lists(root):
    """The platforms with no expected-test list on `main` (declared change 8)."""
    return sorted(name for name in PLATFORMS if extra_list_or_error(root, name) == "missing")


def extra_list_or_error(root, os_name):
    try:
        ids = extra_list(root, os_name)
    except OSError, ValueError, KeyError, TypeError:
        return "malformed"
    return "missing" if ids is None else ids


def _command_errors(record, kind, expected):
    errors = []
    if not isinstance(record, dict) or not record:
        return [f"missing LEARN {kind} record"]
    command = record.get("command")
    if command != expected or record.get("command_sha256") != host.digest_value(expected):
        errors.append(f"LEARN {kind} command differs from the verifier's")
    if type(record.get("exit_code")) is not int or record["exit_code"] != 0:
        errors.append(f"LEARN {kind} command failed")
    if record.get("deadline_expired") is not False:
        errors.append(f"LEARN {kind} command reached LEARN's bound")
    rows, well_formed = _rows(record.get("assertions"), "node_id")
    if not well_formed or record.get("assertions_sha256") != host.digest_value(
        record.get("assertions")
    ):
        errors.append(f"malformed LEARN {kind} assertions")
    ids = [row["node_id"] for row in rows]
    if len(set(ids)) != len(ids):
        errors.append(f"an id appears twice in LEARN's {kind} command")
    shape = _list_id if kind == "extras" else host._TEST_ID.fullmatch
    if any(not shape(i) for i in ids):
        errors.append(f"malformed id in LEARN's {kind} command")
    errors.extend(
        f"failed or skipped test in LEARN's {kind} command: " + row["node_id"]
        for row in rows
        if row["outcome"] != "passed"
    )
    errors.extend(environment_errors(record.get("environment"), kind))
    return errors


def _source_errors(sources, os_name):
    """Each control counted exactly, from its one stated source; none found in another."""
    errors = []
    found = {name: {row["node_id"] for row in rows} for name, rows in sources.items()}
    for a, b in ((HOST_CALL, LEARN), (HOST_CALL, INSTALLED), (LEARN, INSTALLED)):
        errors.extend("a test ran in two commands: " + node for node in sorted(found[a] & found[b]))
    for node in ALL_CONTROL_COUNTS:
        source = control_source(node)
        own = sources[source]
        elsewhere = [
            row for name, rows in sources.items() if name != source for row in _matching(rows, node)
        ]
        if elsewhere:
            errors.append("control counted from two sources: " + node)
        if _count(own, "node_id", node) != control_count(node, os_name) or elsewhere:
            errors.append("LEARN control count not exact: " + node)
        if any(row["outcome"] != "passed" for row in _matching(own, node) + elsewhere):
            errors.append("failed or skipped LEARN control: " + node)
    return errors


def _host_call_command_errors(route_rows, host_rows):
    """Inside the HOST call a control is counted from the one command that selects its file, the
    ROUTE collector's or HOST's own. A row of it under the other command is rejected, whatever
    the two commands together count."""
    paths = route_call_paths()
    errors = []
    for node in ALL_CONTROL_COUNTS:
        if control_source(node) != HOST_CALL:
            continue
        other = host_rows if _selected(node.split("::")[0], paths) else route_rows
        if _matching(other, node):
            errors.append(
                "HOST-call control recorded under the command that does not select its file: "
                + node
            )
    return errors


def _time_errors(manifest, inherited):
    """The total, the HOST call's interval and LEARN's part, on the collection's one clock."""
    errors = []
    duration = manifest.get("duration_seconds")
    total_valid = _seconds(duration) and duration > 0
    if not total_valid:
        errors.append("no valid collection duration")
    elif manifest.get("proof_cost_target_exceeded") is not (
        duration > host.PROOF_COST_TARGET_SECONDS
    ):
        errors.append("misreported five-minute proof-cost flag")
    parts = manifest.get("parts")
    keys = {"host_call_seconds", "learn_seconds", "learn_command_seconds"}
    keys |= {"installed_seconds", "extras_seconds"}
    if (
        not isinstance(parts, dict)
        or set(parts) != keys
        or not all(_seconds(value) for value in parts.values())
    ):
        return [*errors, "missing or malformed part time"]
    call, learn = parts["host_call_seconds"], parts["learn_seconds"]
    if call > host.TOTAL_LIMIT_SECONDS:
        errors.append(f"HOST call over {host.TOTAL_LIMIT_SECONDS} seconds")
    if learn > LEARN_BOUND_SECONDS:
        errors.append(f"LEARN part over {LEARN_BOUND_SECONDS} seconds")
    if total_valid and abs(call + learn - duration) > host.PARTS_SUM_TOLERANCE:
        errors.append("parts do not sum to the total")
    if _dict(manifest.get("host_call")).get("seconds") != call:
        errors.append("the HOST call's interval is not its part")
    inner = _dict(inherited).get("duration_seconds")
    if not _seconds(inner) or call < inner:
        errors.append("HOST call shorter than the HOST receipt's own collection")
    elif call - inner > HOST_CALL_OVERHEAD_SECONDS:
        errors.append(
            "the HOST call outlasts the HOST receipt's own collection by more than "
            f"{HOST_CALL_OVERHEAD_SECONDS} seconds"
        )
    children = [parts[k] for k in ("learn_command_seconds", "installed_seconds", "extras_seconds")]
    for key, record in (
        ("learn_command_seconds", "learn_controls"),
        ("installed_seconds", "installed_control"),
        ("extras_seconds", "companion_extras"),
    ):
        if _dict(manifest.get(record)).get("duration_seconds") != parts[key]:
            errors.append(f"{key} disagrees with its command's record")
    if sum(children) > learn + host.PARTS_SUM_TOLERANCE:
        errors.append("LEARN's command times exceed LEARN's part")
    return errors


def _platform_errors(manifest, identity, root, reference, handoff):
    errors = []
    os_name = identity[0]
    run = _dict(reference.get("run"))
    schema = manifest.get("schema_version")
    if (
        manifest.get("phase") != "LEARN"
        or schema != SCHEMA_VERSION
        or manifest.get("execution_kind") != "native"
    ):
        errors.append("unsupported LEARN receipt")
    if type(schema) is int and 0 < schema < SCHEMA_VERSION:
        return [*errors, f"LEARN receipt of an old shape (schema {schema})"]
    if manifest.get("input_digest") != reference.get("input_digest"):
        errors.append("stale LEARN input digest")
    if manifest.get("source_stable") is not True:
        errors.append("LEARN inputs changed during collection")
    workflow = _dict(manifest.get("workflow_run"))
    if (
        not run.get("run_id")
        or workflow.get("run_id") != run.get("run_id")
        or not isinstance(workflow.get("run_attempt"), str)
        or not workflow["run_attempt"]
        or workflow.get("run_attempt") != run.get("run_attempt")
        or workflow.get("repository") != run.get("repository")
        or manifest.get("runner_identity") != run.get("run_id")
    ):
        errors.append("receipt is not from this workflow run")
    if not isinstance(manifest.get("architecture"), str) or not manifest["architecture"]:
        errors.append("missing or malformed architecture")
    if host._version_minor(manifest.get("python_version")) != identity[1]:
        errors.append("Python version disagrees with the receipt's minor")
    jevdrill, expected = _dict(manifest.get("jevdrill")), _dict(reference.get("jevdrill"))
    if (
        not expected.get("commit")
        or jevdrill.get("commit") != expected.get("commit")
        or jevdrill.get("repository") != run.get("repository")
        or jevdrill.get("clean") is not True
    ):
        errors.append("jevdrill checkout is not the reduced commit, or was not clean")
    companion = _dict(manifest.get("companion"))
    if (
        companion.get("repository") != handoff.get("repository")
        or companion.get("commit") != handoff.get("commit")
        or companion.get("clean") is not True
    ):
        errors.append("companion checkout is not the handoff's clean commit")
    if (
        companion.get("digest") != _dict(reference.get("companion")).get("digest")
        or companion.get("source_stable") is not True
    ):
        errors.append("companion sources differ from the reducer's or changed during collection")
    after = _dict(manifest.get("checkouts_after"))
    for before, later in ((jevdrill, after.get("jevdrill")), (companion, after.get("companion"))):
        later = _dict(later)
        if (
            any(later.get(key) != before.get(key) for key in ("repository", "commit", "clean"))
            or later.get("clean") is not True
        ):
            errors.append("a checkout changed or was left unclean by the collection")
        if not _is_digest(before.get("git_config_sha256")) or later.get(
            "git_config_sha256"
        ) != before.get("git_config_sha256"):
            errors.append("a checkout's git configuration changed during the collection")
    # The HOST call: HOST's own collector, unmodified, from the step's environment.
    call = _dict(manifest.get("host_call"))
    if (
        call.get("command") != list(HOST_CALL_COMMAND)
        or call.get("source_sha256") != hashlib.sha256(HOST_CALL_SOURCE.encode()).hexdigest()
    ):
        errors.append("the HOST call differs from HOST's own collector call")
    if call.get("environment_unchanged") is not True:
        errors.append("the HOST call started from a changed environment")
    if (
        type(call.get("exit_code")) is not int
        or call["exit_code"] != 0
        or call.get("deadline_expired") is not False
    ):
        errors.append("HOST call failed or was stopped by the collector's watchdog")
    inherited = manifest.get("inherited_host")
    if not isinstance(inherited, dict) or not inherited:
        errors.append("missing inherited HOST receipt")
        inherited = {}
    elif (inherited.get("os"), inherited.get("python_minor")) != identity:
        errors.append("inherited HOST receipt is of another platform")
    route_rows, _ = _rows(_dict(inherited.get("route_regressions")).get("assertions"), "node_id")
    host_rows, _ = _rows(_dict(inherited.get("host_controls")).get("assertions"), "node_id")
    sources = {
        HOST_CALL: route_rows + host_rows,
        LEARN: _rows(_dict(manifest.get("learn_controls")).get("assertions"), "node_id")[0],
        INSTALLED: _rows(_dict(manifest.get("installed_control")).get("assertions"), "node_id")[0],
    }
    commands = expected_commands(os_name)
    for kind, key in (("learn", "learn_controls"), ("installed", "installed_control")):
        errors.extend(_command_errors(manifest.get(key), kind, commands[kind]))
    errors.extend(_source_errors(sources, os_name))
    errors.extend(_host_call_command_errors(route_rows, host_rows))
    if [row["node_id"] for row in sources[INSTALLED]] != [INSTALLED_CONTROL]:
        errors.append("the installed command ran other than the installed control")
    if manifest.get("witness_sha256") != host.digest_value(manifest.get("witness")):
        errors.append("learning observation digest mismatch")
    errors.extend(witness_errors(manifest.get("witness")))
    extras = manifest.get("companion_extras")
    errors.extend(_command_errors(extras, "extras", commands["extras"]))
    extra_rows, _ = _rows(_dict(extras).get("assertions"), "node_id")
    # With or without a list: each file the command names gave at least one collected id.
    collected = {row["node_id"].split("::")[0] for row in extra_rows}
    errors.extend(
        "the extras collected no test from " + name
        for name in extra_files(os_name)
        if name not in collected
    )
    listed = extra_list_or_error(root, os_name)
    if listed == "malformed":
        errors.append("malformed expected-test list")
    elif listed != "missing" and sorted(row["node_id"] for row in extra_rows) != listed:
        errors.append("the extras' ids differ from the expected-test list")
    static = _dict(manifest.get("learn_static"))
    if (
        static.get("command") != commands["static"]
        or type(static.get("exit_code")) is not int
        or static["exit_code"] != 0
        or not _is_digest(static.get("output_sha256"))
    ):
        errors.append("failed or wrong LEARN static check")
    errors.extend(environment_errors(static.get("environment"), "static"))
    provenance = _dict(manifest.get("module_provenance"))
    modules = _dict(provenance.get("modules"))
    for name in PROVENANCE_MODULES:
        path = root / "src/jevdrill" / (name.replace(".", "/") + ".py")
        if modules.get(name) != hashlib.sha256(host._text_bytes(path)).hexdigest():
            errors.append("wrong installed module origin: " + name)
    if provenance.get("source_root_matches") is not True:
        errors.append("LEARN modules loaded from outside the checkout")
    errors.extend(environment_errors(provenance.get("environment"), "probe"))
    errors.extend(_time_errors(manifest, inherited))
    return errors


# The limits evidence/LEARN/coverage.json states beside their rows (LEARN SL-4 scope note,
# requirement 8), each with its issues. The text is the record's; the issues are bound here.
REQUIRED_LIMITS = {
    "EC-LEARN-2/yields-to-interactive-work": ["Consiliency/jevdrill#136"],
    "EC-LEARN-3/one-year-expiry-notices": ["Consiliency/jevdrill#139"],
    "EC-LEARN-3/deletion-propagation": ["Consiliency/jevdrill#154", "Consiliency/jevdrill#21"],
}


def coverage_record():
    """evidence/LEARN/coverage.json's verifier-owned fields, as these constants make them."""
    return {
        "controls": {
            node: {
                "source": control_source(node),
                "counts": {p: control_count(node, p) for p in PLATFORMS},
            }
            for node in ALL_CONTROL_COUNTS
        },
        "gate_controls": list(GATE_CONTROL_COUNTS),
        "extras": {
            "files": list(EXTRA_FILES),
            "windows_files": list(WINDOWS_EXTRA_FILES),
            "lists": "evidence/HOST/companion/extra-<platform>.json",
        },
    }


def _clause_row_errors(clauses):
    if not isinstance(clauses, dict) or set(clauses) != set(CLAUSES):
        return ["LEARN clause coverage disagrees with the verifier"]
    errors = []
    for name, (criterion, status, nodes) in CLAUSES.items():
        row = _dict(clauses[name])
        if [row.get("criterion"), row.get("status"), row.get("controls")] != [
            criterion,
            status,
            list(nodes),
        ]:
            errors.append("LEARN clause coverage disagrees with the verifier: " + name)
        limits = row.get("limits", [])
        issues = sorted(
            issue
            for limit in (limits if isinstance(limits, list) else [None])
            for issue in (_dict(limit).get("issues") or [None])
        )
        if (
            not isinstance(limits, list)
            or not all(isinstance(_dict(limit).get("limit"), str) for limit in limits)
            or issues != sorted(REQUIRED_LIMITS.get(name, []))
        ):
            errors.append("LEARN coverage misstates a clause's limits: " + name)
    return errors


SPEC_DELTA = {
    "schema": "spec_delta_closeout.v1",
    "phase": "LEARN",
    "decision": "no_spec_delta",
    "roadmap_text_amended": True,
    "roadmap_text_amended_for": ["EC-LEARN-2", "EC-LEARN-3", "EC-LEARN-4", "EC-LEARN-5"],
    "target_surfaces": ["learning/retention contracts"],
    "evidence_paths": ["evidence/LEARN/spec-delta.json"],
    "redaction_posture": "metadata_only",
    "missing_or_malformed_evidence": {"blocker_class": "contract_bug", "repair": "non_human"},
}


def amendment_held(roadmap):
    """Whether the roadmap's text holds the amendment's passage: once, whole, standing alone, in
    its section and outside an HTML comment. A tripwire for a roadmap changed without this
    verifier; it cannot show that the passage is in force."""
    lines = roadmap.split("\n")
    found = [index for index, line in enumerate(lines) if line.startswith(AMENDMENT_OPENING)]
    if len(found) != 1:
        return False
    start, end = found[0], found[0] + 8
    passage = "\n".join(lines[start:end]) + "\n"
    if hashlib.sha256(passage.encode("utf-8")).hexdigest() != AMENDMENT_SHA256:
        return False
    if start == 0 or lines[start - 1] != "" or lines[end : end + 1] != [""]:
        return False
    if [line for line in lines[:start] if line.startswith("## ")][-1:] != ["## Execution Notes"]:
        return False
    _, opened, after = "\n".join(lines[:start]).rpartition("<!--")
    return not opened or "-->" in after


def deferral_errors(root):
    """A clause is deferred only while the roadmap at `root` holds the amendment's passage."""
    try:
        roadmap = (root / "specs/phase-plans-v1.md").read_text(encoding="utf-8")
    except OSError, ValueError:
        roadmap = ""
    if amendment_held(roadmap):
        return []
    return ["clause deferred without the roadmap's words: " + name for name in deferred()]


def coverage_errors(root):
    errors = deferral_errors(root)
    try:
        coverage = json.loads((root / "evidence/LEARN/coverage.json").read_text(encoding="utf-8"))
        if (
            coverage.get("schema_version") != 2
            or coverage.get("phase") != "LEARN"
            or {key: coverage.get(key) for key in coverage_record()} != coverage_record()
        ):
            errors.append("LEARN coverage record disagrees with the verifier")
        errors.extend(_clause_row_errors(coverage.get("clauses")))
    except OSError, ValueError, AttributeError, TypeError:
        errors.append("missing or malformed LEARN coverage record")
    try:
        delta = json.loads((root / "evidence/LEARN/spec-delta.json").read_text(encoding="utf-8"))
        if (
            not isinstance(delta, dict)
            or {key: delta.get(key) for key in SPEC_DELTA} != SPEC_DELTA
            or delta.get("closeout_status") not in host.CLOSEOUT_STATUSES
        ):
            errors.append("malformed LEARN spec-delta")
    except OSError, ValueError:
        errors.append("malformed LEARN spec-delta")
    return errors


def clause_errors():
    errors = []
    for name, (criterion, status, nodes) in sorted(CLAUSES.items()):
        if status not in CLAUSE_STATUSES or not name.startswith(criterion + "/"):
            errors.append("clause with an unknown status or criterion: " + name)
        elif status == COVERED and (not nodes or any(n not in CONTROL_COUNTS for n in nodes)):
            errors.append("clause covered with no control bound: " + name)
        elif status == NOT_COVERED and nodes:
            errors.append("clause not covered but bound to a control: " + name)
        elif status == DEFERRED and name != DEFERRED_CLAUSE:
            errors.append("clause that may not be deferred: " + name)
        elif status == DEFERRED and nodes:
            errors.append("clause deferred but bound to a control: " + name)
    if set(CONTROL_COUNTS) != {n for _c, _s, nodes in CLAUSES.values() for n in nodes}:
        errors.append("a control is bound to no clause")
    return errors


def not_covered():
    return sorted(name for name, (_c, status, _n) in CLAUSES.items() if status == NOT_COVERED)


def deferred():
    return sorted(name for name, (_c, status, _n) in CLAUSES.items() if status == DEFERRED)


def receipt_errors(manifests, reference, root=ROOT, *, required_platforms=None, names=None):
    """(LEARN's errors, the inherited HOST reduction's errors) for these receipts."""
    errors, inherited_errors = [], []
    try:
        handoff = host._handoff(root)
    except OSError, ValueError:
        handoff = {}
        errors.append("missing or malformed handoff record")
    reference = _dict(reference)
    if not _dict(reference.get("run")).get("run_id") or not _dict(reference.get("run")).get(
        "run_attempt"
    ):
        errors.append("reduction outside a workflow run")
    companion = _dict(reference.get("companion"))
    if (
        companion.get("repository") != handoff.get("repository")
        or companion.get("commit") != handoff.get("commit")
        or companion.get("clean") is not True
    ):
        errors.append("reducer's companion checkout is not the handoff's clean commit")
    seen = set()
    for index, manifest in enumerate(manifests):
        name = names[index] if names is not None and index < len(names) else None
        if isinstance(manifest, host.UnreadableReceipt):
            errors.append(f"unreadable LEARN receipt {name or index}: {manifest.reason}")
            continue
        if not isinstance(manifest, dict):
            errors.append("malformed LEARN receipt")
            continue
        identity = (manifest.get("os"), manifest.get("python_minor"))
        if not all(isinstance(part, str) for part in identity):
            errors.append("malformed platform identity")
            continue
        if identity not in MATRIX or identity in seen:
            errors.append("unexpected or duplicate platform")
        seen.add(identity)
        if host.nesting_depth(manifest) > host.MAX_RECEIPT_DEPTH:
            errors.append(f"{identity[0]}: malformed receipt (nesting too deep)")
            continue
        if name is not None and name != f"{identity[0]}-{identity[1]}.json":
            errors.append(f"{identity[0]}: receipt file {name} names another platform")
        if "collection_error" in manifest:
            message = manifest["collection_error"]
            errors.append(
                f"{identity[0]}: collection failed: "
                + (message if isinstance(message, str) else "malformed collection error")
            )
            continue
        try:
            errors.extend(
                f"{identity[0]}: {error}"
                for error in _platform_errors(manifest, identity, root, reference, handoff)
            )
        except host.MALFORMED as error:
            errors.append(f"{identity[0]}: malformed receipt ({type(error).__name__})")
        inherited = manifest.get("inherited_host")
        try:
            found = host.receipt_errors(
                [inherited if isinstance(inherited, dict) and inherited else None],
                _dict(reference.get("host")),
                root,
                required_platforms={identity},
            )
        except host.MALFORMED as error:
            found = [f"malformed inherited receipt ({type(error).__name__})"]
        inherited_errors.extend(f"{identity[0]}: {error}" for error in found)
    required = MATRIX if required_platforms is None else required_platforms
    errors.extend(f"missing {name}/Python {minor}" for name, minor in sorted(required - seen))
    errors.extend(coverage_errors(root))
    errors.extend(clause_errors())
    return sorted(set(errors)), sorted(set(inherited_errors))


def reference_state(root, companion_root):
    """What the reducer checks receipts against, and HOST's own reference for the HOST part."""
    host_reference = host.reference_state(root, companion_root)
    runtime = companion_root / "phase-loop-runtime"
    return {
        "input_digest": input_digest(root),
        "jevdrill": host_reference["jevdrill"],
        "companion": {
            **{k: host_reference["companion"].get(k) for k in ("repository", "commit", "clean")},
            "digest": host.source_digest(runtime) if runtime.is_dir() else None,
        },
        "run": host_reference["run"],
        "host": host_reference,
    }


def verdict(manifests, reference, root=ROOT, *, names=None):
    errors, inherited_errors = receipt_errors(manifests, reference, root, names=names)
    lists = missing_lists(root)
    gaps = not_covered()
    host_gaps = host.not_covered()
    blocked = bool(errors or inherited_errors or lists or gaps or host_gaps)
    return {
        "schema_version": 1,
        "phase": "LEARN",
        "status": "blocked" if blocked else "passed",
        # The controls only: a missing list or a clause not covered does not change it.
        "controls_passed": not errors and not inherited_errors,
        "errors": errors,
        "missing_lists": lists,
        "not_covered": gaps,
        # Not covered either, and not blocking: the roadmap's amendment defers it.
        "deferred": deferred(),
        # Of the HOST part, only what its reduction found in this run: no HOST status, no gate.
        "inherited_host_reduction": {
            "errors": inherited_errors,
            "not_covered": host_gaps,
            "companion": {
                key: _dict(reference.get("companion")).get(key) for key in ("repository", "commit")
            },
        },
        "proof_cost_over_five_minutes": sorted(
            item["os"]
            for item in manifests
            if isinstance(item, dict)
            and isinstance(item.get("os"), str)
            and item.get("proof_cost_target_exceeded") is True
        ),
        "input_digest": reference.get("input_digest"),
        "jevdrill": {
            key: _dict(reference.get("jevdrill")).get(key) for key in ("repository", "commit")
        },
        "companion": {
            key: _dict(reference.get("companion")).get(key)
            for key in ("repository", "commit", "digest")
        },
        "run": reference.get("run"),
        "platforms": sorted(
            item["os"]
            for item in manifests
            if isinstance(item, dict) and isinstance(item.get("os"), str)
        ),
        "produced_if_gates": [] if blocked else ["IF-0-LEARN-1"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-harness", type=Path)
    parser.add_argument("--local-only", action="store_true")
    parser.add_argument("--reduce-only", action="store_true")
    args = parser.parse_args(argv)
    if args.agent_harness is None:
        parser.error("Explicit --agent-harness PATH is required")
    companion_root = Path(args.agent_harness).resolve()
    platforms = OUTPUT / "platforms"
    platforms.mkdir(parents=True, exist_ok=True)
    identity = (platform.system(), f"{sys.version_info.major}.{sys.version_info.minor}")
    current = None
    if not args.reduce_only:
        path = platforms / f"{identity[0]}-{identity[1]}.json"
        try:
            current = collect(ROOT, companion_root)
        except host.CollectionError as error:
            print(f"LEARN collection failed: {error}", file=sys.stderr, flush=True)
            failed = {
                "schema_version": SCHEMA_VERSION,
                "phase": "LEARN",
                "os": identity[0],
                "python_minor": identity[1],
                "collection_error": str(error),
            }
            path.write_text(json.dumps(failed, indent=2) + "\n", encoding="utf-8")
            return 1
        path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    reference = reference_state(ROOT, companion_root)
    if args.local_only:
        errors, inherited = receipt_errors(
            [current], reference, ROOT, required_platforms={identity}
        )
        print(json.dumps({"local_errors": errors, "inherited_errors": inherited}, indent=2))
        return int(bool(errors or inherited))
    receipts = host.read_receipts(platforms)
    report = verdict(
        [value for _, value in receipts], reference, ROOT, names=[name for name, _ in receipts]
    )
    (OUTPUT / "verification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
