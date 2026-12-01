# LEARN readiness

"Readiness" is this file's name, not a claim. This page says what LEARN has on `main`, how a run is made, what one run shows and what it does not show. A run does not close a gate or a criterion: closing is the owner's decision, and this page records none. The plan is the [LEARN plan](../plans/phase-plan-v1-LEARN.md); the commands are in [LEARN interfaces](learn-interfaces.md).

## On `main`

- **The verifier,** `scripts/verify_learn_phase.py`. On each native runner it collects one receipt: one unmodified call of the HOST collector, then LEARN's part, which is LEARN's command, the installed control, the companion extras, a static check and a module-provenance probe. Its reduction counts only the three receipts of the workflow run and attempt it is part of.
- **Its tests,** `tests/verification/test_learn_phase.py`.
- **The workflow,** `.github/workflows/learn.yml` (`LEARN verification`): one native job on each of hosted Linux, macOS and Windows, then a reduce job.
- **The records:** `evidence/LEARN/coverage.json`, each clause of the plan's tables with its status, controls and evidence kind; and `evidence/LEARN/spec-delta.json`, the closeout record.
- **The lists:** `evidence/HOST/companion/extra-Linux.json`, `extra-Darwin.json` and `extra-Windows.json`, each holding a repository, a commit, a platform and the ids of that platform's extras, and nothing else.

## How a run is made

```sh
gh workflow run learn.yml --repo Consiliency/jevdrill --ref main -f companion_ref=<40-hex commit SHA>
```

