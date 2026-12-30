# EXPERIMENT readiness

"Readiness" is this file's name, not a claim. This page says what EXPERIMENT has on `main`, how a run is made, what one run shows and what it does not show. **The run's verdict reads `"status": "blocked"`, and it is built to read so.** Two later runs are named under [Later runs](#later-runs): the first reads the same, and the second reads `"blocked"` with 13 clauses not covered where this one has 14. No EXPERIMENT criterion is verified and no gate is produced. A run does not close a gate or a criterion: closing is the owner's decision, and no decision of the owner on EXPERIMENT exists. The plan is the [EXPERIMENT plan](../plans/phase-plan-v1-EXPERIMENT.md); the commands are in [EXPERIMENT interfaces](experiment-interfaces.md).

## On `main`

- **The verifier,** `scripts/verify_experiment_phase.py`. On each native runner it collects one receipt: one unmodified call of the LEARN collector, then EXPERIMENT's part, which is its own command, a static check and a module-provenance probe. In the runtime job it runs the restricted-runtime proof, `scripts/verify_development_runtime.py`, and writes that proof's receipt. Its reduction counts only the receipts of the workflow run and attempt it is part of.
- **Its tests,** `tests/verification/test_experiment_phase.py` and `tests/verification/test_development_runtime.py`.
- **The workflow,** `.github/workflows/experiment-phase.yml` (`EXPERIMENT verification`): one native job on each of hosted Linux, macOS and Windows, a runtime job on hosted Linux, then a reduce job.
- **The records:** `evidence/EXPERIMENT/coverage.json`, each clause of the plan's tables with its status, controls and evidence kind; and `evidence/EXPERIMENT/spec-delta.json`, the closeout record.

## How a run is made

```sh
gh workflow run experiment-phase.yml --repo Consiliency/jevdrill --ref main -f companion_ref=<40-hex commit SHA>
```

As [`experiment-phase.yml` at `54b98a08c`](https://github.com/Consiliency/jevdrill/blob/54b98a08c59b7587c54f426f1f45618713136cfe/.github/workflows/experiment-phase.yml) reads, the workflow runs only when dispatched, and every job stops first on a ref other than `main`. Its one input, `companion_ref`, is required, and the native and the reduce jobs each refuse a value that is not the full commit `evidence/HOST/adapter-handoff.json` names. The workflow's permission is `contents: read`; it references no repository secret and logs in to no registry. A native job has 60 minutes, the runtime and the reduce jobs 15 each.

The runtime job pulls the container image by its pinned digest, starts it twice with no network and prints the time of each start, and then runs the proof. The reduce job requires every native job and the runtime job to have succeeded, then downloads their files and runs `--reduce-only`; the verdict is uploaded only when the reduction ran.

**The reduce job fails by design.** The verifier exits with an error for any verdict but `"passed"`, and the verdict is `"blocked"` while any clause is not covered. So a run in which every part works reads `failure`: four jobs `success`, the reduce job `failure` at the reduction's step, the verdict uploaded. See [Red and green](#red-and-green).

## The run

[Run 47219697374](https://github.com/Consiliency/jevdrill/actions/runs/47219697374) was dispatched on 2026-12-03 (UTC) on `main` at `54b98a08c59b7587c54f426f1f45618713136cfe`, with the handoff's commit, Consiliency/agent-harness source commit `99259486185ef57ca20acecfea20135fbdc42ba2`. It is attempt 1. Its conclusion is `failure` and its verdict reads `"status": "blocked"`.

| Job | Result as recorded |
| --- | --- |
| [native (ubuntu-latest, Linux)](https://github.com/Consiliency/jevdrill/actions/runs/47219697374/job/144658387327) | `success` |
| [native (macos-latest, Darwin)](https://github.com/Consiliency/jevdrill/actions/runs/47219697374/job/144658387189) | `success` |
| [native (windows-latest, Windows)](https://github.com/Consiliency/jevdrill/actions/runs/47219697374/job/144658387464) | `success` |
| [runtime](https://github.com/Consiliency/jevdrill/actions/runs/47219697374/job/144658386592) | `success` |
| [reduce](https://github.com/Consiliency/jevdrill/actions/runs/47219697374/job/144671029488) | `failure`, at the reduction's step |

In the reduce job the two steps that require the other jobs' results, and both downloads, are recorded `success`; the reduction's step is recorded `failure`; the step that uploads the verdict is recorded `success`.

The three native receipts name jevdrill at `54b98a08c`, with a clean checkout, and run 47219697374, attempt 1. JEV Drill ran on Python 3.14.10 on all three platforms. Each receipt records every row below as `passed`, each command's exit code as 0 and no expired deadline.

| Rows recorded `passed` | Linux | macOS | Windows |
| --- | --- | --- | --- |
| LEARN call: LEARN's command | 267 | 267 | 267 |
| LEARN call: the installed control | 1 | 1 | 1 |
| EXPERIMENT's own command | 567 | 567 | 567 |

The LEARN call is a repeat of LEARN's collection inside an EXPERIMENT run, and it holds a repeat of HOST's; neither is a LEARN or a HOST run. What those phases report is in [LEARN readiness](learn-readiness.md) and [HOST readiness](host-readiness.md).

### The runtime job

The runtime job's receipt reads `"status": "passed"`. It records docker 29.4.2, the pinned reference `docker.io/library/node:24-bookworm-slim@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54` and the same digest as the local image id, eleven named checks, all `true`, 12 runtime tests and 2 recorded tests with no failure, and `"paid_calls": 0`. Its own `limitations` read: "Local synthetic provider responses do not establish model quality." and "This proof does not enable general host execution or policy promotion."

**The proof ran on an image the workflow had already started.** The job's log prints `first start of the pinned image: 2985 ms` and `second start of the pinned image: 156 ms`, and the proof ran after both. The product's readiness probe allows a container's start 2 seconds and denies the request otherwise. In the earlier run, which had no such step, the first of the 12 runtime tests was denied ([Earlier run](#earlier-run)). That a slow first start was the cause there is supported by these two times and is not shown: the probe records no reason. **This run says nothing of a host's first request,** and whether a first request should be denied after 2 seconds is open in Consiliency/jevdrill#250.

**Changed since these runs.** The product now allows the container check 5 seconds, and `docker info` 5 seconds where it allowed 1 (Consiliency/jevdrill#250). Every mention of 2 seconds on this page is of the limit when the runs were made. No run has been made with the new limits.

## The verdict

The reduce job uploaded the verdict as the run's `experiment-verification` artifact. Selected fields of it, quoted; the artifact holds the rest:

- `"status": "blocked"`
- `"controls_passed": true`
- `"errors": []`
- `"runtime_errors": []`
- `"not_covered"`: 14 clauses, listed under [The clauses](#the-clauses)
- `"deferred": ["EC-LEARN-5/evidence-informs-later-discovery-and-selection"]`
- `inherited_learn_reduction`: `"errors": []`, `"inherited_host_errors": []`, `"missing_lists": []`, `"not_covered": []` and `"host_not_covered": []`
- `runtime`: `"status": "passed"`, with the reference and image id above
- `"proof_cost_over_five_minutes": ["Darwin", "Linux", "Windows"]`
- `"ref": "refs/heads/main"`, `"on_main": true`
- `"produced_if_gates": []`
- `jevdrill.commit` `54b98a08c59b7587c54f426f1f45618713136cfe`; `companion.commit` `99259486185ef57ca20acecfea20135fbdc42ba2`; `run.run_id` `"47219697374"`, `run.run_attempt` `"1"`

### What `"status": "blocked"` means here

At `54b98a08c` the verifier writes `"blocked"` when it finds any error, any missing list, any clause with the status `not_covered` in EXPERIMENT's, LEARN's or HOST's record, the deferred clause, or a ref other than `main`. In this run it is `"blocked"` for two of those: the 14 clauses not covered, and the deferred clause. Either alone blocks.

`"controls_passed": true` says less than its name may suggest. It records that the reduction reported no error: for the three native receipts, for the runtime receipt, and for LEARN's and HOST's parts inside them. It is about the controls the verifier binds, in this run, at these two commits. It does not say that a clause not covered is covered, and it is not a result for the phase.

Its limits:

- 14 clauses are not covered and one is deferred. No control exists for any of the 15.
- The controls are software checks on synthetic stores, stand-in servers on loopback and synthetic keys. No model was called, and no provider.
- The runtime proof ran on an image already started ([The runtime job](#the-runtime-job)).
- The reduction examines receipts written by the jobs that ran the code under test.
- It is one run, at one commit of each repository.

## The gate

The verdict lists nothing under `produced_if_gates`: IF-0-EXPERIMENT-1 is not produced. The plan says the whole-phase verdict is `blocked` by design, and that owner inputs alone do not change it: "that takes an amendment naming the evidence and its controls." No decision of the owner on an EXPERIMENT criterion or on this gate exists.

## The clauses

At `54b98a08c`, the commit of the run, [`coverage.json`](https://github.com/Consiliency/jevdrill/blob/54b98a08c59b7587c54f426f1f45618713136cfe/evidence/EXPERIMENT/coverage.json) holds 60 clauses: 45 have the status `covered`, 14 `not_covered` and one `deferred`. A clause with the status `covered` has a control bound to it; that is not a result.

The 14, with what the verdict's `needs` gives for each, quoted:

| Clause | Needs |
| --- | --- |
| `EC-EXPERIMENT-2/immediate-host-accepted-path/host-side` | the host integration: the draft has no agent-harness comparison adapter or tests |
| `EC-EXPERIMENT-2/observed-work-retains-host-isolation` | the host integration, and a test |
| `EC-EXPERIMENT-2/respect-contention` | a test that does not exist: no experiment code receives JD-074's contention report |
| `EC-EXPERIMENT-2/shadow-runs-never-duplicate-external-side-effects` | a test that does not exist: none exercises a side effect |
| `EC-EXPERIMENT-3/blinded-evaluation-on-held-out-and-regression-cases/as-evidence` | an owner input: a private held-out set |
| `EC-EXPERIMENT-3/predefined-quality-floors-and-tolerances/values` | an owner input: the Q-12 and Q-13 tolerances |
| `EC-EXPERIMENT-4/ambiguous-cross-domain-no-guidance-objective-change-differing-needs` | an owner input: a study authority, and the Q-12 and Q-13 tolerances |
| `EC-EXPERIMENT-4/executor-scores-alone-cannot-close` | an owner input: a study authority, and the Q-12 and Q-13 tolerances |
| `EC-EXPERIMENT-4/null-results-justify-no-benefit-or-promotion-claim` | an owner input: a study authority, and the Q-12 and Q-13 tolerances |
| `EC-EXPERIMENT-4/predeclared-choices-and-independent-outcome-checks` | an owner input: a study authority, and the Q-12 and Q-13 tolerances |
| `EC-EXPERIMENT-4/preregistered-evaluation-against-contract-baselines` | an owner input: a study authority, and the Q-12 and Q-13 tolerances |
| `EC-EXPERIMENT-4/report-errors-outcomes-overhead-and-cost-with-uncertainty` | an owner input: a study authority, and the Q-12 and Q-13 tolerances |
| `EC-EXPERIMENT-4/unsuitable-controls-expose-always-admit-and-all-default` | an owner input: a study authority, and the Q-12 and Q-13 tolerances |
| `scope/no-retry-or-fallback/fallback` | a test that does not exist: none observes another endpoint |

Nine of the 14 name an owner input, two the host integration and three a test that does not exist. Naming an input is not a request: the plan lists its owner inputs and asks for none. No study that could cover one of them is authorized or able to run from `main`. A smaller study, of Jev's choices alone (the plan's SL-26), ran once on 2026-12-30 and failed ([result](jev-study-result.md)); it covers none of these clauses.

Since that commit one of the 14 has been given controls: `scope/no-retry-or-fallback/fallback` is bound to two tests (by the pull request that adds this paragraph), and `coverage.json` on `main` holds 46 clauses `covered`, 13 `not_covered` and one `deferred`. Run 47320024141, made after that, lists the other 13 under `not_covered` ([Later runs](#later-runs)), and the gate stays blocked as before. A control bound to a clause is not a result.

The deferred clause is LEARN's, "Comparable evidence can inform later discovery and task selection". The roadmap's amendment of 2026-12-01 defers it from IF-0-LEARN-1 and says EXPERIMENT must meet it for IF-0-EXPERIMENT-1. A paragraph added below that amendment, by the owner's direction of 2026-12-04, changes this for discovery: discovery is out of v1 and owed after it, and task selection stays EXPERIMENT's to meet. The verifier does not tell the two halves apart: it lists the one clause as deferred, and that blocks. Deferred is not met: nothing in this run covers it.

## Time

At `54b98a08c` a receipt whose LEARN call or whose EXPERIMENT part is over its bound is rejected; EXPERIMENT's part has 600 seconds. The reduction reported no error. The receipts give, in seconds:

| Receipt | LEARN call | EXPERIMENT's part | Total |
| --- | --- | --- | --- |
| Linux | 811.52 | 193.72 | 1,005.24 |
| macOS | 1,038.19 | 213.04 | 1,251.23 |
| Windows | 965.11 | 189.64 | 1,154.75 |

These are one run's figures, not bounds, and they show no limit to be right, generous or safe. All three totals are over the five-minute flag, and the verdict lists all three platforms under `proof_cost_over_five_minutes`.

## Earlier run

[Run 47204737279](https://github.com/Consiliency/jevdrill/actions/runs/47204737279), on `main` at `d1499f63c`, ended before the reduction and wrote no verdict. Its native Windows job failed when the Python process crashed in LEARN's own test command (Consiliency/jevdrill#251). Its runtime job failed at the proof: the first of its 12 runtime tests was denied with `development_container_unavailable`, and the other 11 passed (Consiliency/jevdrill#250). The cause of neither is established. The step that starts the image twice was added between the two runs ([Consiliency/jevdrill#252](https://github.com/Consiliency/jevdrill/pull/252)).

In run 47219697374 the Windows job did not crash. In both runs LEARN's command set `faulthandler_timeout=30`. That limit was raised to 180 seconds after run 47219697374 ([Consiliency/jevdrill#254](https://github.com/Consiliency/jevdrill/pull/254)). One run without a crash does not show that the crash cannot recur.

## Later runs

This page reports run 47219697374. Two runs have been made since. They are named here and not reported in full.

### Run 47281068718

[Run 47281068718](https://github.com/Consiliency/jevdrill/actions/runs/47281068718) was dispatched on 2026-12-04 (UTC) on `main` at `a0cf2166eb416612a1fc731d21859db53ecb856f`, with the same host-integration commit. It is attempt 1. Between the two runs the actions the workflow uses were moved to newer pinned versions (Consiliency/jevdrill#256, #151, #257 and #8), the stack-dump limit was raised (Consiliency/jevdrill#254), and this page and one test were added (Consiliency/jevdrill#255).

**It reads as the run above does.** Its three native jobs and its runtime job are recorded `success`, and its reduce job `failure` at the reduction's step. Its verdict reads `"status": "blocked"` and `"controls_passed": true`, with `errors` and `runtime_errors` empty, the same 14 clauses under `not_covered`, the same clause under `deferred`, `runtime` `"passed"` and nothing under `produced_if_gates`. Every field of the two verdicts is equal but `jevdrill.commit`, `run` and `input_digest`.

**What differs.**

- Each native receipt records `faulthandler_timeout=180` in LEARN's command, in the installed control's command and in EXPERIMENT's own command. It is the first run of this workflow with that limit.
- Rows recorded `passed`, on each platform: 270 for LEARN's command and 568 for EXPERIMENT's own command, against 267 and 567 above.
- The runtime job's log prints `first start of the pinned image: 3680 ms` and `second start of the pinned image: 129 ms`. The proof ran after both, so it too ran on an image the workflow had already started, and Consiliency/jevdrill#250 is open.
- The receipts give, in seconds, for Linux, macOS and Windows: the LEARN call 482.97, 913.01 and 1,147.23; EXPERIMENT's part 138.25, 221.01 and 232.28; the total 621.22, 1,134.02 and 1,379.50.

The Windows job did not crash. With the limit at 180 seconds the diagnostic is written only when one test runs that long; in the `Unit tests` run on the same commit the slow test took 59.8 seconds on Windows. That the diagnostic caused the crash in run 47204737279 is not shown, and neither is that a crash cannot recur. Consiliency/jevdrill#251 holds the record.

This run shows no more of a criterion or a gate than the run above. Two runs that read the same are not a bound and not a result for the phase.

### Run 47320024141

[Run 47320024141](https://github.com/Consiliency/jevdrill/actions/runs/47320024141) was dispatched on 2026-12-04 (UTC) on `main` at `176e38d8624fd91bf92a2439e736f152398a7cba`, with the same host-integration commit. It is attempt 1. Between run 47281068718 and this one a paragraph was added to the roadmap (Consiliency/jevdrill#258), the section above was added to this page (Consiliency/jevdrill#260), two tests were bound to the fallback clause (Consiliency/jevdrill#261), and a step that times the product's readiness probe was added to the runtime job (Consiliency/jevdrill#262).

**Its jobs ended as in the two runs before it, and its verdict still reads `"status": "blocked"`, with one clause fewer.** Against run 47281068718's verdict, `scope/no-retry-or-fallback/fallback` is gone from `not_covered` and from `needs`; the commit, the run and the input digest differ, and every other field is equal. Its three native jobs and its runtime job are recorded `success`, and its reduce job `failure` at the reduction's step. Its verdict reads `"status": "blocked"` and `"controls_passed": true`, with `errors` and `runtime_errors` empty, 13 clauses under `not_covered`, the same clause under `deferred`, `runtime` `"passed"` and nothing under `produced_if_gates`. The 13 are the 14 of [The clauses](#the-clauses) without `scope/no-retry-or-fallback/fallback`, each with the same words under `needs`. Nine name an owner input, two the host integration and two a test that does not exist.

**What differs.**

- Rows recorded `passed`, on each platform: 270 for LEARN's command and 573 for EXPERIMENT's own command. The stack-dump limit is 180 seconds in the same three commands as in run 47281068718.
- The runtime job has a new step, before the step that starts the image twice. It calls the product's own readiness probe twice, with 30 seconds allowed where the product allows 2, and prints what each call took. It does not gate the job. The job's log prints these four lines, in this order and before the proof:

  ```text
  probe on the first start: status=completed answers=ok duration_ms=3373 wall_ms=3387 deadline_s=30
  probe on the second start: status=completed answers=ok duration_ms=214 wall_ms=227 deadline_s=30
  first plain start of the pinned image after the probe: 195 ms
  second plain start of the pinned image after the probe: 371 ms
  ```

  `duration_ms` is the time the product measured, up to its parsed answer; `wall_ms` is the time the script measured around the whole call. Nothing started the image on that runner before the first call, and that call completed, so 3,373 ms is the probe's time on the image's first start there, with 30 seconds allowed.
- The proof ran after all four starts, so it too ran on an image the workflow had already started. Its receipt reads `"passed"`.
- The receipts give, in seconds, for Linux, macOS and Windows: the LEARN call 714.05, 952.29 and 887.56; EXPERIMENT's part 211.94, 205.22 and 190.43; the total 925.99, 1,157.51 and 1,077.99.

**What the probe's figure is not.** It is one call on one hosted runner. 3,373 is more than 2,000, and that is arithmetic. It is not the product's decision at 2 seconds: the product also hands the watchdog inside the container a deadline in whole seconds, and in this run no call with the product's 2 seconds had the image's first start. In run 47204737279 one did ([Earlier run](#earlier-run)): the first runtime test had the image's first start and was denied. The probe's result was not recorded there, so this figure supports a slow start as the cause of that denial and does not show it. The two plain starts follow the probe's calls, and their times are not to be compared with the first starts of 2,985 ms and 3,680 ms in the two runs above, which were plain starts and not the probe. Consiliency/jevdrill#250 is open.

This run shows no more of a criterion or a gate than the runs before it. One figure from one runner is not a bound, and three runs that end the same way are not a result for the phase.

## Red and green

A run of this workflow at `54b98a08c` that goes as intended reads `failure`, with a `blocked` verdict. The word `blocked` alone says nothing against a control: it says that the reduction ran to its end and wrote a verdict other than `"passed"`. What blocks is read from the verdict's fields, never from the colour.

A run can also read `failure` with no verdict: a native or the runtime job fails, and the reduce job stops at one of its two first checks; or a step fails or is cancelled. Run 47204737279 was one.

A green reduce job needs a `"passed"` verdict. At `54b98a08c` the record holds 14 clauses not covered, so a `"passed"` verdict there would be a defect of the verifier or the workflow and not a result.

## Artifacts

The receipts and the verdict are artifacts of the run that made them, and GitHub deletes them under its artifact retention. This run's five expire on 2027-03-03. GitHub records these digests:

| Artifact | Digest |
| --- | --- |
| `experiment-native-Linux` | `sha256:cd32a0f2acd8a35e7fe845c338a058d01f4cbf74fd23217db2b45e27980e4a45` |
| `experiment-native-Darwin` | `sha256:b75d227a3a4d8054f610ce898c809f8a5e48a2174abf08fc14c855254773f7eb` |
| `experiment-native-Windows` | `sha256:a5add859fb3c3f917c3ec4319fb043b0d9d39e4516a36c8b67eab61492bde53e` |
| `experiment-runtime` | `sha256:876810598630dc4a5784cd1195c3282f955b140777c03cef96766a02de9f6bac` |
| `experiment-verification` | `sha256:c1bdd733e096e6c4ffd26a86ecbcd35ed2587bcb13c730cb2c0ace21cd3f41c3` |

Nothing of a run is committed. The repository is public, so a run's artifacts and job logs can be read from outside while they last. The runtime artifact holds the receipt, two test reports and two logs: the hosted runner's host name, paths, platform and docker versions and, when a test of the proof fails, that test's output. The three native receipts hold the runner's paths, its operating system and architecture, the names of environment variables without their values, and the host integration's version. The job logs hold what each step printed; if a start of the image fails, that includes docker's error text, which can show the daemon's paths and versions.

**Which run is the run.** A run dispatched from another ref runs that ref's copy of the workflow file, which need not hold the check for `main`. A run counts here only when GitHub records its event as `workflow_dispatch`, its branch as `main` and its attempt as 1, its commit is in the history of the branch `main`, and its verdict names that commit and reads `"ref": "refs/heads/main"` and `"on_main": true`.

## Not shown

- That any EXPERIMENT criterion is met, or that IF-0-EXPERIMENT-1 is produced or closed.
- Anything for the 14 clauses not covered or for the deferred clause.
- Any empirical result, tolerance, model quality, benefit or saving. No model and no provider was called in this run, and no study is part of it.
- That hosted runners can run the container, beyond this one run of one image on one runner.
- That a host's first request is answered inside the probe's 2 seconds. In this run a first start took longer (Consiliency/jevdrill#250).
- That the image holds what the product needs beyond what the eleven checks exercised.
- That the Windows crash of the earlier run cannot recur (Consiliency/jevdrill#251).
- That the runtime job's check of its own environment catches every credential. It looks for four words in a name. In every run named on this page its one line read a failure of its own commands as "no names", and no run shows whether one failed. The line on `main` now stops the step when one of them fails, and no run has been made with it (Consiliency/jevdrill#253).
- That a later run uses the same `uv`: the workflow pins the setup action by commit and names no `uv` version; this run used 0.13.12 (Consiliency/jevdrill#253).
- That the host integration is accepted, merged or carries a comparison path.
- That synthetic or simulated evidence satisfies a criterion; that is the owner's reading, and none exists.
- Anything for a later commit of either repository, or for a later run.
