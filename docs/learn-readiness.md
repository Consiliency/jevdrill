# LEARN readiness

"Readiness" is this file's name, not a claim. This page says what LEARN has on `main`, how a run is made, what one run shows and what it does not show. A run does not close a gate or a criterion: closing is the owner's decision, and the owner's decision is recorded under [The gate](#the-gate). The plan is the [LEARN plan](../plans/phase-plan-v1-LEARN.md); the commands are in [LEARN interfaces](learn-interfaces.md).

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

As [`learn.yml` at `388321ada`](https://github.com/Consiliency/jevdrill/blob/388321ada0781d7508aafa8614841c7b091ea106/.github/workflows/learn.yml) reads, the workflow runs only when dispatched. Its one input, `companion_ref`, is required, and the native and the reduce jobs each refuse a value that is not the full commit `evidence/HOST/adapter-handoff.json` names. The workflow's permission is `contents: read`, and it references no repository secret. A native job has 45 minutes and the reduce job 15. The reduce job requires every native job to have succeeded, then downloads the receipts and runs `--reduce-only`; the verdict is uploaded only when the reduction ran.

## The run

[Run 46593634785](https://github.com/Consiliency/jevdrill/actions/runs/46593634785) was dispatched on 2026-12-01 (UTC) on `main` at `388321ada0781d7508aafa8614841c7b091ea106`, with the handoff's commit, Consiliency/agent-harness source commit `99259486185ef57ca20acecfea20135fbdc42ba2` (in-tree version 0.7.48). It is attempt 1. Its conclusion is `success` and its verdict reads `"status": "passed"`.

| Job | Result as recorded |
| --- | --- |
| [native (ubuntu-latest, Linux)](https://github.com/Consiliency/jevdrill/actions/runs/46593634785/job/142457292989) | `success` |
| [native (macos-latest, Darwin)](https://github.com/Consiliency/jevdrill/actions/runs/46593634785/job/142457292964) | `success` |
| [native (windows-latest, Windows)](https://github.com/Consiliency/jevdrill/actions/runs/46593634785/job/142457292602) | `success` |
| [reduce](https://github.com/Consiliency/jevdrill/actions/runs/46593634785/job/142466082176) | `success` |

**What `success` says.** Every step of the four jobs is recorded `success`. At `388321ada` the reduce step exits with an error unless the verdict reads `"status": "passed"`, so the run's `success` needs the verdict's `"passed"` and is not evidence apart from it. The verdict's `"passed"` does not need the run's `success`: the step that uploads the verdict runs after the reduce step and can fail. Neither closes a criterion or a gate. The verdict's fields are under [The verdict](#the-verdict), the gate under [The gate](#the-gate), and what the word does and does not say under [Red and green](#red-and-green).

The three receipts name jevdrill at `388321ada` and the host integration at `992594861`, each with a clean checkout before and after, and all three name run 46593634785, attempt 1. JEV Drill ran on Python 3.14.10 on all three platforms. Each native job's log prints `"local_errors": []` and `"inherited_errors": []`.

Each receipt records every row below as `passed`. ROUTE's own count in each receipt also reads `"skipped": 0`.

| Rows recorded `passed` | Linux | macOS | Windows |
| --- | --- | --- | --- |
| HOST call: ROUTE's tests | 1,237 | 1,237 | 1,236 |
| HOST call: HOST's command | 574 | 575 | 574 |
| HOST call: the companion's tests | 332 | 196 | 196 |
| HOST call: the discovery child | 14 | 14 | 14 |
| HOST call: the probes | 50 | 51 | 50 |
| LEARN's command | 267 | 267 | 267 |
| The installed control | 1 | 1 | 1 |
| The companion extras | 24 | 24 | 60 |

The installed control is the one LEARN test the `Unit tests` workflow deselects.

## The verdict

The reduce job uploaded the verdict as the run's `learn-verification` artifact. Its fields, quoted:

- `"status": "passed"`
- `"controls_passed": true`
- `"errors": []`
- `"missing_lists": []`
- `"not_covered": []`
- `"deferred": ["EC-LEARN-5/evidence-informs-later-discovery-and-selection"]`
- `inherited_host_reduction`: `"errors": []` and `"not_covered": []`
- `"proof_cost_over_five_minutes": ["Darwin", "Linux", "Windows"]`
- `"produced_if_gates": ["IF-0-LEARN-1"]`
- `jevdrill.commit` `388321ada0781d7508aafa8614841c7b091ea106`; `companion.commit` `99259486185ef57ca20acecfea20135fbdc42ba2`; `run.run_id` `"46593634785"`, `run.run_attempt` `"1"`

The verdict reads `"status": "passed"`. It names one clause of EC-LEARN-5 under `deferred`: that clause is deferred by the roadmap's amendment and is not covered.

The reduction reported no error for the three receipts. It reported none for the other things it checks, among them the handoff, the coverage record, the closeout record and whether the roadmap holds the amendment's passage. `"controls_passed": true` records both. `"status": "passed"` adds that no list is missing and that no clause has the status `not_covered`, among LEARN's clauses or HOST's.

### What `"status": "passed"` means here

In this run, at these two commits, the reduction found:

- three receipts of its own run and attempt, one per platform;
- every control the verifier binds, with its exact count, recorded as `passed` on each platform where it runs;
- in each receipt one HOST call, in whose receipt HOST's own reduction found no error;
- the installed control recorded as `passed`, and each platform's extras' ids equal to its committed list;
- each part inside its bound;
- no clause with the status `not_covered`, and one with the status `deferred`;
- the roadmap at its checkout of jevdrill holding the amendment's passage unchanged.

It means no more than what the reduction checks, of which the list above is part. Its limits:

- One clause of EC-LEARN-5 is deferred and not covered. While the roadmap holds the amendment's passage, the deferred clause changes neither `status` nor `controls_passed`.
- EC-LEARN-2 and EC-LEARN-3, and one clause of EC-LEARN-4, rest in part on substitute evidence ([The evidence kinds](#the-evidence-kinds)).
- The reduction examines receipts written by the job that ran the code under test.
- It is one run, at one commit of each repository.

## The gate

The verdict lists `IF-0-LEARN-1` under `produced_if_gates`. That is what this run's artifact says. A run does not close a gate or a criterion: closing is the owner's decision. This is the `learn.yml` run made after the roadmap's amendment merged ([Consiliency/jevdrill#180](https://github.com/Consiliency/jevdrill/pull/180)). The amendment says of itself: "It closes no criterion and no gate." The plan lists under this gate: "Consumed: IF-0-HOST-1, as the HOST plan defines it."

**The owner's decision.** On 2026-12-01, after closing IF-0-HOST-1 ([HOST readiness](host-readiness.md#the-gate)), the owner closed IF-0-LEARN-1 on run 46593634785, at the two commits above. The owner recorded EC-LEARN-1, EC-LEARN-2, EC-LEARN-3 and EC-LEARN-4 as met, accepting the substitute evidence for EC-LEARN-2 and EC-LEARN-3: generated scheduler configuration, for an installed scheduler; simulated archive keys and key-store states, for a real OS key store. EC-LEARN-4's notices clause rests in part on the same simulated key-store states. Nothing is proven against an installed scheduler or a real OS key store. The owner recorded EC-LEARN-5 as met except for its deferred clause, "Comparable evidence can inform later discovery and task selection". That clause is not covered, stays open, and, for task selection, is EXPERIMENT's to meet for IF-0-EXPERIMENT-1; for discovery, a later paragraph of the roadmap takes it out of v1 as owed after it ([The clauses](#the-clauses)). LEARN evidence does not inform later discovery or task selection.

The limits stay. The closing lifts none, on this page or in the plan. It is the owner's decision about one run at two commits. It is not an independent verification, and it says nothing of quality, performance, cost or savings, or of a later commit or run. The plan's boxes and the closeout record, whose `closeout_status` reads `verification_pending`, are unchanged since that run and do not record this decision.

## The clauses

At `388321ada`, the commit of the run, [`coverage.json`](https://github.com/Consiliency/jevdrill/blob/388321ada0781d7508aafa8614841c7b091ea106/evidence/LEARN/coverage.json) holds 33 clauses: 32 have the status `covered` and one `deferred`. A clause with the status `covered` has a control bound to it; that is not a result. Three of the 32 carry limits in the record: `EC-LEARN-2/yields-to-interactive-work` (Consiliency/jevdrill#136), `EC-LEARN-3/one-year-expiry-notices` (#139) and `EC-LEARN-3/deletion-propagation` (#154 and #21). The record's `claim_scope` is `"native_ci_controls_only"`, and its note says "Nothing here is verified: a verdict is the artifact of the learn.yml run that made it."

The one clause is, in the plan's words at that commit, "Comparable evidence can inform later discovery and task selection". The record gives it the status `deferred`, no control and `"evidence": "none"`. The roadmap's amendment of 2026-12-01 says of it ([roadmap at `388321ada`](https://github.com/Consiliency/jevdrill/blob/388321ada0781d7508aafa8614841c7b091ea106/specs/phase-plans-v1.md), line 359):

> **EC-LEARN-5:** "Comparable evidence can inform later discovery and task selection" is deferred and not covered. It is not required for IF-0-LEARN-1 and stays an open requirement, which EXPERIMENT must meet for IF-0-EXPERIMENT-1. At stamp B's commit nothing in JEV Drill carries LEARN's observations or analysis into discovery or selection.

Stamp B is `learn.yml` run 46554301160 at `6acaa1535`, an earlier run than the one this page reports, and the amendment says that "no gate closes on a stamped run". "Not required for IF-0-LEARN-1" is about this clause; it does not list what the gate rests on.

LEARN evidence does not inform later discovery or task selection. Deferred is not met: nothing in this run covers the clause. A paragraph added to the roadmap below that passage, by the owner's direction of 2026-12-04, takes discovery out of v1 as owed after it; task selection stays EXPERIMENT's to meet for IF-0-EXPERIMENT-1. It changes nothing this page reports of the run or of the gate.

## The evidence kinds

This is about LEARN's commands and the evidence its clauses cite, not about every test in the repository or every child of the run. The [plan at `388321ada`](https://github.com/Consiliency/jevdrill/blob/388321ada0781d7508aafa8614841c7b091ea106/plans/phase-plan-v1-LEARN.md#readings-and-points-settled) says:

> **Evidence kinds.** The scheduler evidence is generated configuration: the written entry is parsed and its command run natively; nothing is installed. In LEARN's evidence every archive key and key-store state is simulated, by an injected key provider, by a replaced `subprocess.run` under `archive_key` (`tests/maintenance/test_maintenance.py:94-105`) or by the verifier's key-store setting (`scripts/verify_learn_phase.py:64`); `missing` stands for headless Linux, and `locked` behaves identically. The roadmap's amendment names both, and with the key-store states EC-LEARN-4's notices clause (`specs/phase-plans-v1.md:360`), under its rule on substitute or proxy evidence (`:354`).

LEARN's command, the installed control and the module probe run with the key-store backend set to one that fails (`scripts/verify_learn_phase.py:64` at that commit). The HOST call and the extras are not given that setting. Nothing here is shown against a real OS key store or an installed scheduler.

The roadmap's rule is: "Substitute/proxy evidence requires a runner-stamped roadmap amendment before a gate verdict" (line 354). Under it the amendment of 2026-12-01 names evidence of that kind ([roadmap at `388321ada`](https://github.com/Consiliency/jevdrill/blob/388321ada0781d7508aafa8614841c7b091ea106/specs/phase-plans-v1.md), line 360):

> **EC-LEARN-2 and EC-LEARN-3** rest in part on substitute evidence (stamp B): generated scheduler configuration, for an installed scheduler; simulated archive keys and key-store states, for a real OS key store. Nothing is proven against either. EC-LEARN-4's notices clause rests in part on the same key-store states.

The plan says that closing the LEARN gate "stays the owner's decision, including whether the substitute evidence satisfies EC-LEARN-2 and 3". The owner's decision of 2026-12-01 is under [The gate](#the-gate).

## The extras and the lists

`missing_lists` is empty, and each platform's extras' ids equal its committed list. The extras are files of the host integration's own tests, two on every platform and two more on Windows; the plan at `388321ada` calls the four "host-platform regressions, cited for no LEARN clause". The rows are 14 of `test_windows_locking.py` and 10 of `test_launcher_liveness.py` on each, and on Windows also 19 of `test_windows_processes.py` and 17 of `test_windows_storage.py`. The lists hold no other test's id. The lists are what run 46539469079 collected and passed; this run collected the same ids.

## The HOST call

The reduction found no error in the HOST part of this run. The HOST call is a repeat of HOST's collection inside a LEARN run, not a HOST run; what HOST reports is in [HOST readiness](host-readiness.md). The HOST witness in each receipt records `"claim_scope": "synthetic_conformance_only"`, `"performance_claims": "insufficient_evidence"` and `"promotion_eligible": false`.

## Time

At `388321ada`, the commit of the run, a receipt whose inherited part is over 600 seconds, HOST's part over 1,080 or LEARN's part over 600 is rejected. The [roadmap at that commit](https://github.com/Consiliency/jevdrill/blob/388321ada0781d7508aafa8614841c7b091ea106/specs/phase-plans-v1.md) says: "Flag proof-cost limits when single-node evaluation exceeds roughly five minutes or cannot report multiple failures" (line 354), and the verifier flags a collection over 300 seconds. The receipts give, in seconds, with each child's watchdog as [`tests/conformance/conftest.py` at that commit](https://github.com/Consiliency/jevdrill/blob/388321ada0781d7508aafa8614841c7b091ea106/tests/conformance/conftest.py) sets it (lines 17 and 24):

| Receipt | Inherited part | HOST's part | LEARN's part | Total | Probe child (watchdog 420 at that commit) | Discovery child (watchdog 240 at that commit) |
| --- | --- | --- | --- | --- | --- | --- |
| Linux | 98.93 | 468.97 | 170.18 | 738.17 | 196.16 | 65.76 |
| macOS | 148.00 | 513.42 | 183.66 | 845.22 | 221.96 | 97.73 |
| Windows | 106.56 | 793.56 | 244.65 | 1,144.91 | 272.85 | 89.29 |

These are one run's figures, not bounds. The two children run inside HOST's part. The total also holds the HOST call's time outside its two parts, under 0.2 s on each platform.

Each part is inside its bound, no receipt records an expired deadline and neither watchdog expired in run 46593634785. One of the two watchdogs had been changed before it: the discovery child's, from 120 s to 240 s ([Consiliency/jevdrill#179](https://github.com/Consiliency/jevdrill/pull/179)), after `learn.yml` run 46554301160 and before any later `learn.yml` or `host.yml` run. No verifier checks the two children's seconds. These are one run's figures, not bounds, and they show no limit to be right, generous or safe.

Each receipt records `"deadline_expired": false` in all seven places that hold the field. All three totals are over the five-minute flag, and the verdict lists all three platforms under `proof_cost_over_five_minutes`.

## Earlier runs

Three earlier `learn.yml` runs were dispatched at the same pin, each at an earlier commit of jevdrill. [Run 46511993487](https://github.com/Consiliency/jevdrill/actions/runs/46511993487), at `243770bde`: on macOS limits were missed, among them the probe child's 420 s watchdog; the macOS job failed and no verdict was written; the cause of the slowness is not established. [Run 46539469079](https://github.com/Consiliency/jevdrill/actions/runs/46539469079), at `ca93389d2`: the verdict reads `"status": "blocked"`, with the three lists missing and one clause under `not_covered`. [Run 46554301160](https://github.com/Consiliency/jevdrill/actions/runs/46554301160), at `6acaa1535`: the verdict reads `"status": "blocked"`, with no list missing and the same clause under `not_covered`; the amendment names this run as stamp B.

## Red and green

At `388321ada` neither LEARN's record nor HOST's holds a clause with the status `not_covered`. So a reduction that finds no error and no missing list writes a `passed` verdict, the reduce step succeeds, and GitHub shows `success` if every other step did. That word alone does not say that a criterion is met or a gate closed: it says that the reduction ran to its end and found nothing that blocks. The verifier accepts the status `deferred` for the one clause only, and only while the roadmap at the checkout holds the amendment's passage unchanged. In the verifier's words that check "cannot show that the passage is in force".

A run at that commit reads `failure` with a `blocked` verdict when the reduction runs to its end and finds an error or a missing list. It can also read `failure` with no verdict: a collection stops with an error, or its job's own check rejects its receipt. Its native job then fails, and the reduce job stops at its first check. Any step can also fail or be cancelled.

## Artifacts

The receipts and the verdict are artifacts of the run that made them, and GitHub deletes them under its artifact retention. This run's four expire on 2027-03-01. GitHub records these digests:

| Artifact | Digest |
| --- | --- |
| `learn-native-Linux` | `sha256:036f094dbc72960019aef50e9abb9b420a0e98fb6812df5d8ea4a8b8b5037497` |
| `learn-native-Darwin` | `sha256:b294cb94982db62f110b307c1dc372389a4e185dc8e6188894f5d8c44bc74ea1` |
| `learn-native-Windows` | `sha256:426f3721f5c8bbe850e27561b4500e25e43823be5f83d95f6fccdf0f75ea35af` |
| `learn-verification` | `sha256:5182361743c3904f0a7787ce5221ae250de004747425d9aae9ae873f4b669f2d` |

The verifier's outputs under `evidence/LEARN/` are ignored by git, and a verdict is never committed. A receipt's digests show that its content is consistent with itself and with the two checkouts; that it came from this run rests on the workflow's artifact boundary, not on the digests. A receipt is not an independent attestation: the code under test ran in the job that wrote it.

## Not shown

- By the run itself, that any LEARN criterion is met or that IF-0-LEARN-1 is closed. Those are the owner's decisions ([The gate](#the-gate)).
- That the deferred clause is met, or that JEV Drill uses what it learns in later discovery or task selection.
- Anything against an installed scheduler or a real OS key store.
- Any quality, performance, cost or savings.
- A check of the receipts by anything other than the run that wrote them.
- Any other commit of either repository, or that another run would stay inside these bounds, deadlines and watchdogs.
- The host integration installed from a release: the workflow syncs it from a source checkout at the pinned commit.
- Anything the plan withholds: its ["This plan may not claim"](../plans/phase-plan-v1-LEARN.md#this-plan-may-not-claim) applies in full.
