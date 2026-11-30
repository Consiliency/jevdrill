# HOST readiness

"Readiness" is this file's name, not a claim. This page says what HOST has on `main`, how a run is made, what one run shows and what it does not show. No HOST criterion is verified and no gate exists. The plan is the [HOST plan](../plans/phase-plan-v1-HOST.md); the host integration's interfaces are in [HOST interfaces](host-interfaces.md).

## On `main`

- **The verifier,** `scripts/verify_host_phase.py`. On each native runner it collects one receipt in two timed parts. The inherited part is one call of the ROUTE collector, with ROUTE's own command. HOST's part is the rest: HOST's controls, in a command of the HOST collector's own; the companion's own tests at the pinned commit; and the witness the conformance fixture writes. Its reduction counts only the three receipts that record the workflow run and attempt it is part of; a receipt that records no workflow run, or another run or attempt, is a diagnostic, and the reduction rejects it.
- **Its tests,** `tests/verification/test_host_phase.py`.
- **The workflow,** `.github/workflows/host.yml` (`HOST verification`): one native job on each of hosted Linux, macOS and Windows, then a reduce job.
- **The conformance tests and probes:** `tests/conformance/` (a fixture module, seven test files and one fixture) and `research/evaluation/host/test_bridge_probe.py` and `test_baseline_probe.py`, beside the synthetic protocol `research/evaluation/host/protocol.json`. The conformance tests are among the verifier's controls, and the conformance fixture runs the two probes in a child process.
- **The records:** [`evidence/HOST/coverage.json`](../evidence/HOST/coverage.json), each clause of the plan's tables with its status and controls; [`evidence/HOST/spec-delta.json`](../evidence/HOST/spec-delta.json), the closeout record, whose `closeout_status` is `verification_pending`; and [`evidence/HOST/adapter-handoff.json`](../evidence/HOST/adapter-handoff.json), which names the pinned host-integration commit, its package version and the digests of five modules. It names Consiliency/agent-harness source commit `99259486185ef57ca20acecfea20135fbdc42ba2` (in-tree version 0.7.48). The run this page reports was made at `3a588dd19` (in-tree version 0.7.42), the commit it named at the time.

## How a run is made

```sh
gh workflow run host.yml --repo Consiliency/jevdrill --ref main -f companion_ref=<40-hex commit SHA>
```

The workflow runs only when dispatched. Its one input, `companion_ref`, is required. Before the host integration is checked out, the native and the reduce jobs each refuse a value that is not the full commit `adapter-handoff.json` names. The workflow's permission is `contents: read`, and it references no repository secret. Each native job syncs the host integration and runs `verify_host_phase.py --local-only`; the reduce job requires every native job to have succeeded, then downloads the native receipts and runs `--reduce-only`.

## The run

