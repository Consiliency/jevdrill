# HOST readiness

"Readiness" is this file's name, not a claim. This page says what HOST has on `main`, how a run is made, what one run shows and what it does not show. A run does not close a gate or a criterion: closing is the owner's decision, and the owner's decisions are recorded under [The gate](#the-gate). The plan is the [HOST plan](../plans/phase-plan-v1-HOST.md); the host integration's interfaces are in [HOST interfaces](host-interfaces.md).

## On `main`

- **The verifier,** `scripts/verify_host_phase.py`. On each native runner it collects one receipt in two timed parts. The inherited part is one call of the ROUTE collector, with ROUTE's own command. HOST's part is the rest: HOST's controls, in a command of the HOST collector's own; the companion's own tests at the pinned commit; and the witness the conformance fixture writes. Its reduction counts only the three receipts that record the workflow run and attempt it is part of; a receipt that records no workflow run, or another run or attempt, is a diagnostic, and the reduction rejects it.
- **Its tests,** `tests/verification/test_host_phase.py`.
- **The workflow,** `.github/workflows/host.yml` (`HOST verification`): one native job on each of hosted Linux, macOS and Windows, then a reduce job.
- **The conformance tests and probes:** `tests/conformance/` (a fixture module, seven test files and one fixture) and `research/evaluation/host/test_bridge_probe.py` and `test_baseline_probe.py`, beside the synthetic protocol `research/evaluation/host/protocol.json`. The conformance tests are among the verifier's controls, and the conformance fixture runs the two probes in a child process.
- **The records:** [`evidence/HOST/coverage.json`](../evidence/HOST/coverage.json), each clause of the plan's tables with its status and controls; [`evidence/HOST/spec-delta.json`](../evidence/HOST/spec-delta.json), the closeout record, whose `closeout_status` is `verification_pending`; and [`evidence/HOST/adapter-handoff.json`](../evidence/HOST/adapter-handoff.json), which names the pinned host-integration commit, its package version and the digests of five modules. It names Consiliency/agent-harness source commit `99259486185ef57ca20acecfea20135fbdc42ba2` (in-tree version 0.7.48). The run this page reports was made at that commit.

## How a run is made

```sh
gh workflow run host.yml --repo Consiliency/jevdrill --ref main -f companion_ref=<40-hex commit SHA>
```

The workflow runs only when dispatched. Its one input, `companion_ref`, is required. Before the host integration is checked out, the native and the reduce jobs each refuse a value that is not the full commit `adapter-handoff.json` names. The workflow's permission is `contents: read`, and it references no repository secret. Each native job syncs the host integration and runs `verify_host_phase.py --local-only`; the reduce job requires every native job to have succeeded, then downloads the native receipts and runs `--reduce-only`.

## The run

