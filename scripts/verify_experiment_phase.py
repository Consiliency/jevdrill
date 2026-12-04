"""Collect one native EXPERIMENT receipt, reduce one run's receipts, or run the runtime proof.

A receipt is collected on a hosted runner of one `experiment-phase.yml` run. In a fixed order it
holds one unmodified call of the LEARN collector, started from the environment the workflow step
gave this collector, and then EXPERIMENT's own part: its command over the plan's controls that the
LEARN call does not run, a static check and a provenance probe, each in a child of its own with
LEARN's allowlisted environment. The LEARN call keeps LEARN's own bounds; EXPERIMENT's part has
its own. The runtime job's command hands `prove` of `scripts/verify_development_runtime.py` this
verifier's input digest. The reduction reads three native receipts and the runtime job's receipt
of the run it is part of, reports LEARN's reduction apart from its own, and reports every clause
of the plan's tables as covered, not covered or deferred. Its verdict is `blocked` by design.

Every LEARN, HOST and ROUTE count, total, bound and path is loaded from their verifiers.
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "evidence/EXPERIMENT"
_learn_spec = importlib.util.spec_from_file_location(
    "experiment_inherited_learn", ROOT / "scripts/verify_learn_phase.py"
)
learn = importlib.util.module_from_spec(_learn_spec)
_learn_spec.loader.exec_module(learn)
host = learn.host
route = host.route
_runtime_spec = importlib.util.spec_from_file_location(
    "experiment_development_runtime", ROOT / "scripts/verify_development_runtime.py"
)
runtime_verifier = importlib.util.module_from_spec(_runtime_spec)
_runtime_spec.loader.exec_module(runtime_verifier)

SCHEMA_VERSION = 2
MATRIX = learn.MATRIX
PLATFORMS = learn.PLATFORMS
MAIN_REF = "refs/heads/main"
# This verifier's own figures, each stated once (the plan's "The verifier"; SL-4a's scope).
EXPERIMENT_BOUND_SECONDS = 600  # EXPERIMENT's part: everything outside the LEARN call.
MAX_LEARN_CALL_WATCHDOG_GRACE_SECONDS = 120  # The president's cap on the grace below.
LEARN_CALL_OVERHEAD_SECONDS = 60  # Not measured on a hosted runner; see below.
# How long the LEARN collector may run past its own limits before the watchdog stops it: the
# wait for the HOST call's child once LEARN's watchdog has killed it, the wait for the one LEARN
# child running when LEARN's part reaches its bound (each child after it is not started), and
# then LEARN's reads of the checkouts, the witness and the digests. A call the watchdog stopped
# is a rejection.
LEARN_CALL_WATCHDOG_GRACE_SECONDS = (
    2 * host.KILLED_CHILD_WAIT_SECONDS + learn.HOST_AFTER_DEADLINE_READS_SECONDS
)
LEARN_CALL_WATCHDOG_SECONDS = (
    host.TOTAL_LIMIT_SECONDS
    + learn.HOST_CALL_WATCHDOG_GRACE_SECONDS
    + learn.LEARN_BOUND_SECONDS
    + LEARN_CALL_WATCHDOG_GRACE_SECONDS
)
# The longest the LEARN call may last by LEARN's own bounds.
LEARN_CALL_BOUND_SECONDS = host.TOTAL_LIMIT_SECONDS + learn.LEARN_BOUND_SECONDS
# LEARN_CALL_OVERHEAD_SECONDS: how much longer than the LEARN receipt's own collection the LEARN
# call may be (its interpreter's start, loading three verifiers, writing the receipt, stopping
# the call's process tree). The reducer rejects a longer call, so that no more of EXPERIMENT's
# time than this can be reported inside the LEARN call.

EXPERIMENT_STATIC = (
    "-m",
    "ruff",
    "check",
    "tests/experiments",
    "tests/promotion",
    "scripts/verify_experiment_phase.py",
    "scripts/verify_development_runtime.py",
    "scripts/verify_calibration_benchmark.py",
    "scripts/verify_discovery_calibration.py",
)
# Module provenance: the modules the plan's controls reach, as the tag's verifier named them.
PROVENANCE_MODULES = (
    "application",
    "cli",
    "contracts",
    "storage",
    "experiments",
    "analysis",
    "evaluation",
    "routing",
    "integrations.development",
    "integrations.experiments",
)

_AE = "tests/application/test_experiments.py::"
_SE = "tests/storage/test_experiments.py::"
_EL = "tests/experiments/test_experiment_limits.py::"
_EX = "tests/experiments/test_execution.py::"
_CE = "tests/cli/test_experiments.py::"
_DEV = "tests/experiments/test_development.py::"
_GR = "tests/experiments/test_development_grader.py::"
_RE = "tests/promotion/test_recorded_evidence.py::"
_LC = "tests/promotion/test_lifecycle.py::"
_PE = "tests/evaluation/test_policy_evaluation.py::"
_PL = "tests/promotion/test_policy_limits.py::"
_DC = "tests/verification/test_discovery_calibration.py::"
_EP = "tests/experiments/test_evidence_proposals.py::"
_EPL = "tests/experiments/test_evidence_proposal_limits.py::"
_OW = "tests/experiments/test_opt_out_withdrawal.py::"
_LIM = "tests/application/test_learning_limits.py::"
_BD = "tests/contracts/test_boundaries.py::"
_JU = "tests/experiments/test_development_judge.py::"
_RS = "tests/experiments/test_development_reservation.py::"
_DR = "tests/verification/test_development_runtime.py::"
_V = "tests/verification/test_experiment_phase.py::"

_QUEUE = _AE + "test_queue_survives_restart_deduplicates_and_counts_distinct_tasks"
_PRIORITY = _AE + "test_queue_priority_and_scope_isolation"
_SELF_AUTHORIZE = _AE + "test_proposal_cannot_self_authorize"
_FLOAT_REFUSED = _AE + "test_a_rank_or_cost_written_as_a_float_is_refused_and_nothing_stored"
_FLOAT_LISTED = _AE + "test_a_stored_rank_or_cost_written_as_a_float_is_listed_as_an_integer"
_RECURRENCE = _SE + "test_opted_out_equivalent_recurrence_cannot_increase_priority"
_OPTING_OUT = _SE + "test_task_opting_out_after_it_was_counted_leaves_the_count_and_the_score"
_RESOLVED_SETTINGS = _SE + "test_resolved_settings_disable_even_an_enabled_grant"
_SETTINGS_OPT_OUT = _SE + "test_settings_opt_out_after_admission_prevents_dispatch"
_GRANT_SCOPE = _SE + "test_all_grant_scope_fields_bind_admission"
_OPT_OUT_LOWERS = _SE + "test_opt_out_lowers_a_proposal_in_the_order"
_LEAVES_LIST = _SE + "test_proposal_leaves_the_list_when_every_counted_task_opted_out"
_FIRST_PROPOSER = _SE + "test_first_proposer_opting_out_takes_the_proposal_off_the_list"
_EQUAL_AFRESH = _SE + "test_equal_proposal_is_recorded_afresh_when_the_first_proposer_opted_out"
_WITHDRAWN = _SE + "test_withdrawn_proposal_does_not_return_through_an_equal_proposal"
_EACH_FACTOR = _EL + "test_order_follows_each_factor_alone"
_STATED_COUNTS = _EL + "test_stated_counts_bound_plans_and_admissions"
_ABOVE_AUTHORITY = _EL + "test_each_compute_or_time_limit_above_authority_is_refused"
_HOST_MEMORY = _EL + "test_host_memory_below_the_stated_limit_is_refused"
_DAILY_CAP = _EL + "test_daily_cap_alone_today_and_tomorrow"
_MISSING_LIMIT = _EL + "test_proposal_missing_a_limit_stores_nothing"
_MISSING_CAP = _EL + "test_admission_missing_a_cap_reserves_nothing"
_IMMEDIATE_DEADLINE = _EL + "test_immediate_mode_sends_nothing_after_the_deadline"
_INTERNAL_READINESS = _EL + "test_internal_readiness_needs_container_and_no_network"
_PREPARE_REFUSED = _EL + "test_prepare_refused_without_a_container_runtime"
_LEAVES_ANOTHER = _EL + "test_regression_leaves_another_task_group_active"
_ORDERS_NOTHING = _EL + "test_policy_orders_nothing_for_another_objective"
_DENIALS = _EX + "test_authority_denials_never_dispatch_or_reserve"
_NO_AUTHORITY = _EX + "test_default_has_no_authority_or_runner"
_READINESS = _EX + "test_current_host_readiness_required"
_SPEND = _EX + "test_spend_reservations_survive_deletion_and_daily_rollover"
_RECHECK = _EX + "test_recheck_before_dispatch_cancels_safely"
_CANCELLATION = _EX + "test_cancellation_waits_for_cleanup_even_after_restart"
_ABSENT_HOST = _EX + "test_absent_host_after_dispatch_checkpoint_is_canceled_without_retry"
_DELETION_START = _EX + "test_deletion_during_start_cannot_restore_content_or_accept_late_result"
_PREFERENCE = _EX + "test_completed_receipt_keeps_preference_separate_and_checks_binding"
_RESERVES = _EX + "test_admission_reserves_whole_run_without_dispatch_and_retries_reuse"
_LOST_ACK = _EX + "test_lost_ack_restart_polls_without_redispatch"
_CLI_LISTS = _CE + "test_real_cli_lists_experiments_without_enabling_execution"
_CLI_BLOCKS = _CE + "test_real_cli_blocks_critical_regression_without_promoting"
_IMMEDIATE = _DEV + "test_actual_immediate_host_acceptance_is_bounded_and_not_redispatched"
_WORKER_RECHECKS = _DEV + "test_development_worker_rechecks_frozen_inputs_and_authority"
_PAUSE = _DEV + "test_resolved_pause_during_actual_call_prevents_later_call_and_retains_reservation"
_CANCEL_INFLIGHT = _DEV + "test_development_cancel_inflight_waits_and_prevents_second_call"
_MISSING_USAGE = _DEV + "test_development_missing_usage_stays_unknown"
_NEVER_RETRY = _DEV + "test_development_provider_failures_never_retry"
_NO_FALLBACK = _DEV + "test_a_failed_first_request_is_not_followed_by_a_request_to_any_model"
_UNWRAPPED = _DEV + "test_no_client_is_wrapped_for_retry_or_fallback"
_LINUX_GRADER = _GR + "test_native_macos_or_windows_requires_linux_grading_worker"
_RECORDED = _RE + "test_recorded_evaluator_binds_real_durable_comparisons_without_new_calls"
_EXPOSURE_REQUIRED = _RE + "test_evaluation_requires_durable_exposure"
_GRANT_REQUIRED = _LC + "test_grant_required_and_bounded_routes_survive_restart"
_AUTHORITY_SCOPE = _LC + "test_promotion_authority_cannot_cross_declared_scope"
_NEGATIVE = _LC + "test_negative_evidence_cannot_promote"
_FROZEN = _LC + "test_frozen_exposure_precedes_evaluator_and_cannot_be_repeated"
_ROLLOUT = _LC + "test_concurrent_routes_cannot_exceed_rollout_cap"
_DELETED_SUPPORT = _LC + "test_deleted_supporting_data_invalidates_active_policy"
_OPTOUT_ONLY = _LC + "test_optout_only_invalidates_policies_using_the_affected_task"
_REGRESSION = _LC + "test_regression_restores_only_current_verified_previous_policy"
_NO_EVALUATOR = _LC + "test_no_configured_evaluator_cannot_register_or_self_authorize"
_EVALUATION = _PE + "test_missing_incompatible_exposed_or_noncontrolled_evidence_never_passes"
_SPLITS = _PE + "test_each_policy_split_needs_enough_independent_pairs_and_uncertainty"
_RELEASE_REGISTERED = _PL + "test_a_release_holdout_case_is_not_registered_or_graded"
_RELEASE_ASSESSED = _PL + "test_an_evaluators_release_holdout_case_is_not_assessed"
_UNRELATED = _PL + "test_an_unrelated_active_policy_stays_active_and_ordered"
_NEW_REVISION = (
    _PL + "test_a_new_revision_is_registered_evaluated_and_activated_after_a_policy_went_stale"
)
_NOT_IN_PLACE = _PL + "test_a_new_revision_does_not_take_a_stale_policys_place"
_DURATION = _DC + "test_produced_duration_accepts_complete_overhead_and_rejects_omission"
_OUTCOME = _DC + "test_critical_regression_is_observed_but_missing_outcome_remains_unknown"
_LINKED = (
    _DC + "test_linked_study_rejects_provenance_configuration_overhead_and_executor_substitutes"
)
_BUILDS = _EP + "test_builds_one_proposal_with_one_row_for_each_contributor"
_REFUSED = _EP + "test_refused_and_nothing_written"
_NOT_INTEGER = _EP + "test_a_rank_or_cost_that_is_not_an_integer_is_refused_and_nothing_written"
_SAME_AGAIN = _EP + "test_the_same_request_again_adds_no_proposal_and_no_row"
_LAST_REFUSAL = _EP + "test_a_refusal_at_the_last_contributor_leaves_nothing_of_the_build"
_INVALID_SCOPE = (
    _EP + "test_an_experiment_request_with_an_invalid_scope_is_still_refused_before_storage_opens"
)
_NO_REQUEST = _EPL + "test_nothing_is_proposed_without_a_request"
_REFUSED_SOURCE = _EPL + "test_refused_source_and_nothing_written"
_REFUSED_SETTING = _EPL + "test_refused_setting_and_nothing_written"
_INPUT_LEFT_OUT = _EPL + "test_a_required_input_left_out_is_refused_and_nothing_written"
_ONLY_STATED = _EPL + "test_the_stored_proposal_states_only_what_the_request_stated"
_OPTED_BEFORE = _EPL + "test_a_contributor_opted_out_before_the_build_gets_no_row"
_CHANGE_INSIDE = _EPL + "test_a_contributor_change_seen_inside_the_build_leaves_nothing"
_SECOND_WRITER = _EPL + "test_a_second_writer_waits_for_the_build"
_NO_TABLE = _EPL + "test_a_build_changes_no_table_column_or_version"
_DELETED_CONTRIBUTOR = _EPL + "test_a_deleted_contributor_takes_the_proposal_and_a_rebuild_is_new"
_OBJECTIVE_DELETION = (
    _EPL
    + "test_objective_deletion_leaves_the_proposal_and_refuses_admission_for_its_first_proposer"
)
_EACH_WRITER_LOWERS = _EPL + "test_opt_out_by_each_writer_lowers_the_count_and_keeps_the_row"
_MERGES = _EPL + "test_a_build_merges_into_a_callers_equal_proposal"
_BUILD_AFRESH = _EPL + "test_a_build_is_recorded_afresh_where_the_first_proposer_opted_out"
_STAYS_COUNTED = _EPL + "test_a_task_no_longer_in_the_group_stays_counted"
_SAME_WITH_BUILD = _EPL + "test_the_later_discovery_and_route_are_the_same_with_a_build"
_EACH_WRITER = _OW + "test_each_writer_withdraws_the_first_proposers_proposal"
_AFTER_WITHDRAWAL = _OW + "test_the_same_requests_again_after_a_withdrawal"
_UNFINISHED = _OW + "test_an_unfinished_run_is_stopped_at_its_next_advance"
_FINISHED = _OW + "test_a_finished_run_keeps_its_record"
_QUEUE_CANCELED = _OW + "test_a_queue_canceled_proposal_is_withdrawn_too"
_STRIPS = _OW + "test_deleting_the_opted_out_task_still_strips_its_run"
_HIDDEN = _OW + "test_a_proposal_hidden_by_an_earlier_version_is_swept_at_the_next_proposal"
_SECOND_OPT_OUT = _OW + "test_a_second_opt_out_of_the_same_task_touches_nothing"
_WITHDRAWN_IDENTITY = (
    _OW + "test_a_proposal_recorded_under_a_withdrawn_identity_does_not_start_its_run"
)
_DELETING_AGAIN = _OW + "test_deleting_a_task_again_leaves_a_run_canceled_earlier_as_it_was"
_SWEEPS = _OW + "test_a_build_sweeps_a_proposal_hidden_by_an_earlier_version_and_no_other"
_IDENTICAL = _LIM + "test_identical_inputs_give_the_same_later_discovery_and_route"
_TRANSITIONS = _BD + "test_terminal_events_and_experiment_authority_transitions"
_UNCERTAIN = _JU + "test_uncertain_judgments_never_retry_refund_or_accept_wrong_model"
_RESERVATION = _RS + "test_the_reservation_is_stored_when_the_request_arrives"
_EVERY_TEST = _DR + "test_runtime_evidence_requires_every_test_successfully"
_MALFORMED_XML = _DR + "test_runtime_evidence_rejects_missing_or_malformed_xml"
_BOTH_CONTROLS = _DR + "test_recorded_runtime_evidence_requires_both_controls"

# Every control the plan's clause tables name as "main", with its exact count on every platform
# (declared change 4). No control file holds a skip marker, so the counts are the same on all
# three. A changed count is a change to the plan.
CONTROL_COUNTS = {
    _QUEUE: 1,
    _PRIORITY: 1,
    _SELF_AUTHORIZE: 3,
    _FLOAT_REFUSED: 3,
    _FLOAT_LISTED: 3,
    _RECURRENCE: 1,
    _OPTING_OUT: 1,
    _RESOLVED_SETTINGS: 1,
    _SETTINGS_OPT_OUT: 1,
    _GRANT_SCOPE: 4,
    _OPT_OUT_LOWERS: 1,
    _LEAVES_LIST: 1,
    _FIRST_PROPOSER: 1,
    _EQUAL_AFRESH: 1,
    _WITHDRAWN: 1,
    _EACH_FACTOR: 3,
    _STATED_COUNTS: 2,
    _ABOVE_AUTHORITY: 3,
    _HOST_MEMORY: 1,
    _DAILY_CAP: 2,
    _MISSING_LIMIT: 5,
    _MISSING_CAP: 4,
    _IMMEDIATE_DEADLINE: 3,
    _INTERNAL_READINESS: 4,
    _PREPARE_REFUSED: 7,
    _LEAVES_ANOTHER: 1,
    _ORDERS_NOTHING: 1,
    _DENIALS: 8,
    _NO_AUTHORITY: 1,
    _READINESS: 11,
    _SPEND: 1,
    _RECHECK: 5,
    _CANCELLATION: 1,
    _ABSENT_HOST: 1,
    _DELETION_START: 1,
    _PREFERENCE: 1,
    _RESERVES: 1,
    _LOST_ACK: 1,
    _CLI_LISTS: 1,
    _CLI_BLOCKS: 1,
    _IMMEDIATE: 1,
    _WORKER_RECHECKS: 5,
    _PAUSE: 1,
    _CANCEL_INFLIGHT: 1,
    _MISSING_USAGE: 1,
    _NEVER_RETRY: 3,
    _NO_FALLBACK: 3,
    _UNWRAPPED: 1,
    _LINUX_GRADER: 1,
    _RECORDED: 1,
    _EXPOSURE_REQUIRED: 1,
    _GRANT_REQUIRED: 1,
    _AUTHORITY_SCOPE: 2,
    _NEGATIVE: 6,
    _FROZEN: 1,
    _ROLLOUT: 1,
    _DELETED_SUPPORT: 1,
    _OPTOUT_ONLY: 1,
    _REGRESSION: 1,
    _NO_EVALUATOR: 1,
    _EVALUATION: 12,
    _SPLITS: 1,
    _RELEASE_REGISTERED: 1,
    _RELEASE_ASSESSED: 1,
    _UNRELATED: 2,
    _NEW_REVISION: 1,
    _NOT_IN_PLACE: 4,
    _DURATION: 2,
    _OUTCOME: 1,
    _LINKED: 17,
    _BUILDS: 1,
    _REFUSED: 5,
    _NOT_INTEGER: 3,
    _SAME_AGAIN: 1,
    _LAST_REFUSAL: 1,
    _INVALID_SCOPE: 1,
    _NO_REQUEST: 5,
    _REFUSED_SOURCE: 4,
    _REFUSED_SETTING: 2,
    _INPUT_LEFT_OUT: 7,
    _ONLY_STATED: 1,
    _OPTED_BEFORE: 1,
    _CHANGE_INSIDE: 2,
    _SECOND_WRITER: 2,
    _NO_TABLE: 1,
    _DELETED_CONTRIBUTOR: 12,
    _OBJECTIVE_DELETION: 2,
    _EACH_WRITER_LOWERS: 3,
    _MERGES: 1,
    _BUILD_AFRESH: 2,
    _STAYS_COUNTED: 1,
    _SAME_WITH_BUILD: 1,
    _EACH_WRITER: 3,
    _AFTER_WITHDRAWAL: 1,
    _UNFINISHED: 2,
    _FINISHED: 1,
    _QUEUE_CANCELED: 1,
    _STRIPS: 4,
    _HIDDEN: 2,
    _SECOND_OPT_OUT: 1,
    _WITHDRAWN_IDENTITY: 2,
    _DELETING_AGAIN: 2,
    _SWEEPS: 1,
    _IDENTICAL: 2,
    _TRANSITIONS: 1,
    _UNCERTAIN: 5,
    _RESERVATION: 2,
    _EVERY_TEST: 8,
    _MALFORMED_XML: 1,
    _BOTH_CONTROLS: 1,
}

# The row "EXPERIMENT reducer rejects invalid receipts": this verifier's own tests, counted from
# this verifier's command. The counts are those of tests/verification/test_experiment_phase.py,
# which a test there checks against its own parameter lists.
_NATIVE_FAULTS = _V + "test_reducer_rejects_each_native_fault_with_its_own_error"
_RUNTIME_FAULTS = _V + "test_reducer_rejects_each_runtime_fault_with_its_own_error"
_MISSING_FROM_CALL = _V + "test_reducer_rejects_a_control_missing_from_the_learn_call"
_OWNER_INPUTS = _V + "test_owner_input_clauses_are_reported_not_covered_and_the_verdict_is_blocked"
GATE_CONTROL_COUNTS = {
    _NATIVE_FAULTS: 44,
    _RUNTIME_FAULTS: 22,
    _MISSING_FROM_CALL: 13,
    _OWNER_INPUTS: 1,
}
ALL_CONTROL_COUNTS = {**CONTROL_COUNTS, **GATE_CONTROL_COUNTS}

# The runtime job's receipt (part 2): the names a part-2 clause binds, as the runtime verifier
# states them. The receipt passes only with all of them.
_RECEIPT = runtime_verifier.RECEIPT_NAME
RUNTIME_NAMES = (
    *(f"{_RECEIPT}::checks::{name}" for name in sorted(runtime_verifier.EXPECTED_CHECKS)),
    *(f"{_RECEIPT}::runtime_tests::{name}" for name in runtime_verifier.RUNTIME_TESTS),
    *(f"{_RECEIPT}::recorded_tests::{name}" for name in runtime_verifier.RECORDED_TESTS),
)

COVERED, NOT_COVERED, DEFERRED = learn.COVERED, learn.NOT_COVERED, learn.DEFERRED
CLAUSE_STATUSES = (COVERED, NOT_COVERED, DEFERRED)
# A clause not covered names what it needs: an owner input, a container host, the host
# integration, or a test that does not exist.
_HOST_INTEGRATION = "the host integration"
_STUDY = "an owner input: a study authority, and the Q-12 and Q-13 tolerances"
_REDUCER = (_NATIVE_FAULTS, _RUNTIME_FAULTS, _MISSING_FROM_CALL, _OWNER_INPUTS)
_REDUCER += (_EVERY_TEST, _MALFORMED_XML, _BOTH_CONTROLS)

# The plan's clause tables, one clause for each row, or two where the row has a part with
# controls and a part without, or a part 2 bound to the runtime receipt. (criterion, status,
# controls). evidence/EXPERIMENT/coverage.json is made from these, line by line of the plan in
# the author's clause table.
CLAUSES = {
    "EC-EXPERIMENT-1/deduplicated-proposals": ("EC-EXPERIMENT-1", COVERED, (_QUEUE,)),
    "EC-EXPERIMENT-1/prioritize-recurring-uncertainty-and-expected-benefit": (
        "EC-EXPERIMENT-1",
        COVERED,
        (_QUEUE, _PRIORITY, _RECURRENCE, _OPTING_OUT, _EACH_FACTOR),
    ),
    "EC-EXPERIMENT-1/only-after-explicit-experiment-enablement": (
        "EC-EXPERIMENT-1",
        COVERED,
        (_RESOLVED_SETTINGS, _SETTINGS_OPT_OUT),
    ),
    "EC-EXPERIMENT-1/applicable-standing-authorization": (
        "EC-EXPERIMENT-1",
        COVERED,
        (_DENIALS, _NO_AUTHORITY, _GRANT_SCOPE),
    ),
    "EC-EXPERIMENT-1/default-limits-one-experiment-two-candidates": (
        "EC-EXPERIMENT-1",
        COVERED,
        (_MISSING_LIMIT, _MISSING_CAP, _STATED_COUNTS),
    ),
    "EC-EXPERIMENT-1/explicit-compute-and-time": (
        "EC-EXPERIMENT-1",
        COVERED,
        (_READINESS, _ABOVE_AUTHORITY, _HOST_MEMORY),
    ),
    "EC-EXPERIMENT-1/external-per-experiment-and-daily-caps": (
        "EC-EXPERIMENT-1",
        COVERED,
        (_READINESS, _SPEND, _DAILY_CAP),
    ),
    "EC-EXPERIMENT-1/default-counts-do-not-enable-experiments": (
        "EC-EXPERIMENT-1",
        COVERED,
        (_SELF_AUTHORIZE, _CLI_LISTS),
    ),
    "EC-EXPERIMENT-1/missing-limits-block-execution": (
        "EC-EXPERIMENT-1",
        COVERED,
        (_MISSING_LIMIT, _MISSING_CAP),
    ),
    "EC-EXPERIMENT-2/immediate-host-accepted-path": (
        "EC-EXPERIMENT-2",
        COVERED,
        (_IMMEDIATE, _IMMEDIATE_DEADLINE),
    ),
    "EC-EXPERIMENT-2/immediate-host-accepted-path/host-side": ("EC-EXPERIMENT-2", NOT_COVERED, ()),
    "EC-EXPERIMENT-2/deferred-and-internal-paths-respect-deadlines": (
        "EC-EXPERIMENT-2",
        COVERED,
        (_RECHECK, _WORKER_RECHECKS),
    ),
    "EC-EXPERIMENT-2/respect-isolation": ("EC-EXPERIMENT-2", COVERED, (_READINESS,)),
    "EC-EXPERIMENT-2/respect-contention": ("EC-EXPERIMENT-2", NOT_COVERED, ()),
    "EC-EXPERIMENT-2/internal-code-runs-require-restricted-containers": (
        "EC-EXPERIMENT-2",
        COVERED,
        (_INTERNAL_READINESS,),
    ),
    "EC-EXPERIMENT-2/internal-code-runs-require-restricted-containers/part-2": (
        "EC-EXPERIMENT-2",
        COVERED,
        RUNTIME_NAMES,
    ),
    "EC-EXPERIMENT-2/absent-runtimes-disable-code-experiments": (
        "EC-EXPERIMENT-2",
        COVERED,
        (_LINUX_GRADER, _PREPARE_REFUSED),
    ),
    "EC-EXPERIMENT-2/absent-runtimes-disable-code-experiments/part-2": (
        "EC-EXPERIMENT-2",
        COVERED,
        RUNTIME_NAMES,
    ),
    "EC-EXPERIMENT-2/observed-work-retains-host-isolation": ("EC-EXPERIMENT-2", NOT_COVERED, ()),
    "EC-EXPERIMENT-2/pause-cancel-unavailability-keep-honest-partial-evidence": (
        "EC-EXPERIMENT-2",
        COVERED,
        (_PAUSE, _CANCEL_INFLIGHT, _MISSING_USAGE, _CANCELLATION, _ABSENT_HOST, _DELETION_START),
    ),
    "EC-EXPERIMENT-2/shadow-runs-never-duplicate-external-side-effects": (
        "EC-EXPERIMENT-2",
        NOT_COVERED,
        (),
    ),
    "EC-EXPERIMENT-3/host-preference-remains-separate-from-checks": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_PREFERENCE,),
    ),
    "EC-EXPERIMENT-3/measurements-support-reclassification": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_RECORDED,),
    ),
    "EC-EXPERIMENT-3/policy-changes-require-separate-authority": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_GRANT_REQUIRED, _AUTHORITY_SCOPE),
    ),
    "EC-EXPERIMENT-3/blinded-evaluation-on-held-out-and-regression-cases": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_RECORDED, _EVALUATION, _SPLITS, _NEGATIVE),
    ),
    "EC-EXPERIMENT-3/blinded-evaluation-on-held-out-and-regression-cases/as-evidence": (
        "EC-EXPERIMENT-3",
        NOT_COVERED,
        (),
    ),
    "EC-EXPERIMENT-3/recorded-exposure": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_FROZEN, _EXPOSURE_REQUIRED),
    ),
    "EC-EXPERIMENT-3/predefined-quality-floors-and-tolerances": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_EVALUATION,),
    ),
    "EC-EXPERIMENT-3/predefined-quality-floors-and-tolerances/values": (
        "EC-EXPERIMENT-3",
        NOT_COVERED,
        (),
    ),
    "EC-EXPERIMENT-3/bounded-rollout": ("EC-EXPERIMENT-3", COVERED, (_ROLLOUT,)),
    "EC-EXPERIMENT-3/release-holdout-remains-untouched": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_EVALUATION, _RELEASE_REGISTERED, _RELEASE_ASSESSED),
    ),
    "EC-EXPERIMENT-3/policies-made-stale-by-deletion": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_DELETED_SUPPORT, _OPTOUT_ONLY, _UNRELATED),
    ),
    "EC-EXPERIMENT-3/policies-made-stale-by-deletion/validated-again": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_NEW_REVISION, _NOT_IN_PLACE),
    ),
    "EC-EXPERIMENT-3/regression-rolls-back-with-verified-fallback": (
        "EC-EXPERIMENT-3",
        COVERED,
        (_REGRESSION, _LEAVES_ANOTHER, _ORDERS_NOTHING),
    ),
    "EC-EXPERIMENT-4/preregistered-evaluation-against-contract-baselines": (
        "EC-EXPERIMENT-4",
        NOT_COVERED,
        (),
    ),
    "EC-EXPERIMENT-4/ambiguous-cross-domain-no-guidance-objective-change-differing-needs": (
        "EC-EXPERIMENT-4",
        NOT_COVERED,
        (),
    ),
    "EC-EXPERIMENT-4/predeclared-choices-and-independent-outcome-checks": (
        "EC-EXPERIMENT-4",
        NOT_COVERED,
        (),
    ),
    "EC-EXPERIMENT-4/unsuitable-controls-expose-always-admit-and-all-default": (
        "EC-EXPERIMENT-4",
        NOT_COVERED,
        (),
    ),
    "EC-EXPERIMENT-4/report-errors-outcomes-overhead-and-cost-with-uncertainty": (
        "EC-EXPERIMENT-4",
        NOT_COVERED,
        (),
    ),
    "EC-EXPERIMENT-4/report-errors-outcomes-overhead-and-cost-with-uncertainty/validator-check": (
        "EC-EXPERIMENT-4",
        COVERED,
        (_DURATION, _OUTCOME),
    ),
    "EC-EXPERIMENT-4/executor-scores-alone-cannot-close": ("EC-EXPERIMENT-4", NOT_COVERED, ()),
    "EC-EXPERIMENT-4/executor-scores-alone-cannot-close/validator-check": (
        "EC-EXPERIMENT-4",
        COVERED,
        (_LINKED,),
    ),
    "EC-EXPERIMENT-4/null-results-justify-no-benefit-or-promotion-claim": (
        "EC-EXPERIMENT-4",
        NOT_COVERED,
        (),
    ),
    learn.DEFERRED_CLAUSE: ("EC-LEARN-5", DEFERRED, ()),
    "EC-LEARN-5/deferred-clause/the-builder-runs-only-on-request": (
        "EC-LEARN-5",
        COVERED,
        (
            _BUILDS,
            _REFUSED,
            _NOT_INTEGER,
            _FLOAT_REFUSED,
            _FLOAT_LISTED,
            _NO_REQUEST,
            _REFUSED_SOURCE,
            _REFUSED_SETTING,
            _INPUT_LEFT_OUT,
            _ONLY_STATED,
            _OPTED_BEFORE,
        ),
    ),
    "EC-LEARN-5/deferred-clause/contributors-as-occurrences": (
        "EC-LEARN-5",
        COVERED,
        (
            _BUILDS,
            _SAME_AGAIN,
            _LAST_REFUSAL,
            _INVALID_SCOPE,
            _CHANGE_INSIDE,
            _SECOND_WRITER,
            _NO_TABLE,
        ),
    ),
    "EC-LEARN-5/deferred-clause/a-contributors-deletion": (
        "EC-LEARN-5",
        COVERED,
        (_DELETED_CONTRIBUTOR, _OBJECTIVE_DELETION),
    ),
    "EC-LEARN-5/deferred-clause/a-contributors-opt-out": (
        "EC-LEARN-5",
        COVERED,
        (
            _OPTING_OUT,
            _OPT_OUT_LOWERS,
            _LEAVES_LIST,
            _FIRST_PROPOSER,
            _EACH_WRITER_LOWERS,
            _EACH_WRITER,
            _AFTER_WITHDRAWAL,
            _UNFINISHED,
            _FINISHED,
            _QUEUE_CANCELED,
            _STRIPS,
            _HIDDEN,
            _SECOND_OPT_OUT,
            _WITHDRAWN_IDENTITY,
            _DELETING_AGAIN,
        ),
    ),
    "EC-LEARN-5/deferred-clause/an-equal-proposal-and-a-task-that-leaves-the-group": (
        "EC-LEARN-5",
        COVERED,
        (_MERGES, _BUILD_AFRESH, _SWEEPS, _STAYS_COUNTED, _EQUAL_AFRESH, _WITHDRAWN),
    ),
    "EC-LEARN-5/deferred-clause/no-discovery-or-route-result-changed": (
        "EC-LEARN-5",
        COVERED,
        (_IDENTICAL, _SAME_WITH_BUILD),
    ),
    "scope/freeze-experiment-transitions-from-contract": ("scope", COVERED, (_TRANSITIONS,)),
    "scope/jd-078-reserve-before-a-call": (
        "scope",
        COVERED,
        (_RESERVES, _UNCERTAIN, _RESERVATION),
    ),
    "scope/no-retry-or-fallback": ("scope", COVERED, (_UNCERTAIN, _NEVER_RETRY, _LOST_ACK)),
    "scope/no-retry-or-fallback/fallback": ("scope", COVERED, (_NO_FALLBACK, _UNWRAPPED)),
    "scope/generated-code-requires-restricted-containers": (
        "scope",
        COVERED,
        (_INTERNAL_READINESS,),
    ),
    "scope/generated-code-requires-restricted-containers/part-2": (
        "scope",
        COVERED,
        RUNTIME_NAMES,
    ),
    "scope/policy-promotion-remains-disabled": ("scope", COVERED, (_NO_EVALUATOR, _CLI_BLOCKS)),
    "IF-0-EXPERIMENT-1/reducer-rejects-invalid-receipts": ("IF-0-EXPERIMENT-1", COVERED, _REDUCER),
    "IF-0-EXPERIMENT-1/reduction": ("IF-0-EXPERIMENT-1", COVERED, _REDUCER),
    "IF-0-EXPERIMENT-1/reduction/part-2": ("IF-0-EXPERIMENT-1", COVERED, RUNTIME_NAMES),
}
# What each clause not covered needs.
NEEDS = {
    "EC-EXPERIMENT-2/immediate-host-accepted-path/host-side": _HOST_INTEGRATION
    + ": the draft has no agent-harness comparison adapter or tests",
    "EC-EXPERIMENT-2/respect-contention": (
        "a test that does not exist: no experiment code receives JD-074's contention report"
    ),
    "EC-EXPERIMENT-2/observed-work-retains-host-isolation": _HOST_INTEGRATION + ", and a test",
    "EC-EXPERIMENT-2/shadow-runs-never-duplicate-external-side-effects": (
        "a test that does not exist: none exercises a side effect"
    ),
    "EC-EXPERIMENT-3/blinded-evaluation-on-held-out-and-regression-cases/as-evidence": (
        "an owner input: a private held-out set"
    ),
    "EC-EXPERIMENT-3/predefined-quality-floors-and-tolerances/values": (
        "an owner input: the Q-12 and Q-13 tolerances"
    ),
    "EC-EXPERIMENT-4/preregistered-evaluation-against-contract-baselines": _STUDY,
    "EC-EXPERIMENT-4/ambiguous-cross-domain-no-guidance-objective-change-differing-needs": _STUDY,
    "EC-EXPERIMENT-4/predeclared-choices-and-independent-outcome-checks": _STUDY,
    "EC-EXPERIMENT-4/unsuitable-controls-expose-always-admit-and-all-default": _STUDY,
    "EC-EXPERIMENT-4/report-errors-outcomes-overhead-and-cost-with-uncertainty": _STUDY,
    "EC-EXPERIMENT-4/executor-scores-alone-cannot-close": _STUDY,
    "EC-EXPERIMENT-4/null-results-justify-no-benefit-or-promotion-claim": _STUDY,
}
# The limits the coverage record states beside their clauses, each with its issues.
LIMITS = {
    "EC-EXPERIMENT-3/release-holdout-remains-untouched": [
        {
            "limit": (
                "An assembled record with a fault that is checked earlier is classified by that "
                "fault and not by its release-holdout label (evaluation.py:273-313; for a critical "
                "regression or a failed mandatory requirement, item 12). And every check here "
                "reads the split a case is labelled with: which data an evaluator read is not "
                "observed."
            ),
            "issues": ["Consiliency/jevdrill#102"],
        }
    ],
    "EC-EXPERIMENT-3/policies-made-stale-by-deletion/validated-again": [
        {
            "limit": (
                "Nothing registers or evaluates a new revision by itself. The same revision has "
                "no way back (analysis.py:470-473, :511-513). The evaluator in these tests is a "
                "stand-in. The already-exposed refusal compares the scope, the dataset revision "
                "and each case's related group with those recorded at earlier exposures "
                "(storage.py:219-233): whether the data behind them was seen before is not "
                "observed. And a stale policy is out of use at once, which is stricter than the "
                'design input\'s "does not automatically require rollback" '
                "(specs/jevdrill-design-input.md:532); the owner accepted that."
            ),
            "issues": ["Consiliency/jevdrill#236"],
        }
    ],
}

LEARN_CALL, EXPERIMENT = "learn_call", "experiment"
# Inside the LEARN call, the commands a control can be counted from.
ROUTE_COMMAND, HOST_COMMAND, LEARN_COMMAND, INSTALLED_COMMAND = (
    "route",
    "host",
    "learn",
    "installed",
)


def selection():
    """The paths the LEARN call's three commands select now: the ROUTE collector's test command,
    HOST's command and LEARN's command, each loaded from its verifier."""
    return {
        ROUTE_COMMAND: learn.route_call_paths(),
        HOST_COMMAND: tuple(host.HOST_TEST_PATHS),
        LEARN_COMMAND: learn.learn_test_paths(),
    }


def call_command(node, selected=None):
    """Inside the LEARN call, the one command that selects a control's file; None outside it."""
    file = node.split("::")[0]
    for command, paths in (selected or selection()).items():
        if learn._selected(file, paths):
            return command
    return None