[Run 46392345387](https://github.com/Consiliency/jevdrill/actions/runs/46392345387) was dispatched on 2026-11-30 (UTC) on `main` at `7b8d03d4d786061092e7f424f59570bf7a133f54`, with the handoff's commit at the time, source commit `3a588dd19` (in-tree version 0.7.42). Its conclusion is `failure`.

| Job | Result as recorded |
| --- | --- |
| [native (ubuntu-latest, Linux)](https://github.com/Consiliency/jevdrill/actions/runs/46392345387/job/141757670640) | `success` |
| [native (macos-latest, Darwin)](https://github.com/Consiliency/jevdrill/actions/runs/46392345387/job/141757670997) | `success` |
| [native (windows-latest, Windows)](https://github.com/Consiliency/jevdrill/actions/runs/46392345387/job/141757670998) | `failure`, at the step that runs `verify_host_phase.py --local-only`; the next step uploaded its receipt |
| [reduce](https://github.com/Consiliency/jevdrill/actions/runs/46392345387/job/141765730453) | `failure`, at its step "Require successful native jobs"; every later step of `host.yml` was skipped |

The three receipts name jevdrill at `7b8d03d4d` and the host integration at `3a588dd19`, each with a clean checkout, and all three name run 46392345387, attempt 1.

## Why there is no verdict

The Windows job's own check rejected its receipt, so that job failed, the reduce job stopped at its first check, and no reduction ran. There is no `host-verification` artifact and no verdict.

The check reported nine errors (`"local_errors"` in the job's log): `"Windows: companion tests failed"`; one line naming each of seven failed tests; and `"Windows: companion control count not exact"` for `tests/test_host_integration_runner.py::test_acceptance_verdicts_reach_the_observer`, four of whose cases are among the seven. All seven are in one file of the host integration's own tests, `phase-loop-runtime/tests/test_host_integration_runner.py`:

- `test_acceptance_verdicts_reach_the_observer`, cases `trusted_closeout_keeps_exit_8_as_infrastructure`, `zero_exit_failing_gate_is_quality`, `failed_verification_beats_a_complete_closeout` and `success_is_passed`;
- `test_a_raising_observer_leaves_the_reconciled_state_and_logs_one_event`, cases `success_is_passed` and `zero_exit_failing_gate_is_quality`;
- `test_a_raising_observer_never_rolls_back_a_newer_ledger_event`.

On Windows the companion's command ran 185 tests; 178 recorded `passed` and these 7 `failed`. Of the 185, 32 are in that file. This is the first HOST run whose companion command includes that file. The failure has been reported to that repository. The handoff now pins a later commit of the host integration, and no run has been made there.

The Linux and macOS jobs each ran the verifier's own check on their own receipt alone, and that check reported no error (`"local_errors": []` in each job's log). Each wrote and uploaded its receipt. No reduction examined either receipt, and nothing is verified from them. A reduction counts only receipts of its own run and attempt, so neither enters a later run's reduction.

## The nine clauses

On `main` the verifier requires a control for each of the nine clauses listed in Consiliency/jevdrill#120 (Consiliency/jevdrill#157 and #159). `coverage.json` gives each `"status": "covered"`, which its note defines as "a control is bound and the gate requires it to pass", and the verifier holds the same clauses, controls and counts as constants. That record "states no run and no result". No run has been reduced with these controls. The nine:

- EC-HOST-1: "Acceptance failures supply bounded rerouting context: the host half".
- EC-HOST-1: "Deactivates at task end, reporting host limitations".
- EC-HOST-2: "That explicit reports enter the same queue".
- EC-HOST-2: "Disconnects include supported resolution advice".
- EC-HOST-4: "The harness may retain its current model: a launch spec that keeps it".
- Scope notes: "the readiness recheck before launch"; "the budget passed after host spawn time"; "ordinary macOS execution staying local"; "the absence of silent forwarding".

One more clause, EC-HOST-3's "A live development or validation evaluation", is outside the plan's reading. It does not block, and a verdict lists it under `outside_reading`.

## No gate

This run has no verdict, so it lists nothing under `produced_if_gates`. No gate exists, and no HOST criterion is closed; a run does not close one.

## Time

At the time of this run the collection had two bounds: the inherited part within ROUTE's own 600 seconds, and HOST's part within 900 seconds. A receipt with a part over its bound is rejected. HOST's bound is now 1,080 seconds, and no run has been made under it. The roadmap says: "Flag proof-cost limits when single-node evaluation exceeds roughly five minutes or cannot report multiple failures" ([roadmap](../specs/phase-plans-v1.md), line 354), and the verifier flags a collection over 300 seconds. The receipts give these times, in seconds:

| Receipt | Inherited part | HOST's part | Total |
| --- | --- | --- | --- |
| Linux | 92.2 | 407.2 | 499.4 |
| macOS | 145.8 | 625.3 | 771.1 |
| Windows | 101.7 | 753.3 | 855.0 |

Each part is inside its bound. No deadline or watchdog expired: each receipt records `"deadline_expired": false` for the inherited call, HOST's command and the companion's tests, and the probes ran to their end on each platform. All three totals are over the five-minute flag, and each receipt carries `proof_cost_target_exceeded: true`.

## Red and green

A run is green only if every job succeeds. The reduce job's reduction step succeeds only if the verdict's `status` is `"passed"`, which needs no receipt error and no clause not covered; only such a verdict lists `IF-0-HOST-1` under `produced_if_gates`.

A run can be red in three ways:

- **A collection stops with an error.** Its receipt holds only that error, its native job fails, and the reduce job stops at its first check.
- **A receipt is rejected by its job's own check,** as when a control fails or a part runs past its bound. Its native job fails, and the reduce job stops at its first check. This run is red this way.
- **The reduction runs to its end and the verdict is `"blocked"`.** Every native job succeeds; the reduction writes the verdict, the reduce step fails, and the next step uploads the verdict as the run's artifact. Its `controls_passed` says whether the reduction found any error other than the clauses not covered.

Any step can also fail or be cancelled, and then there may be no verdict.

## Artifacts

Receipts (`host-native-Linux`, `host-native-Darwin`, `host-native-Windows`) and the verdict (`host-verification`) are artifacts of the run that made them, and GitHub deletes them under its artifact retention. This run has the three receipts and no verdict; they expire on 2027-02-28. GitHub records these digests for them:

| Artifact | Digest |
| --- | --- |
| `host-native-Linux` | `sha256:974e90970f6684e059338aaec6daf605f9771d8ce3a1f46af4654ce981bbb261` |
| `host-native-Darwin` | `sha256:1062a60c6be3a03850b00f0b48577242a48202bcae18af25ce6855eb4950c347` |
| `host-native-Windows` | `sha256:7643a1940cec5e41ac271a6b642a33e03a0720506077ef1a1134d81b2112014f` |

The verifier's outputs under `evidence/HOST/` are ignored by git, and a verdict is never committed. A receipt's digests show that its content is consistent with itself and with the two checkouts; that it came from this run rests on the workflow's artifact boundary, not on the digests. A receipt is not an independent attestation: the code under test ran in the job that wrote it.

## Not shown

- Any criterion: EC-HOST-1 to 4, IF-0-HOST-1 or IF-0-VC-2.
- The gate.
- Any reduction of this run's receipts, and so any result for a control or a clause on any platform.
- The live evaluation outside the plan's reading.
- Anything beyond synthetic software conformance; the plan's ["This plan may not claim"](../plans/phase-plan-v1-HOST.md#this-plan-may-not-claim) applies in full.
- An observed exit-4 deletion answer, on any platform: no receipt of this run holds a deletion answered with exit code 4.
- What a later run, at this pin or another, will record.
- A check of the receipts by anything other than the run that wrote them.