As [`learn.yml` at `6acaa1535`](https://github.com/Consiliency/jevdrill/blob/6acaa15351b340b2d0f0aa374afe1e5348567770/.github/workflows/learn.yml) reads, the workflow runs only when dispatched. Its one input, `companion_ref`, is required, and the native and the reduce jobs each refuse a value that is not the full commit `evidence/HOST/adapter-handoff.json` names. The workflow's permission is `contents: read`, and it references no repository secret. A native job has 45 minutes and the reduce job 15. The reduce job requires every native job to have succeeded, then downloads the receipts and runs `--reduce-only`; the verdict is uploaded only when the reduction ran.

## The run

[Run 46554301160](https://github.com/Consiliency/jevdrill/actions/runs/46554301160) was dispatched on 2026-12-01 (UTC) on `main` at `6acaa15351b340b2d0f0aa374afe1e5348567770`, with the handoff's commit, Consiliency/agent-harness source commit `99259486185ef57ca20acecfea20135fbdc42ba2` (in-tree version 0.7.48). It is attempt 1. Its conclusion is `failure` and its verdict reads `"status": "blocked"`.

| Job | Result as recorded |
| --- | --- |
| [native (ubuntu-latest, Linux)](https://github.com/Consiliency/jevdrill/actions/runs/46554301160/job/142325362935) | `success` |
| [native (macos-latest, Darwin)](https://github.com/Consiliency/jevdrill/actions/runs/46554301160/job/142325362557) | `success` |
| [native (windows-latest, Windows)](https://github.com/Consiliency/jevdrill/actions/runs/46554301160/job/142325363097) | `success` |
| [reduce](https://github.com/Consiliency/jevdrill/actions/runs/46554301160/job/142332150556) | `failure` |

**Why the run reads `failure`.** The reduce step exits with an error whenever the verdict is `blocked`. In the reduce job that step, step 9, is the one that failed. No other step of any job failed; step 18 of the reduce job, a post step, is `skipped`. The verdict's fields are under [The verdict](#the-verdict); what a red run does and does not say is under [Red and green](#red-and-green).

The three receipts name jevdrill at `6acaa1535` and the host integration at `992594861`, each with a clean checkout before and after, and all three name run 46554301160, attempt 1. JEV Drill ran on Python 3.14.10 on all three platforms. Each native job's log prints `"local_errors": []` and `"inherited_errors": []`.

Each receipt records every row below as `passed`. ROUTE's own count in each receipt also reads `"skipped": 0`.

| Rows recorded `passed` | Linux | macOS | Windows |
| --- | --- | --- | --- |
| HOST call: ROUTE's tests | 1,237 | 1,237 | 1,236 |
| HOST call: HOST's command | 571 | 572 | 571 |
| HOST call: the companion's tests | 332 | 196 | 196 |
| HOST call: the discovery child | 14 | 14 | 14 |
| HOST call: the probes | 50 | 51 | 50 |
| LEARN's command | 239 | 239 | 239 |
| The installed control | 1 | 1 | 1 |
| The companion extras | 24 | 24 | 60 |

The installed control is the one LEARN test the `Unit tests` workflow deselects.

## The verdict

The reduce job uploaded the verdict as the run's `learn-verification` artifact. Its fields, quoted:

- `"status": "blocked"`
- `"controls_passed": true`
- `"errors": []`
- `"missing_lists": []`
- `"not_covered": ["EC-LEARN-5/evidence-informs-later-discovery-and-selection"]`
- `inherited_host_reduction`: `"errors": []` and `"not_covered": []`
- `"proof_cost_over_five_minutes": ["Darwin", "Linux", "Windows"]`
- `"produced_if_gates": []`
- `jevdrill.commit` `6acaa15351b340b2d0f0aa374afe1e5348567770`; `companion.commit` `99259486185ef57ca20acecfea20135fbdc42ba2`; `run.run_id` `"46554301160"`, `run.run_attempt` `"1"`

The verdict reads `"status": "blocked"` and lists no gate. Its `not_covered` holds one clause of EC-LEARN-5.

The reduction reported no error for the three receipts. It reported none for the other things it checks, among them the handoff, the coverage record and the closeout record. `"controls_passed": true` records both, and no more:

- A clause not covered, or a missing list, does not change it.
- It is one run, at one commit of each repository.
- The reduction examines receipts written by the job that ran the code under test.

## The clauses

At `6acaa1535`, the commit of the run, [`coverage.json`](https://github.com/Consiliency/jevdrill/blob/6acaa15351b340b2d0f0aa374afe1e5348567770/evidence/LEARN/coverage.json) holds 33 clauses: 32 have the status `covered` and one `not_covered`. A clause with the status `covered` has a control bound to it; that is not a result. Three of the 32 carry limits in the record: `EC-LEARN-2/yields-to-interactive-work` (Consiliency/jevdrill#136), `EC-LEARN-3/one-year-expiry-notices` (#139) and `EC-LEARN-3/deletion-propagation` (#154 and #21). The record's `claim_scope` is `"native_ci_controls_only"`, and its note says "Nothing here is verified: a verdict is the artifact of the learn.yml run that made it."

The one clause is, in the plan's words at that commit, "Comparable evidence can inform later discovery and task selection". The record's `reason`: "Not covered, as the plan says: no path carries LEARN evidence into DiscoveryInputs or into selection, no test sends it either way, and no contract change is planned. It blocks IF-0-LEARN-1 until the owner decides." Those words are about this clause; they do not list what else the gate rests on.

LEARN evidence does not inform later discovery or task selection. What to do about the clause is the owner's decision, and this page records none.

## The evidence kinds

This is about LEARN's commands and the evidence its clauses cite, not about every test in the repository or every child of the run. The [plan at `6acaa1535`](https://github.com/Consiliency/jevdrill/blob/6acaa15351b340b2d0f0aa374afe1e5348567770/plans/phase-plan-v1-LEARN.md#readings-and-points-settled) says:

> **Evidence kinds.** The scheduler evidence is generated configuration: the written entry is parsed and its command run natively; nothing is installed. Every archive key and key-store state is simulated, by an injected key provider or by a replaced `subprocess.run` under `archive_key` (`tests/maintenance/test_maintenance.py:94-105`); `missing` stands for headless Linux, and `locked` behaves identically. The roadmap's rule stands beside both: "Substitute/proxy evidence requires a runner-stamped roadmap amendment before a gate verdict" (`specs/phase-plans-v1.md:354`).

LEARN's command, the installed control and the module probe run with the key-store backend set to one that fails (`scripts/verify_learn_phase.py:64` at that commit). The HOST call and the extras are not given that setting. Nothing here is shown against a real OS key store or an installed scheduler.

## The extras and the lists

`missing_lists` is empty, and each platform's extras' ids equal its committed list. The extras are files of the host integration's own tests, two on every platform and two more on Windows; the plan at `6acaa1535` calls the four "host-platform regressions, cited for no LEARN clause". The rows are 14 of `test_windows_locking.py` and 10 of `test_launcher_liveness.py` on each, and on Windows also 19 of `test_windows_processes.py` and 17 of `test_windows_storage.py`. The lists hold no other test's id. The lists are what run 46539469079 collected and passed; this run collected the same ids.

## The HOST call

The reduction found no error in the HOST part of this run. The HOST call is a repeat of HOST's collection inside a LEARN run, not a HOST run; what HOST reports is in [HOST readiness](host-readiness.md). The HOST witness in each receipt records `"claim_scope": "synthetic_conformance_only"`, `"performance_claims": "insufficient_evidence"` and `"promotion_eligible": false`.

## Time

At `6acaa1535`, the commit of the run, a receipt whose inherited part is over 600 seconds, HOST's part over 1,080 or LEARN's part over 600 is rejected. The [roadmap at that commit](https://github.com/Consiliency/jevdrill/blob/6acaa15351b340b2d0f0aa374afe1e5348567770/specs/phase-plans-v1.md) says: "Flag proof-cost limits when single-node evaluation exceeds roughly five minutes or cannot report multiple failures" (line 354), and the verifier flags a collection over 300 seconds. The receipts give, in seconds, with each child's watchdog as [`tests/conformance/conftest.py` at that commit](https://github.com/Consiliency/jevdrill/blob/6acaa15351b340b2d0f0aa374afe1e5348567770/tests/conformance/conftest.py) sets it (lines 17 and 385):

| Receipt | Inherited part | HOST's part | LEARN's part | Total | Probe child (watchdog 420 at that commit) | Discovery child (watchdog 120 at that commit) |
| --- | --- | --- | --- | --- | --- | --- |
| Linux | 95.09 | 440.79 | 170.91 | 706.87 | 190.41 | 64.02 |
| macOS | 127.69 | 550.27 | 196.69 | 874.77 | 219.00 | 107.04 |
| Windows | 84.42 | 601.30 | 176.04 | 861.88 | 205.65 | 67.37 |

These are one run's figures, not bounds. The two children run inside HOST's part. The total also holds the HOST call's time outside its two parts, under 0.2 s on each platform.

No limit was missed in run 46554301160, and none had been changed between run 46511993487 and that run. The macOS discovery child took 107.04 s of its 120 s watchdog. A reading on file ([Consiliency/jevdrill#177](https://github.com/Consiliency/jevdrill/issues/177#issuecomment-7298596952)) infers that about 34 s of that is one name lookup made by the test fixture's loopback server. It infers the same lookup in run 46539469079, where the child took 81.50 s. The increase over that run is not explained.

Each receipt records `"deadline_expired": false` in all seven places that hold the field. All three totals are over the five-minute flag, and the verdict lists all three platforms under `proof_cost_over_five_minutes`.

## Two other runs

Two earlier runs were dispatched at the same pin. [Run 46511993487](https://github.com/Consiliency/jevdrill/actions/runs/46511993487), at `243770bde`: on macOS limits were missed, among them the probe child's 420 s watchdog; the macOS job failed and no verdict was written; the cause of the slowness is not established. [Run 46539469079](https://github.com/Consiliency/jevdrill/actions/runs/46539469079), at `ca93389d2`: the verdict reads `"status": "blocked"`, with the three lists missing and the same clause not covered.

## Red and green

At `6acaa1535` a reduction that runs to its end writes a `blocked` verdict, because the record holds one clause not covered. The reduce step then exits with an error, so GitHub shows `failure`. That word alone does not say that a control failed: the verdict's `errors` and `inherited_host_reduction` hold what the reduction found.

A run at that commit can also read `failure` with no verdict: a collection stops with an error, or its job's own check rejects its receipt. Its native job then fails, and the reduce job stops at its first check. Any step can also fail or be cancelled.

## Artifacts

The receipts and the verdict are artifacts of the run that made them, and GitHub deletes them under its artifact retention. This run's four expire on 2027-03-01. GitHub records these digests:

| Artifact | Digest |
| --- | --- |
| `learn-native-Linux` | `sha256:03716d4882565a92cbfb085c212452a3884a3ed91294a1688979a714d7b654f2` |
| `learn-native-Darwin` | `sha256:34ae85e7b228feb95fb13b3c36cd797ccbcedba6aa944fb1a548a4249e8e666f` |
| `learn-native-Windows` | `sha256:9320b46b04f3dae2c6d8ef2e8a99ab193f6037b37d73215eea6798418986a71e` |
| `learn-verification` | `sha256:c8026cb29d5d3e3b5bd05987f1acf64a455feca1091db09054f810671e7f5377` |

The verifier's outputs under `evidence/LEARN/` are ignored by git, and a verdict is never committed. A receipt's digests show that its content is consistent with itself and with the two checkouts; that it came from this run rests on the workflow's artifact boundary, not on the digests. A receipt is not an independent attestation: the code under test ran in the job that wrote it.

## Not shown

- That any LEARN criterion is met.
- Any quality, performance, cost or savings.
- A check of the receipts by anything other than the run that wrote them.
- Any other commit of either repository, or that another run would fit these limits.
- The host integration installed from a release: the workflow syncs it from a source checkout at the pinned commit.
- Anything the plan withholds: its ["This plan may not claim"](../plans/phase-plan-v1-LEARN.md#this-plan-may-not-claim) applies in full.