def control_source(node, selected=None):
    """The one command each control is counted from: the LEARN call's receipt where the LEARN
    call already selects the control's file, and this verifier's own command otherwise."""
    return EXPERIMENT if call_command(node, selected) is None else LEARN_CALL


def control_count(node, os_name):
    """A control's exact count on `os_name`; every control runs on all three platforms."""
    return ALL_CONTROL_COUNTS[node] if os_name in PLATFORMS else 0


def experiment_test_paths():
    """This verifier's command selects exactly the files of the controls counted from it."""
    selected = selection()
    return tuple(
        sorted(
            {
                n.split("::")[0]
                for n in ALL_CONTROL_COUNTS
                if control_source(n, selected) == EXPERIMENT
            }
        )
    )


def experiment_command(python, temporary):
    """This verifier's own command: its controls' files, with the flags of LEARN's command."""
    learned = learn.learn_command(python, temporary)
    flags = learned[1 : learned.index(learn.learn_test_paths()[0])]
    return [
        str(python),
        *flags,
        *experiment_test_paths(),
        f"--junitxml={Path(temporary) / 'experiment.xml'}",
        f"--basetemp={Path(temporary) / 'experiment-tests'}",
    ]


def expected_commands():
    """Each EXPERIMENT command as the reducer rebuilds it from these constants, normalized."""
    temporary = "<temporary>"
    return {
        "experiment": host.normalized_command(
            experiment_command("<python>", temporary), "experiment", temporary
        ),
        "static": ["<python>", *EXPERIMENT_STATIC],
    }