[Run 46588521013](https://github.com/Consiliency/jevdrill/actions/runs/46588521013) was dispatched on 2026-12-01 (UTC) on `main` at `388321ada0781d7508aafa8614841c7b091ea106`, with the handoff's commit, source commit `992594861` (in-tree version 0.7.48). It is attempt 1. Its conclusion is `success`.

| Job | Result as recorded |
| --- | --- |
| [native (ubuntu-latest, Linux)](https://github.com/Consiliency/jevdrill/actions/runs/46588521013/job/142440259824) | `success` |
| [native (macos-latest, Darwin)](https://github.com/Consiliency/jevdrill/actions/runs/46588521013/job/142440259467) | `success` |
| [native (windows-latest, Windows)](https://github.com/Consiliency/jevdrill/actions/runs/46588521013/job/142440259922) | `success` |
| [reduce](https://github.com/Consiliency/jevdrill/actions/runs/46588521013/job/142445596015) | `success` |

The three receipts name jevdrill at `388321ada` and the host integration at `992594861`, each with a clean checkout before and after, and all three name run 46588521013, attempt 1. JEV Drill ran on Python 3.14.10 on all three platforms. Each native job's own check reported no error (`"local_errors": []` in each job's log).

Each receipt records every row of its commands as `passed`, with no skip:

| Rows recorded `passed` | Linux | macOS | Windows |
| --- | --- | --- | --- |
| Inherited command (ROUTE's) | 1,237 | 1,237 | 1,236 |
| HOST's command | 574 | 575 | 574 |
| The companion's tests | 332 | 196 | 196 |
| The discovery child | 14 | 14 | 14 |
| The probes | 50 | 51 | 50 |

## The verdict

The reduce job uploaded the verdict as the run's `host-verification` artifact (digest `sha256:0832c8554fb55e4d1d6fcde576d86f31b4a2f72545ef4ad6450ffca60269f73d`; it expires on 2027-03-01). Its fields, quoted:

- `"status": "passed"`
- `"controls_passed": true`
- `"errors": []`
- `"not_covered": []`
- `"outside_reading": ["EC-HOST-3/live-evaluation"]`
- `"produced_if_gates": ["IF-0-HOST-1"]`
- `"proof_cost_over_five_minutes": ["Darwin", "Linux", "Windows"]`
- `jevdrill.commit` `388321ada0781d7508aafa8614841c7b091ea106`; `companion.commit` `99259486185ef57ca20acecfea20135fbdc42ba2`; `run.run_id` `"46588521013"`, `run.run_attempt` `"1"`

### What `"status": "passed"` means here

In this run, at these two commits, the reduction found:

- three receipts of its own run and attempt, one per platform;
- every control the verifier binds, with its exact count, recorded as `passed` on each platform where it runs;
- the companion at the handoff's commit, clean before and after, with no selected test failed or skipped, and its contract copies equal to jevdrill's;
- each part inside its bound;
- no clause of `coverage.json` with the status `not_covered`.

It means no more than that. Its limits:

- The evidence is synthetic software conformance, and no model was called. Each receipt records `"claim_scope": "synthetic_conformance_only"` and `"promotion_eligible": false`.
- The reduction examines receipts written by the job that ran the code under test.
- It is one run, at one commit of each repository.
- The clauses carry the limits listed below.

## The gate

The verdict lists `IF-0-HOST-1` under `produced_if_gates`. That is what this run's artifact says. A run does not close a gate or a criterion: closing is the owner's decision. This is the `host.yml` run made after the roadmap's amendment merged (Consiliency/jevdrill#180). The amendment says of itself: "It closes no criterion and no gate."

**The owner's decisions.** On 2026-11-30 the owner recorded EC-HOST-1, EC-HOST-2 and EC-HOST-4 as met on `host.yml` run 46477551406, at jevdrill `113d10309` and the same host-integration commit. That is an earlier run than the one this page reports. On 2026-12-01 the owner closed IF-0-HOST-1 on run 46588521013, at jevdrill `388321ada` and host-integration commit `992594861`, and recorded EC-HOST-3 as met on synthetic evidence, with no live evaluation and no performance claim ([EC-HOST-3](#ec-host-3)).

The limits stay. The closing lifts none, on this page or in the plan. It is the owner's decision about one run at two commits. It is not an independent verification, and it says nothing of quality, performance, cost or savings, of a later commit or run, or of the host integration installed from a release. The plan's boxes and the closeout record, whose `closeout_status` reads `verification_pending`, are unchanged since that run and do not record these decisions.

## The nine clauses

On `main` the verifier requires a control for each of the nine clauses listed in Consiliency/jevdrill#120 (Consiliency/jevdrill#157, #159 and #165). `coverage.json` gives each `"status": "covered"`, which its note defines as "a control is bound and the gate requires it to pass", and the verifier holds the same clauses, controls and counts as constants. That record "states no run and no result". The nine, each with the limit `coverage.json` quotes for it, where it has one, as that record reads at `388321ada`, the commit of the run ([the file at that commit](https://github.com/Consiliency/jevdrill/blob/388321ada0781d7508aafa8614841c7b091ea106/evidence/HOST/coverage.json)):

- EC-HOST-1: "Acceptance failures supply bounded rerouting context: the host half".
- EC-HOST-1: "Deactivates at task end, reporting host limitations".
- EC-HOST-2: "That explicit reports enter the same queue". Its twelve limits, word for word:
  - delivery order unconstrained, later losses counted queue-wide
  - Row 114's limb "not accepted without its caller being told": every call returns `queued`.
  - Any later loss other than deletion; expiry and overflow are not provoked.
  - Isolation between two runs of one task; A and B are of different tasks.
  - A report sent while an executor process is alive; E1 and E3 are sent while the run's handle is active, before the launcher starts the process.
  - A write that completes between the hook's return and the read that follows it; that read is made by a new process.
  - who may call the hook
  - isolation beyond retained handles in one adapter and process, past 256 handles or across a restart
  - concurrent calls
  - delivery or its order
  - what refusals or storage errors leave
  - durability beyond "committed and readable by another process"
- EC-HOST-2: "Disconnects include supported resolution advice".
- EC-HOST-4: "The harness may retain its current model: a launch spec that keeps it".
- Scope note: "the readiness recheck before launch". This clause has no `limit` field in `coverage.json`. The control added by Consiliency/jevdrill#164 has two cases, each launching a task linked to a discovery with the clock patched: readiness expires in one during the launch-time `inspect-discovery` recheck and in the other during the `started` write, and each launch is refused with the executor not entered and no attempt charged. These two cases exercise no other moment of a linked launch.
- Scope note: "the budget passed after host spawn time". Limit: "a start outrunning the reserve tells the child it has more time than it has; the host's deadline ends the call; repeated flags pass".
- Scope note: "ordinary macOS execution staying local". Limits: "That the item 8 peer is the requested command line. The control shows that the rendezvous peer, by the kernel's report of its pid, is a process on this machine that descends from the probe, is or descends from the process the launcher reports having started, and held the one-time value written only in the requested executor's file. A launcher that starts another local process, hands it the executor's rendezvous code and reports it as the command would pass."; "that the child's own work stays local"; "leased launches".
- Scope note: "the absence of silent forwarding". This clause has no `limit` field in `coverage.json`. The control added by Consiliency/jevdrill#164 observes only the refusal of a leased launch with the platform read as macOS, at four entry points. It watches process, fork and thread starts and the `socket.`, `http.client.`, `urllib.`, `ftplib.` and `smtplib.` audit events, and only during the launcher call. On Linux and Windows the platform is set, not native. A forward by another means, such as a file or pipe written for another process to send, or one made by a caller after the refusal returns, is not observed.

## EC-HOST-3

The plan's reading of EC-HOST-3 says what evidence it counts, not that the criterion is closed: "Covered by the three-platform contract suites and the frozen synthetic protocol run through the routed path. Every performance claim is recorded as `insufficient_evidence` and the evaluation is labelled synthetic. A live evaluation is outside this reading." ([HOST plan](../plans/phase-plan-v1-HOST.md#readings-and-points-settled)). Each receipt's witness records `"claim_scope": "synthetic_conformance_only"`, `"performance_claims": "insufficient_evidence"` and `"holdouts_opened": false`. The clause "A live development or validation evaluation" is outside that reading: no live evaluation was run, and the verdict lists it under `outside_reading`.

The roadmap's amendment of 2026-12-01 names that evidence, under the roadmap's rule on substitute evidence (line 354): "EC-HOST-3 rests on synthetic evidence (stamp A): the contract suites on three platforms and the fixed protocol of six made-up cases. It stands in for the independent evaluations the criterion asks for. No performance claim follows." ([roadmap](../specs/phase-plans-v1.md), line 358). Stamp A is `host.yml` run 46477551406 at `113d10309`, an earlier run than the one this page reports, and the amendment says that "no gate closes on a stamped run". The plan adds: "Whether that closes the criterion is the owner's decision at the gate." The owner's decision of 2026-12-01 is under [The gate](#the-gate).

## Time

The collection has two bounds: the inherited part within ROUTE's own 600 seconds, and HOST's part within 1,080 seconds. A receipt with a part over its bound is rejected. The roadmap says: "Flag proof-cost limits when single-node evaluation exceeds roughly five minutes or cannot report multiple failures" ([roadmap](../specs/phase-plans-v1.md), line 354), and the verifier flags a collection over 300 seconds. The receipts give these times, in seconds:

| Receipt | Inherited part | HOST's part | Total |
| --- | --- | --- | --- |
| Linux | 103.29 | 463.89 | 567.18 |
| macOS | 140.65 | 580.60 | 721.25 |
| Windows | 86.82 | 601.01 | 687.83 |

Each part is inside its bound. No deadline or watchdog expired: each receipt records `"deadline_expired": false` for the inherited call, HOST's command and the companion's tests, and the probes ran to their end on each platform. All three totals are over the five-minute flag, each receipt carries `proof_cost_target_exceeded: true`, and the verdict lists all three platforms under `proof_cost_over_five_minutes`.

The receipts also record two children's seconds, which no verifier checks. The probe child took 195.37, 244.83 and 207.61 s (Linux, macOS, Windows) under its 420 s watchdog. The companion's discovery child took 66.26, 103.51 and 67.57 s under the 240 s watchdog of `tests/conformance/conftest.py` at the run's commit. Neither watchdog expired in this run. One of them had been changed before it: the discovery child's, from 120 s to 240 s (Consiliency/jevdrill#179). These are one run's figures, not bounds, and they show no limit to be right, generous or safe.

## Red and green

A run is green only if every job succeeds. The reduce job's reduction step succeeds only if the verdict's `status` is `"passed"`, which needs no receipt error and no clause not covered; only such a verdict lists `IF-0-HOST-1` under `produced_if_gates`. This run is green in that sense: each of its four jobs records `success`.

A run can be red in three ways:

- **A collection stops with an error.** Its receipt holds only that error, its native job fails, and the reduce job stops at its first check.
- **A receipt is rejected by its job's own check,** as when a control fails or a part runs past its bound. Its native job fails, and the reduce job stops at its first check.
- **The reduction runs to its end and the verdict is `"blocked"`.** Every native job succeeds; the reduction writes the verdict, the reduce step fails, and the next step uploads the verdict as the run's artifact. Its `controls_passed` says whether the reduction found any error other than the clauses not covered.

Any step can also fail or be cancelled, and then there may be no verdict.

## Artifacts

Receipts (`host-native-Linux`, `host-native-Darwin`, `host-native-Windows`) and the verdict (`host-verification`) are artifacts of the run that made them, and GitHub deletes them under its artifact retention. This run's four expire on 2027-03-01. GitHub records these digests for them:

| Artifact | Digest |
| --- | --- |
| `host-native-Linux` | `sha256:7451344ae5cd1f4aebec3d1364288ed2713c4085cb064ec88b4a6965cc4553b3` |
| `host-native-Darwin` | `sha256:550dbc4710300116c8d7e1f9564efd1b775da96ab5f4396a3e48f8438f586a00` |
| `host-native-Windows` | `sha256:1b3d3e76d0dc9b32b220b34f93f9edc12dfe005d77751d1726be36064856f06a` |
| `host-verification` | `sha256:0832c8554fb55e4d1d6fcde576d86f31b4a2f72545ef4ad6450ffca60269f73d` |

The verifier's outputs under `evidence/HOST/` are ignored by git, and a verdict is never committed. A receipt's digests show that its content is consistent with itself and with the two checkouts; that it came from this run rests on the workflow's artifact boundary, not on the digests. A receipt is not an independent attestation: the code under test ran in the job that wrote it.

## Not shown

- Any quality, performance, cost or savings.
- The live evaluation outside the plan's reading.
- Anything beyond synthetic software conformance; the plan's ["This plan may not claim"](../plans/phase-plan-v1-HOST.md#this-plan-may-not-claim) applies in full.
- A check of the receipts by anything other than the run that wrote them.
- Any other commit of either repository, or any later run.
- The host integration installed from a release: the workflow syncs it from a source checkout at the pinned commit.
- An observed exit-4 deletion answer, on any platform: no receipt of this run holds a deletion answered with exit code 4.