# Run by this collector's own interpreter: one call of the unmodified LEARN collector, whose
# receipt (or its collection error) is written to the file named third.
LEARN_CALL_SOURCE = r"""
import importlib.util, json, sys
from pathlib import Path
root, companion, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
spec = importlib.util.spec_from_file_location("learn_collection", root / "scripts/verify_learn_phase.py")
learn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(learn)
try:
    receipt = learn.collect(root, companion)
except learn.host.CollectionError as error:
    receipt = {"collection_error": str(error)}
out.write_text(json.dumps(receipt), encoding="utf-8")
"""
LEARN_CALL_COMMAND = (
    "<python>",
    "-c",
    "<learn-call>",
    "<jevdrill>",
    "<companion>",
    "<temporary>/learn.json",
)


def learn_call_normalized(launched, root, companion_root, temporary):
    """The LEARN call as launched, with its interpreter, source and paths named; nothing else."""
    names = {
        LEARN_CALL_SOURCE: "<learn-call>",
        str(root): "<jevdrill>",
        str(companion_root): "<companion>",
        str(Path(temporary) / "learn.json"): "<temporary>/learn.json",
    }
    return [
        "<python>" if index == 0 else names.get(part, part) for index, part in enumerate(launched)
    ]


def input_digest(root):
    """LEARN's inputs (and through them HOST's and ROUTE's: every script and test) plus
    EXPERIMENT's records, its plan, its two workflows and the calibration protocol."""
    own = {}
    for pattern in (
        "evidence/EXPERIMENT/coverage.json",
        "evidence/EXPERIMENT/spec-delta.json",
        "plans/phase-plan-v1-EXPERIMENT.md",
        ".github/workflows/experiment.yml",
        ".github/workflows/experiment-phase.yml",
        "research/evaluation/discovery-calibration/**/*",
    ):
        own.update(
            {
                p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.glob(pattern)
                if p.is_file()
            }
        )
    return host.digest_value({"learn_source": learn.input_digest(root), "experiment_sources": own})


def _now():
    return time.monotonic()


def collect(root, companion_root):
    """Collect one receipt: the LEARN call, then this verifier's command, the static check and
    the provenance probe, on the collection's one clock."""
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
            "EXPERIMENT collection outside CI: the LEARN call is stopped after "
            f"{LEARN_CALL_WATCHDOG_SECONDS} seconds and EXPERIMENT's part after "
            f"{EXPERIMENT_BOUND_SECONDS}; a receipt over either bound is rejected.",
            flush=True,
        )
    before = input_digest(root)
    learn_call_seconds = 0.0

    def remaining():
        return EXPERIMENT_BOUND_SECONDS - (_now() - started - learn_call_seconds)

    with (
        tempfile.TemporaryDirectory(
            prefix="jevdrill-experiment-", dir=given.get("RUNNER_TEMP"), ignore_cleanup_errors=True
        ) as temporary,
        host.workflow_commands_stopped(),
    ):
        tmp = Path(temporary)
        home = tmp / "home"
        home.mkdir()
        jevdrill = host.checkout_state(root, learn.child_environment(home, "static"))
        # 1. One unmodified call of the LEARN collector, from the environment the step gave.
        call_env = dict(os.environ)
        learn_receipt = tmp / "learn.json"
        call_launched = []
        call_started = _now()
        call_code, _, call_expired = host._run(
            [
                sys.executable,
                "-c",
                LEARN_CALL_SOURCE,
                str(root),
                str(companion_root),
                str(learn_receipt),
            ],
            cwd=root,
            env=call_env,
            timeout=LEARN_CALL_WATCHDOG_SECONDS,
            capture=False,
            launched=call_launched,
        )
        learn_call_seconds = _now() - call_started
        print(
            f"LEARN call: {'returned' if call_code == 0 else 'FAILED'}"
            + (" (stopped by the collector's watchdog)" if call_expired else ""),
            flush=True,
        )
        try:
            inherited = json.loads(learn_receipt.read_text(encoding="utf-8"))
        except OSError, ValueError:
            inherited = None
        if not isinstance(inherited, dict):
            inherited = {}
        # 2. EXPERIMENT's own controls, in a LEARN child's environment.
        env = learn.child_environment(home, "learn")
        launched = []
        child_started = _now()
        code, output, expired = host._run(
            experiment_command(sys.executable, tmp),
            cwd=root,
            env=env,
            timeout=remaining(),
            launched=launched,
        )
        seconds = _now() - child_started
        print(f"EXPERIMENT command: {'passed' if code == 0 else 'FAILED'}", flush=True)
        if code:
            print(output.decode(errors="replace")[-20000:], flush=True)
        controls = learn._command_record(
            launched,
            "experiment",
            tmp,
            code,
            output,
            expired,
            seconds,
            env,
            learn._assertions(tmp / "experiment.xml", root),
        )
        static_env = learn.child_environment(home, "static")
        static_code, static_output, _ = host._run(
            [sys.executable, *EXPERIMENT_STATIC], cwd=root, env=static_env, timeout=remaining()
        )
        probe_env = learn.child_environment(home, "probe")
        probe_code, probe_output, _ = host._run(
            [
                sys.executable,
                "-c",
                learn.PROVENANCE_PROBE,
                str(root),
                json.dumps(list(PROVENANCE_MODULES)),
            ],
            cwd=root,
            env=probe_env,
            timeout=remaining(),
        )
        try:
            provenance = json.loads(probe_output) if probe_code == 0 else None
        except ValueError:
            provenance = None
        jevdrill_after = host.checkout_state(
            root,
            learn.child_environment(home, "static"),
            expected_config=jevdrill["git_config_sha256"],
        )
    stable = input_digest(root) == before
    duration = _now() - started
    return {
        "schema_version": SCHEMA_VERSION,
        "phase": "EXPERIMENT",
        "execution_kind": "native",
        "os": platform.system(),
        "architecture": platform.machine(),
        "python_minor": f"{sys.version_info.major}.{sys.version_info.minor}",
        "python_version": platform.python_version(),
        "runner_identity": run["run_id"] or "local",
        "workflow_run": run,
        "ref": given.get("GITHUB_REF"),
        "jevdrill": jevdrill,
        "input_digest": before,
        "source_stable": stable,
        "learn_call": {
            "command": learn_call_normalized(
                call_launched[0] if call_launched else [], root, companion_root, tmp
            ),
            "source_sha256": hashlib.sha256(LEARN_CALL_SOURCE.encode()).hexdigest(),
            "exit_code": call_code,
            "deadline_expired": call_expired,
            "environment_unchanged": call_env == given,
            "seconds": learn_call_seconds,
        },
        "inherited_learn": inherited,
        "experiment_controls": controls,
        "experiment_static": {
            "command": ["<python>", *EXPERIMENT_STATIC],
            "exit_code": static_code,
            "output_sha256": hashlib.sha256(static_output).hexdigest(),
            "environment": sorted(static_env),
        },
        "module_provenance": {
            **(provenance if isinstance(provenance, dict) else {}),
            "environment": sorted(probe_env),
        },
        "checkouts_after": {"jevdrill": jevdrill_after},
        "parts": {
            "learn_call_seconds": learn_call_seconds,
            "experiment_seconds": duration - learn_call_seconds,
            "experiment_command_seconds": controls["duration_seconds"],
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


def _command_errors(record, expected):
    """This verifier's command: command, exit, bound, rows and their digest, ids, environment."""
    if not isinstance(record, dict) or not record:
        return ["missing EXPERIMENT command record"]
    errors = []
    if record.get("command") != expected or record.get("command_sha256") != host.digest_value(
        expected
    ):
        errors.append("EXPERIMENT command differs from the verifier's")
    if type(record.get("exit_code")) is not int or record["exit_code"] != 0:
        errors.append("EXPERIMENT command failed")
    if record.get("deadline_expired") is not False:
        errors.append("EXPERIMENT command reached EXPERIMENT's bound")
    rows, well_formed = _rows(record.get("assertions"), "node_id")
    if not well_formed or record.get("assertions_sha256") != host.digest_value(
        record.get("assertions")
    ):
        errors.append("malformed or changed EXPERIMENT command rows")
    ids = [row["node_id"] for row in rows]
    if len(set(ids)) != len(ids) or any(not host._TEST_ID.fullmatch(i) for i in ids):
        errors.append("an id appears twice, or is malformed, in EXPERIMENT's command")
    for row in rows:
        if row["outcome"] == "skipped":
            errors.append("skipped test in EXPERIMENT's command: " + row["node_id"])
        elif row["outcome"] != "passed":
            errors.append("failed test in EXPERIMENT's command: " + row["node_id"])
    errors.extend(
        "EXPERIMENT command: " + error
        for error in learn.environment_errors(record.get("environment"), "learn")
    )
    return errors


def _source_errors(commands, os_name):
    """Each control counted exactly from its one command; none found under another."""
    errors = []
    found = {name: {row["node_id"] for row in rows} for name, rows in commands.items()}
    in_call = set().union(*(ids for name, ids in found.items() if name != EXPERIMENT))
    errors.extend(
        "a test ran in two commands: " + node for node in sorted(in_call & found[EXPERIMENT])
    )
    selected = selection()
    for node in ALL_CONTROL_COUNTS:
        own = call_command(node, selected) or EXPERIMENT
        source = EXPERIMENT if own == EXPERIMENT else LEARN_CALL
        others = {name for name, rows in commands.items() if name != own and _matching(rows, node)}
        if source == LEARN_CALL and others - {EXPERIMENT}:
            errors.append(
                "LEARN-call control recorded under the command that does not select its file: "
                + node
            )
        if (EXPERIMENT in others) if source == LEARN_CALL else others:
            errors.append("control counted from two sources: " + node)
        count, expected = _count(commands[own], "node_id", node), control_count(node, os_name)
        if count == 0:
            errors.append("EXPERIMENT control missing: " + node)
        elif count < expected:
            errors.append("EXPERIMENT control count short: " + node)
        elif count > expected:
            errors.append("EXPERIMENT control count over: " + node)
    return errors


def _time_errors(manifest, inherited):
    """The total, the LEARN call's interval and EXPERIMENT's part, on the collection's one clock."""
    errors = []
    duration = manifest.get("duration_seconds")
    parts = manifest.get("parts")
    keys = {"learn_call_seconds", "experiment_seconds", "experiment_command_seconds"}
    if (
        not (_seconds(duration) and duration > 0)
        or not isinstance(parts, dict)
        or set(parts) != keys
        or not all(_seconds(value) for value in parts.values())
    ):
        return ["missing or malformed collection or part time"]
    if manifest.get("proof_cost_target_exceeded") is not (
        duration > host.PROOF_COST_TARGET_SECONDS
    ):
        errors.append("misreported five-minute proof-cost flag")
    call, part = parts["learn_call_seconds"], parts["experiment_seconds"]
    command = parts["experiment_command_seconds"]
    for name, seconds, bound in (
        ("LEARN call", call, LEARN_CALL_BOUND_SECONDS),
        ("EXPERIMENT part", part, EXPERIMENT_BOUND_SECONDS),
    ):
        if seconds > bound:
            errors.append(f"{name} over {bound} seconds")
    if (
        abs(call + part - duration) > host.PARTS_SUM_TOLERANCE
        or _dict(manifest.get("learn_call")).get("seconds") != call
        or _dict(manifest.get("experiment_controls")).get("duration_seconds") != command
        or command > part + host.PARTS_SUM_TOLERANCE
    ):
        errors.append("parts do not sum to the total or disagree with their records")
    inner = _dict(inherited).get("duration_seconds")
    if not _seconds(inner) or call < inner:
        errors.append("the LEARN call is shorter than the LEARN receipt's own collection")
    elif call - inner > LEARN_CALL_OVERHEAD_SECONDS:
        errors.append(
            "the LEARN call outlasts the LEARN receipt's own collection by more than "
            f"{LEARN_CALL_OVERHEAD_SECONDS} seconds"
        )
    return errors


def _platform_errors(manifest, identity, root, reference):
    errors = []
    run = _dict(reference.get("run"))
    schema = manifest.get("schema_version")
    if (
        manifest.get("phase") != "EXPERIMENT"
        or schema != SCHEMA_VERSION
        or manifest.get("execution_kind") != "native"
    ):
        errors.append("unsupported EXPERIMENT receipt")
    if type(schema) is int and 0 < schema < SCHEMA_VERSION:
        return [*errors, f"EXPERIMENT receipt of an old shape (schema {schema})"]
    if manifest.get("input_digest") != reference.get("input_digest"):
        errors.append("stale EXPERIMENT input digest")
    if manifest.get("source_stable") is not True:
        errors.append("EXPERIMENT inputs changed during collection")
    workflow = _dict(manifest.get("workflow_run"))
    if (
        not run.get("run_id")
        or workflow.get("run_id") != run.get("run_id")
        or not isinstance(workflow.get("run_attempt"), str)
        or not workflow["run_attempt"]
        or workflow.get("run_attempt") != run.get("run_attempt")
        or manifest.get("runner_identity") != run.get("run_id")
    ):
        errors.append("receipt is not from this workflow run")
    jevdrill, expected = _dict(manifest.get("jevdrill")), _dict(reference.get("jevdrill"))
    if (
        not run.get("repository")
        or workflow.get("repository") != run.get("repository")
        or jevdrill.get("repository") != run.get("repository")
    ):
        errors.append("receipt is not from this repository")
    ref = manifest.get("ref")
    if not isinstance(ref, str) or ref != reference.get("ref"):
        errors.append("receipt is of another ref than the reduction's")
    if (
        not isinstance(manifest.get("architecture"), str)
        or not manifest["architecture"]
        or host._version_minor(manifest.get("python_version")) != identity[1]
    ):
        errors.append(
            "the receipt's Python or architecture is malformed or disagrees with its minor"
        )
    if not expected.get("commit") or jevdrill.get("commit") != expected.get("commit"):
        errors.append("jevdrill checkout is not the reduced commit")
    if jevdrill.get("clean") is not True:
        errors.append("jevdrill checkout was not clean")
    after = _dict(_dict(manifest.get("checkouts_after")).get("jevdrill"))
    if (
        any(after.get(key) != jevdrill.get(key) for key in ("repository", "commit", "clean"))
        or after.get("clean") is not True
        or not _is_digest(jevdrill.get("git_config_sha256"))
        or after.get("git_config_sha256") != jevdrill.get("git_config_sha256")
    ):
        errors.append("the checkout changed or was left unclean by the collection")
    # The LEARN call: LEARN's own collector, unmodified, from the step's environment.
    call = _dict(manifest.get("learn_call"))
    if call.get("command") != list(LEARN_CALL_COMMAND):
        errors.append("the LEARN call differs from LEARN's own collector call")
    if call.get("source_sha256") != hashlib.sha256(LEARN_CALL_SOURCE.encode()).hexdigest():
        errors.append("the LEARN call's source is not this verifier's")
    if call.get("environment_unchanged") is not True:
        errors.append("the LEARN call started from a changed environment")
    if type(call.get("exit_code")) is not int or call["exit_code"] != 0:
        errors.append("the LEARN call failed")
    if call.get("deadline_expired") is not False:
        errors.append("the LEARN call was stopped by the collector's watchdog")
    inherited = manifest.get("inherited_learn")
    if not isinstance(inherited, dict) or not inherited:
        errors.append("missing inherited LEARN receipt")
        inherited = {}
    elif "collection_error" in inherited:
        message = inherited["collection_error"]
        errors.append(
            "the LEARN call's collection failed: "
            + (message if isinstance(message, str) else "malformed collection error")
        )
    elif (inherited.get("os"), inherited.get("python_minor")) != identity:
        errors.append("inherited LEARN receipt is of another platform")
    inner_host = _dict(inherited.get("inherited_host"))
    commands = {
        ROUTE_COMMAND: _rows(
            _dict(inner_host.get("route_regressions")).get("assertions"), "node_id"
        )[0],
        HOST_COMMAND: _rows(_dict(inner_host.get("host_controls")).get("assertions"), "node_id")[0],
        LEARN_COMMAND: _rows(_dict(inherited.get("learn_controls")).get("assertions"), "node_id")[
            0
        ],
        INSTALLED_COMMAND: _rows(
            _dict(inherited.get("installed_control")).get("assertions"), "node_id"
        )[0],
        EXPERIMENT: _rows(_dict(manifest.get("experiment_controls")).get("assertions"), "node_id")[
            0
        ],
    }
    expected_command = expected_commands()
    errors.extend(
        _command_errors(manifest.get("experiment_controls"), expected_command["experiment"])
    )
    errors.extend(_source_errors(commands, identity[0]))
    static = _dict(manifest.get("experiment_static"))
    if static.get("command") != expected_command["static"]:
        errors.append("wrong EXPERIMENT static command")
    if (
        type(static.get("exit_code")) is not int
        or static["exit_code"] != 0
        or not _is_digest(static.get("output_sha256"))
    ):
        errors.append("failed EXPERIMENT static check")
    provenance = _dict(manifest.get("module_provenance"))
    modules = _dict(provenance.get("modules"))
    for name in PROVENANCE_MODULES:
        path = root / "src/jevdrill" / (name.replace(".", "/") + ".py")
        if modules.get(name) != hashlib.sha256(host._text_bytes(path)).hexdigest():
            errors.append("wrong EXPERIMENT module origin: " + name)
    if provenance.get("source_root_matches") is not True:
        errors.append("EXPERIMENT modules loaded from outside the checkout")
    for label, kind, record in (("static check", "static", static), ("probe", "probe", provenance)):
        errors.extend(
            f"EXPERIMENT {label}: {error}"
            for error in learn.environment_errors(record.get("environment"), kind)
        )
    errors.extend(_time_errors(manifest, inherited))
    return errors


def _coverage_document():
    return {"schema_version": 2, "phase": "EXPERIMENT", **coverage_record()}


def coverage_record():
    """evidence/EXPERIMENT/coverage.json's fields, as these constants make them."""
    twice = sorted(
        node
        for node in CONTROL_COUNTS
        if node.startswith(_DEV) and node.removeprefix(_DEV) in runtime_verifier.RUNTIME_TESTS
    )
    selected = selection()
    return {
        "controls": {
            node: {
                "source": control_source(node, selected),
                "counts": {p: control_count(node, p) for p in PLATFORMS},
            }
            for node in ALL_CONTROL_COUNTS
        },
        "gate_controls": list(GATE_CONTROL_COUNTS),
        "runtime": {
            "receipt": _RECEIPT,
            "checks": sorted(runtime_verifier.EXPECTED_CHECKS),
            "runtime_tests": list(runtime_verifier.RUNTIME_TESTS),
            "recorded_tests": list(runtime_verifier.RECORDED_TESTS),
            "selected_twice": twice,
            "selected_twice_note": (
                "These tests are selected twice: by this verifier's own command, with the "
                "stand-in container, and by the runtime job's command, with the image. The two "
                "are recorded in two different receipts and show two different things. This "
                "record says which tests are selected, not that either command has run."
            ),
        },
        "clauses": {
            name: {
                "criterion": criterion,
                "status": status,
                "controls": list(nodes),
                **({"needs": NEEDS.get(name)} if status == NOT_COVERED else {}),
                "limits": LIMITS.get(name, []),
            }
            for name, (criterion, status, nodes) in CLAUSES.items()
        },
    }


# The closeout record, in the roadmap's words (declared change 7).
SPEC_DELTA = {
    "schema": "spec_delta_closeout.v1",
    "phase": "EXPERIMENT",
    "decision": "no_spec_delta",
    "target_surfaces": ["experiment/promotion contracts"],
    "evidence_paths": ["evidence/EXPERIMENT/spec-delta.json"],
    "redaction_posture": "metadata_only",
    "missing_or_malformed_evidence": {"blocker_class": "contract_bug", "repair": "non_human"},
}


def coverage_errors(root):
    """The clause deferred only while LEARN's verifier finds the roadmap's passage; the two
    records as these constants make them."""
    errors = []
    if learn.deferral_errors(root):
        errors.extend("clause deferred without the roadmap's words: " + name for name in deferred())
    expected = _coverage_document()
    try:
        coverage = json.loads(
            (root / "evidence/EXPERIMENT/coverage.json").read_text(encoding="utf-8")
        )
        coverage = _dict(coverage)
        nested = ("controls", "clauses")
        if {k: v for k, v in coverage.items() if k not in nested} != {
            k: v for k, v in expected.items() if k not in nested
        }:
            errors.append("EXPERIMENT coverage record disagrees with the verifier")
        controls, clauses = _dict(coverage.get("controls")), _dict(coverage.get("clauses"))
        if set(controls) != set(expected["controls"]) or set(clauses) != set(expected["clauses"]):
            errors.append("EXPERIMENT coverage record names other controls or clauses")
        for node, row in expected["controls"].items():
            if node in controls and controls[node] != row:
                errors.append("EXPERIMENT coverage record disagrees on a control: " + node)
        for name, row in expected["clauses"].items():
            got = _dict(clauses.get(name))
            if name not in clauses:
                continue
            if {k: v for k, v in got.items() if k != "limits"} != {
                k: v for k, v in row.items() if k != "limits"
            }:
                errors.append("EXPERIMENT coverage record disagrees on a clause: " + name)
            if got.get("limits") != row["limits"]:
                errors.append("EXPERIMENT coverage misstates a clause's limits: " + name)
    except OSError, ValueError:
        errors.append("missing or malformed EXPERIMENT coverage record")
    try:
        delta = json.loads(
            (root / "evidence/EXPERIMENT/spec-delta.json").read_text(encoding="utf-8")
        )
        if (
            not isinstance(delta, dict)
            or set(delta) != {*SPEC_DELTA, "closeout_status"}
            or {key: delta.get(key) for key in SPEC_DELTA} != SPEC_DELTA
            or delta.get("closeout_status") not in host.CLOSEOUT_STATUSES
        ):
            errors.append("malformed EXPERIMENT spec-delta")
    except OSError, ValueError:
        errors.append("malformed EXPERIMENT spec-delta")
    return errors


def clause_errors():
    errors = []
    bound = set()
    for name, (criterion, status, nodes) in sorted(CLAUSES.items()):
        bound.update(nodes)
        if status not in CLAUSE_STATUSES or not name.startswith(criterion + "/"):
            errors.append("clause with an unknown status or criterion: " + name)
        elif status == COVERED and (
            not nodes or any(n not in ALL_CONTROL_COUNTS and n not in RUNTIME_NAMES for n in nodes)
        ):
            errors.append("clause covered with no control bound: " + name)
        elif status == NOT_COVERED and nodes:
            errors.append("clause not covered but bound to a control: " + name)
        elif status == NOT_COVERED and not NEEDS.get(name):
            errors.append("clause not covered and naming no need: " + name)
        elif status == DEFERRED and name != learn.DEFERRED_CLAUSE:
            errors.append("clause that may not be deferred: " + name)
        elif status == DEFERRED and nodes:
            errors.append("clause deferred but bound to a control: " + name)
    if not set(ALL_CONTROL_COUNTS) <= bound:
        errors.append("a control is bound to no clause")
    return errors


def not_covered():
    return sorted(name for name, (_c, status, _n) in CLAUSES.items() if status == NOT_COVERED)


def deferred():
    return sorted(name for name, (_c, status, _n) in CLAUSES.items() if status == DEFERRED)


def receipt_errors(manifests, reference, root=ROOT, *, required_platforms=None, names=None):
    """(this verifier's errors, LEARN's reduction's errors, the HOST reduction's errors inside
    LEARN's) for these native receipts."""
    errors, learn_errors, host_errors = [], [], []
    reference = _dict(reference)
    if not _dict(reference.get("run")).get("run_id") or not _dict(reference.get("run")).get(
        "run_attempt"
    ):
        errors.append("reduction outside a workflow run")
    seen = set()
    for index, manifest in enumerate(manifests):
        name = names[index] if names is not None and index < len(names) else None
        if isinstance(manifest, host.UnreadableReceipt):
            errors.append(f"unreadable EXPERIMENT receipt {name or index}: {manifest.reason}")
            continue
        if not isinstance(manifest, dict):
            errors.append("malformed EXPERIMENT receipt")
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
                for error in _platform_errors(manifest, identity, root, reference)
            )
        except host.MALFORMED as error:
            errors.append(f"{identity[0]}: malformed receipt ({type(error).__name__})")
        # LEARN's reduction, LEARN's own: its two lists are kept apart.
        inherited = manifest.get("inherited_learn")
        try:
            found, found_host = learn.receipt_errors(
                [inherited if isinstance(inherited, dict) and inherited else None],
                _dict(reference.get("learn")),
                root,
                required_platforms={identity},
            )
        except host.MALFORMED as error:
            found, found_host = [f"malformed inherited receipt ({type(error).__name__})"], []
        learn_errors.extend(f"{identity[0]}: {error}" for error in found)
        host_errors.extend(f"{identity[0]}: {error}" for error in found_host)
    required = MATRIX if required_platforms is None else required_platforms
    errors.extend(f"missing {name}/Python {minor}" for name, minor in sorted(required - seen))
    errors.extend(coverage_errors(root))
    errors.extend(clause_errors())
    return sorted(set(errors)), sorted(set(learn_errors)), sorted(set(host_errors))


# ---- The runtime receipt ----------------------------------------------------------------------

_VERSION_KEYS = {"docker_client", "docker_server", "baml_bridge", "jevdrill"}


def _regular_file(directory, name):
    """Whether `name` (one of the runtime verifier's own names) is a regular file of `directory`,
    not a link to one elsewhere."""
    path = directory / name
    return not path.is_symlink() and path.is_file()


def _read_runtime(directory):
    """(the runtime receipt, or None, and why it could not be read)."""
    if directory is None:
        return None, ["no runtime receipt of this run"]
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir() or not _regular_file(directory, _RECEIPT):
        return None, ["runtime receipt absent, or not a file of the directory given"]
    try:
        value = json.loads(
            (directory / _RECEIPT).read_text(encoding="utf-8"),
            object_pairs_hook=host._unique_keys,
            parse_int=host._bounded_integer,
            parse_constant=host._no_constant,
        )
        if host.nesting_depth(value) > host.MAX_RECEIPT_DEPTH:
            raise host.ReceiptFormatError(f"nesting deeper than {host.MAX_RECEIPT_DEPTH}")
    except host.ReceiptFormatError as error:
        return None, [f"runtime receipt unreadable: {error}"]
    except (OSError, RecursionError, ValueError) as error:
        return None, [f"runtime receipt unreadable: {type(error).__name__}"]
    if not isinstance(value, dict):
        return None, ["runtime receipt is not an object"]
    return value, []


def _runtime_receipt_errors(receipt, directory, reference):
    errors = []
    run = _dict(reference.get("run"))
    if (
        receipt.get("schema_version") != runtime_verifier.SCHEMA_VERSION
        or receipt.get("kind") != "bounded_development_runtime"
    ):
        errors.append("runtime receipt of another schema or kind")
    workflow = _dict(receipt.get("workflow_run"))
    if (
        not run.get("run_id")
        or any(workflow.get(key) != run.get(key) for key in ("run_id", "run_attempt", "repository"))
        or receipt.get("runner_identity") != run.get("run_id")
    ):
        errors.append("runtime receipt is not from this workflow run")
    if receipt.get("input_digest") != reference.get("input_digest"):
        errors.append("runtime receipt of another input digest")
    if receipt.get("os") != "Linux":
        errors.append("runtime receipt is not from Linux")
    if receipt.get("image_reference") != runtime_verifier.PINNED_IMAGE:
        errors.append("runtime image reference is not the pinned one")
    provenance = _dict(receipt.get("image_provenance"))
    image_id = receipt.get("image_id")
    if (
        not isinstance(image_id, str)
        or not runtime_verifier.LOCAL_IMAGE_ID.fullmatch(image_id)
        or provenance.get("Id") != image_id
    ):
        errors.append("runtime image id differs from its provenance")
    digests = provenance.get("RepoDigests")
    if not isinstance(digests, list) or not any(
        isinstance(d, str) and d.endswith("@" + runtime_verifier.PINNED_DIGEST) for d in digests
    ):
        errors.append("runtime image has no repository digest of the pinned one")
    if provenance.get("Os") != "linux" or provenance.get("Architecture") != "amd64":
        errors.append("runtime image is not linux/amd64")
    checks = receipt.get("checks")
    if not isinstance(checks, dict):
        errors.append("runtime checks are not an object")
    else:
        expected_checks = runtime_verifier.EXPECTED_CHECKS
        errors.extend(
            "runtime check missing: " + name for name in sorted(expected_checks - set(checks))
        )
        if set(checks) - expected_checks:
            errors.append("runtime checks name one the verifier does not")
        errors.extend(
            "runtime check not true: " + name
            for name in sorted(expected_checks & set(checks))
            if checks[name] is not True
        )
    runtime_command, recorded_command = runtime_verifier.commands("<python>", "<out>")
    if receipt.get("runtime_test_command") != runtime_command or receipt.get(
        "runtime_tests"
    ) != list(runtime_verifier.RUNTIME_TESTS):
        errors.append("runtime test command or names differ from the verifier's")
    if receipt.get("recorded_test_command") != recorded_command or receipt.get(
        "recorded_tests"
    ) != list(runtime_verifier.RECORDED_TESTS):
        errors.append("recorded test command or names differ from the verifier's")
    if any(
        type(receipt.get(key)) is not int or receipt[key] != 0
        for key in ("runtime_test_exit_code", "recorded_test_exit_code")
    ):
        errors.append("a runtime test exit code is not 0")
    recorded = _dict(receipt.get("artifact_digests"))
    present = set()
    for name in runtime_verifier.ARTIFACT_NAMES:
        if not _regular_file(directory, name):
            errors.append("runtime artifact missing: " + name)
            continue
        try:
            content = (directory / name).read_bytes()
        except OSError:
            errors.append("runtime artifact unreadable: " + name)
            continue
        present.add(name)
        if recorded.get(name) != hashlib.sha256(content).hexdigest():
            errors.append("runtime artifact changed: " + name)
    # The two test reports, read again here as the runtime verifier reads them.
    for name, expected, label in (
        ("tests.xml", None, "runtime"),
        ("recorded-tests.xml", runtime_verifier.RECORDED_TESTS, "recorded"),
    ):
        if name in present and not runtime_verifier.runtime_tests_passed(
            directory / name, 0, expected
        ):
            errors.append(f"the {label} tests' report does not show each {label} test passed once")
    versions = receipt.get("versions")
    if (
        not isinstance(versions, dict)
        or set(versions) != _VERSION_KEYS
        or not all(isinstance(v, str) and v for v in versions.values())
    ):
        errors.append("runtime versions incomplete")
    if type(receipt.get("paid_calls")) is not int or receipt["paid_calls"] != 0:
        errors.append("runtime receipt records a paid call")
    if receipt.get("status") != "passed":
        errors.append("runtime receipt does not read passed")
    return errors


def _runtime(directory, reference):
    receipt, errors = _read_runtime(directory)
    if receipt is None:
        return None, errors
    try:
        return receipt, _runtime_receipt_errors(receipt, Path(directory), _dict(reference))
    except host.MALFORMED as error:
        return receipt, [f"malformed runtime receipt ({type(error).__name__})"]


def runtime_errors(directory, reference):
    """Every reason the runtime job's receipt in `directory` cannot be accepted. Malformed, absent, linked or unreadable input is reported, not raised."""
    return _runtime(directory, reference)[1]


def reference_state(root, companion_root):
    """What the reducer checks receipts against, and LEARN's own reference for LEARN's part."""
    learn_reference = learn.reference_state(root, companion_root)
    return {
        "input_digest": input_digest(root),
        "jevdrill": learn_reference["jevdrill"],
        "run": learn_reference["run"],
        "ref": os.environ.get("GITHUB_REF"),
        "learn": learn_reference,
    }


def verdict(manifests, reference, root=ROOT, *, names=None, runtime=None):
    reference = _dict(reference)
    errors, learn_errors, host_errors = receipt_errors(manifests, reference, root, names=names)
    receipt, found_runtime = _runtime(runtime, reference)
    lists = learn.missing_lists(root)
    gaps, learn_gaps, host_gaps = not_covered(), learn.not_covered(), host.not_covered()
    held = deferred()
    ref = reference.get("ref")
    on_main = ref == MAIN_REF
    blocked = bool(
        errors
        or found_runtime
        or learn_errors
        or host_errors
        or lists
        or gaps
        or learn_gaps
        or host_gaps
        or held
        or not on_main
    )
    receipt = _dict(receipt)
    image_id = receipt.get("image_id")
    return {
        "schema_version": 1,
        "phase": "EXPERIMENT",
        "status": "blocked" if blocked else "passed",
        # The controls only: a missing list, a clause not covered, the deferred clause or the
        # ref does not change it.
        "controls_passed": not (errors or found_runtime or learn_errors or host_errors),
        "errors": errors,
        "runtime_errors": found_runtime,
        "not_covered": gaps,
        "needs": {name: NEEDS[name] for name in gaps if name in NEEDS},
        # Not covered either, and blocking here (the plan's "Interface Freeze Gates").
        "deferred": held,
        # Of LEARN's part, only what its reduction found in this run: no LEARN status, no gate.
        "inherited_learn_reduction": {
            "errors": learn_errors,
            "inherited_host_errors": host_errors,
            "missing_lists": lists,
            "not_covered": learn_gaps,
            "host_not_covered": host_gaps,
            "deferred": learn.deferred(),
            "companion": {
                key: _dict(_dict(reference.get("learn")).get("companion")).get(key)
                for key in ("repository", "commit")
            },
        },
        "runtime": {
            "image_reference": receipt.get("image_reference")
            if receipt.get("image_reference") == runtime_verifier.PINNED_IMAGE
            else None,
            "image_id": image_id
            if isinstance(image_id, str) and runtime_verifier.LOCAL_IMAGE_ID.fullmatch(image_id)
            else None,
            "status": receipt.get("status")
            if receipt.get("status") in ("passed", "failed")
            else None,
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
            key: _dict(_dict(reference.get("learn")).get("companion")).get(key)
            for key in ("repository", "commit", "digest")
        },
        "run": reference.get("run"),
        "ref": ref if isinstance(ref, str) else None,
        "on_main": on_main,
        "platforms": sorted(
            item["os"]
            for item in manifests
            if isinstance(item, dict) and isinstance(item.get("os"), str)
        ),
        "produced_if_gates": [] if blocked else ["IF-0-EXPERIMENT-1"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-harness", type=Path)
    parser.add_argument("--local-only", action="store_true")
    parser.add_argument("--reduce-only", action="store_true")
    parser.add_argument("--runtime-receipt", type=Path)
    parser.add_argument("--runtime", metavar="IMAGE_ID")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.runtime is not None or args.out is not None:
        if (
            args.runtime is None
            or args.out is None
            or args.local_only
            or args.reduce_only
            or args.runtime_receipt is not None
            or args.agent_harness is not None
        ):
            parser.error("--runtime IMAGE_ID --out DIR is a mode of its own")
        try:
            receipt = runtime_verifier.prove(
                args.runtime, input_digest=input_digest, out=args.out, root=ROOT
            )
        except ValueError as error:
            print(f"Runtime proof refused: {error}", file=sys.stderr, flush=True)
            return 1
        print(json.dumps({"status": receipt.get("status")}, indent=2))
        return int(receipt.get("status") != "passed")
    if args.agent_harness is None:
        parser.error("Explicit --agent-harness PATH is required")
    if args.local_only and (args.reduce_only or args.runtime_receipt is not None):
        parser.error("--local-only writes a receipt and reduces nothing else")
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
            print(f"EXPERIMENT collection failed: {error}", file=sys.stderr, flush=True)
            failed = {
                "schema_version": SCHEMA_VERSION,
                "phase": "EXPERIMENT",
                "os": identity[0],
                "python_minor": identity[1],
                "collection_error": str(error),
            }
            path.write_text(json.dumps(failed, indent=2) + "\n", encoding="utf-8")
            return 1
        path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    reference = reference_state(ROOT, companion_root)
    if args.local_only:
        # A local collection writes no status and no verdict.
        errors, learn_errors, host_errors = receipt_errors(
            [current], reference, ROOT, required_platforms={identity}
        )
        print(
            json.dumps(
                {
                    "local_errors": errors,
                    "inherited_errors": learn_errors,
                    "inherited_host_errors": host_errors,
                },
                indent=2,
            )
        )
        return int(bool(errors or learn_errors or host_errors))
    receipts = host.read_receipts(platforms)
    report = verdict(
        [value for _, value in receipts],
        reference,
        ROOT,
        names=[name for name, _ in receipts],
        runtime=args.runtime_receipt,
    )
    (OUTPUT / "verification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
