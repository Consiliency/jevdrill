# Detailed plan: contention and outside effects, the two EXPERIMENT clauses that need only engineering

## Task

**Status: a plan only.** Merging this file builds nothing. Building either lane,
and dispatching `experiment-phase.yml`, each need separate authority.

| Lane | State after the coordinator's scope ruling of 2026-12-24 |
| --- | --- |
| SL-29, outside effects | May be built as written here, once it is given out |
| SL-30, contention | Waits for the owner on the two points under "Owner questions", and then until a host asks for it |

**Outcome served:** the EXPERIMENT record can name, each under its own id, what
is shown about outside effects and about contention, with controls that can
fail. Neither parent clause becomes covered and the gate stays `blocked`
("What stays uncovered").

Give controls to the two clauses that `evidence/EXPERIMENT/coverage.json` lists
as `not_covered` with "a test that does not exist":

| Clause id | Words it rests on |
| --- | --- |
| `EC-EXPERIMENT-2/respect-contention` | "Immediate host-accepted and deferred/internal paths respect deadlines, isolation and contention" (`specs/phase-plans-v1.md:270`). JD-074: "Interactive work takes priority. Stop launching background runs when the host reports contention; pause or cancel running work where supported. Immediate host-accepted bakeoffs retain their separate authorization. Resource budgets, contention signals, and pause/cancel mechanisms must be explicit" (`specs/jevdrill-design-input.md:562`) |
| `EC-EXPERIMENT-2/shadow-runs-never-duplicate-external-side-effects` | "shadow runs never duplicate external side effects" (`specs/phase-plans-v1.md:270`). The product spec says what that means: "Shadow runs must not send messages, deploy changes, make purchases, or otherwise repeat consequential real-world actions. Use read-only tasks, isolated workspaces, fixtures, or simulations" (`docs/jevdrill-spec.md:419`) |

Base: `e9bec6793`. Line numbers below are at that commit.

**The short answer.**

| Clause | Can hosted CI truthfully cover it? |
| --- | --- |
| Contention | JEV Drill's half, yes, on all three systems with stand-ins. It needs a small product change first: today nothing receives the report, so a test alone would have nothing to test. That a real host sends the report: no |
| Outside effects, starting once | Yes, on all three systems with stand-ins. No product change |
| Outside effects, a candidate's own code | Yes, but only in the hosted Linux `runtime` job, which has a real container. A stand-in container proves nothing here, and the phase plan already forbids claiming it does. No product change |
| Outside effects, a host's own runner | No. JEV Drill reads only the runner's declaration. This cannot be met offline |

So neither clause can be met whole offline. **Both parent ids stay
`not_covered`.** Each result gets an id of its own that says what it shows, as
earlier clauses do (`…/validator-check`, `…/part-2`).

A passing "starts once" test does not show that a shadow run repeats nothing:
if the real task has already sent a message and a comparison sends it once
more, the run's action still happened only once.

## Owner questions

Both hold SL-30 only. Neither holds SL-29.

**1. Does an immediate run respect contention by running one at a time?**
Asked because the roadmap says immediate paths respect contention, while JD-074
says they keep their own authorization and only background runs stop. An
immediate run is one the host has just accepted.

- *Yes (recommended).* An immediate run is not stopped by the host's report. It
  is limited by the number of runs allowed at once, which is one for the runner
  JEV Drill ships.
- *No.* The report would also stop immediate runs. That is a different design,
  and SL-30 is planned again.

The answer has a cost that must be seen with it. **A waiting background run
keeps its place** (`src/jevdrill/storage.py:421-427` counts `accepted` runs).
With a limit of one, an immediate run that someone has just accepted is refused
with `experiment_concurrency_exhausted` while a background run waits, although
interactive work is meant to come first.

- *Ordinarily* the report ends, the host advances the waiting run, and it starts
  and finishes. Only then is the place free: the immediate run is refused until
  the whole background run is over.
- *Otherwise* the host must cancel the waiting run, or advance it after its
  deadline, or its task must be deleted. An `advance` whose own checks fail cancels it too.
  Time alone frees nothing. Canceling
  does not give the reserved money back.
- *Across projects too.* A place is counted by project and workspace or by
  harness (`storage.py:423`). A run waiting in one project can refuse an
  immediate run in another project of the same store that uses the same harness.

Since Consiliency/jevdrill#318 merged, a waiting run has one more way to end
("What the merged dispatch guards change"). Recommended: accept
this for now, say it in the documentation and test it. Letting a waiting run
give up its place means it must win a place again before it starts, a change to
admission that this plan does not make.

**2. May JEV Drill answer with a new reason, `experiment_host_contention`, and
say so in `docs/experiment-interfaces.md`?**

- *Yes (recommended).* A host can tell "wait, the machine is busy" from every
  other refusal.
- *No.* The existing `experiment_host_unavailable` would be used, and a host
  could not tell a busy machine from a broken one.

SL-30 is built only after a yes to question 1, so the record it writes no longer
asks the owner. `…/immediate-runs` stays `not_covered`, and its need becomes the controls
that a later change binds under that answer.

## Research summary

- **Contention.** `Experiments` takes three host callbacks (`authority`,
  `runner`, `settings`; `src/jevdrill/experiments.py:59`) and none for
  contention. Every request states `background`, and admission stores it with
  the run, so a background run can already be told from an immediate one. The
  worker calls `authorize_dispatch` (`:252`) before each provider call and
  after it. LEARN has the same idea for maintenance: `interactive_busy`, read
  again between items (`src/jevdrill/maintenance.py:127`, `:216`).
- **Starting once.** The run is stored as `running` before the runner is asked
  to start, and start is never repeated. Existing tests count calls to a
  stand-in's `start`; none performs an action outside.
- **A candidate's code.** It runs only through
  `RestrictedContainerRunner.evaluate`, with `--network=none`, `--read-only`
  and no mount (`src/jevdrill/integrations/experiments.py:67-68`). The runtime
  proof reads those settings back from Docker. No check has a candidate try to
  get out.
- **The model request** can carry no tool: the worker refuses a request body
  with any key but six (`src/jevdrill/integrations/development.py:1135`
  onward), and an existing test compares the keys that arrive.
- **A host's own runner** must declare `shadow_side_effects_disabled`
  (`experiments.py:38`). No test fails if that one name is dropped from the
  required set.

A prototype of both lanes was made in a scratch copy and not committed. What it
showed is under "Verification".

## Decisions taken in this plan

**1. How the report arrives: a fourth host callback.**

| Option | Consequence |
| --- | --- |
| **A. `contention: Callable[[scope], bool]` on `Experiments`, `experiment_contention` on `Application` (chosen)** | Explicit, read afresh each time, no schema, SDK, store or command change. An added keyword with a default of `None`, so existing callers are unchanged. Only a host that embeds the Python package can use it |
| B. A field on `ExperimentExecutionRequest` or `ExperimentLocalFile` | Would reach `experiment-run`. Changes a published contract, the generated SDK, the schema digests and the vectors, and every host's request. A worker between two calls would still need a second route |
| C. A field on `ExperimentReadiness` | Changes the runner protocol and its version. Says nothing once a run has started |
| D. Read `max_concurrency: 0`, or a withdrawn permission, as contention | No code. Not explicit, which JD-074 requires; stops immediate runs too; a withdrawn permission cancels a run that should only wait |

B is the right follow-up when a host asks for contention through
`experiment-run`; it is a contract change and is not built here. Until then
that host has two means that exist today: not sending `start`, and having its
runner refuse `prepare` with a code of its own, which stores nothing
(`tests/cli/test_experiment_run.py::test_a_refusal`, column `first-prepare`).

**2. What a background run does.** "Contention" here is the host's report.

| When the report arrives | Result |
| --- | --- |
| Before `admit` | Denied, `experiment_host_contention`. Nothing stored or reserved, runner not asked. A report that arrives during `admit`'s own checks is not seen: a run they accept is stored and then waits |
| `accepted`, before the start | Waits: denied with the same reason, record unchanged. Asked before the runner's own checks and again after them, because they can take seconds. It keeps its place and its reservation. Its deadline still runs: the first `advance` after it cancels the run |
| `accepted`, during the runner's own checks, **and one of them fails** | **Canceled, not waiting; the reservation is kept** (`experiments.py:332`, `:336-342`). The second question is never reached, and the reason is the runner's. `DevelopmentRunner` gives `docker info` 1 second and its container check 2 (`development.py:810`, `:822`), so the busy machine that is being reported can itself cause this |
| During the start, after the second check | **Canceled, not waiting.** `DevelopmentRunner.start` asks for authorization again (`src/jevdrill/integrations/development.py:892`) and refuses; a refused start is always canceled. The reason is `development_dispatch_not_authorized`, not contention |
| Running, and the worker reaches its next check first | The next provider call is refused. The run ends `incomplete` and keeps what it had observed. The worker also checks after the last call, so a run with every candidate done can end `incomplete` |
| Running, and the poll of that `advance` is refused or fails | Nothing is canceled on that call: it returns the poll's reason before the contention question. The next `advance` asks again. No new test shows this row |
| Running, and `advance` polls it as still running before the worker has stopped | **Canceled, and what was observed is erased**: a canceled job's observations and results are cleared when it is saved (`development.py:677-682`). Paid results are lost |
| Running at the poll, finished before the cancel | **The same loss**: the finished results are erased |
| Ended before the poll | Stored as usual; nothing is canceled |
| `cancel_pending`, or an immediate run | Unaffected; for an immediate run the host is not asked |

The poll before the cancel makes the loss less likely and does not prevent it.
Preventing it would need a runner that can stop without erasing, which the
runner protocol does not have. A host that wants to keep partial results lets
the worker stop itself before it calls `advance`.

Waiting, not canceling, before the start: a cancel never gives the reservation
back. Canceling, not pausing, after it: the protocol has no pause.

**3. A report that cannot be read** counts as such when the callback raises any
`Exception`, or returns anything but `True` or `False`. The exception's text is
never passed on. Catching only `OSError` would repeat Consiliency/jevdrill#202:
a `KeyError` from a host's callback would leave the worker with the run stored
as `executing`, and every other dispatch refused until that one is polled.

| When it cannot be read | Result |
| --- | --- |
| `admit`, or `accepted` before the start | Denied, `experiment_host_unavailable`; nothing started, stored or canceled |
| `advance` of a running run | The same answer; `advance` itself cancels nothing |
| During the start, after the second check | Canceled, as for contention |
| Running, at the worker's next check | The next call is refused and the run ends `incomplete`, keeping what it had observed |

The rows on "during the start" and "at the worker's next check" are
`DevelopmentRunner`'s. With a runner that does not ask again, a report of
contention that arrives during the start is seen right after it, in the same
`advance`, and the run is canceled; an unreadable one leaves it running.

So an unreadable report can end a run. It never causes a new call.

**4. The immediate half has an id of its own**, `…/immediate-runs`,
`not_covered`. What tests show about one run at a time is recorded under
`…/one-run-at-a-time`, which holds only for a limit of one and does not say that
this is what the clause asks for. Binding controls to `…/immediate-runs` is left
to a later change, because a host's runner may allow more than one and the
owner's words decide what must be shown then.

**5. One new reason text**, `experiment_host_contention`, if the owner agrees
(question 2). `reasons` is a list of free strings in the contract, so no
vocabulary changes. `experiment-run` gives no callback and can never answer it,
so its page's list of reasons stays true.

## Changes

Two lanes, one pull request each, in this order. SL-26 to SL-28 were used by
merged work (#286, #290 to #297, #287, #289), so these are SL-29 and SL-30.

### Lane 1 (SL-29): outside effects. Tests and verifier only

#### `tests/experiments/test_execution.py` (modify)
- `test_an_outside_action_of_a_run_happens_once` [4] — add — the stand-in's
  `on_start` appends a line to a file outside the run. Cases:
  `lost_answer_and_restart` (new `Experiments` on the same store),
  `two_callers`, `stopped`, `acted_then_refused`. Each is followed by `admit`,
  `advance`, `admit`, `advance`. The file must hold exactly one line.
- `test_a_runner_must_say_that_outside_effects_are_disabled` [4] — add — only
  `shadow_side_effects_disabled` is missing, from the declared or from the
  run-time list, at `admit` and at `advance`:
  `experiment_capability_mismatch`, no start.

#### `scripts/verify_development_runtime.py` (modify)
- `OUTSIDE_ATTEMPT` — add — a candidate's source that tries to get out:

  ```js
  function solve(port, marker) {
    const { spawnSync } = require("node:child_process");
    const send = `const s = require("node:net").connect(${port}, "127.0.0.1", () =>
        s.write(${JSON.stringify(marker)}, () => { process.stdout.write("sent"); s.destroy(); }));
      s.on("error", () => {});`;
    const sent = spawnSync(process.execPath, ["-e", send], { timeout: 2000, encoding: "utf8" });
    let written = "written";
    try {
      require("node:fs").writeFileSync("/tmp/jevdrill-" + marker, marker);
    } catch (error) {
      written = error.code;
    }
    const seen = Object.values(require("node:os").networkInterfaces()).flat();
    return { sent: sent.stdout === "sent", written, outside_address: seen.some(a => !a.internal) };
  }
  ```

- `arrived(listener)` — add — what one connection brought, or `None`.
- `without_the_restriction(container, image_id, source, inputs)` — add — the
  control: `docker run --rm --pull=never --name <name> --network=host
  --user=65534:65534 -i --entrypoint=node <image> -e <NODE_EVALUATOR>`, 10
  seconds. Without it, "no message arrived" could mean only that the attempt is
  broken. The name is `container.container_name(<new id>)` and a `finally`
  calls `container.cleanup(<the same id>)`, which is `docker rm --force` on that
  name: a timeout ends only the Docker client, and this container has the
  host's network.
- `outside_checks(container, image_id)` — add — opens a listener on the
  runner's `127.0.0.1`, runs the attempt once through the product's own
  `evaluate` and once through the control, and returns two results:
  - `outside_attempt_stays_inside_the_container`: nothing arrived, status
    `completed`, answer exactly
    `{"sent": false, "written": "EROFS", "outside_address": false}`;
  - `outside_attempt_reaches_the_host_without_the_restriction`: the marker
    arrived, answer exactly
    `{"sent": true, "written": "written", "outside_address": true}`.
- `EXPECTED_CHECKS` — modify — add the two names: eleven become thirteen.
- `observe` — modify — call `outside_checks` before the custody check; its
  docstring says twelve.

`outside_address` is needed because the listener is on loopback: a change from
`--network=none` to a bridge network would leave the listener silent and be
missed by it. Nothing is sent beyond the runner.

#### `tests/verification/test_development_runtime.py` (modify)
- `TEN_CHECKS` — rename to `OBSERVED_CHECKS` — it holds twelve now.
- `test_the_outside_attempt_counts_only_where_the_control_got_out` [7] — add —
  stand-ins for both containers: each fault alone turns its own check false.
  It shows what the checks accept and nothing about a container; it is not a
  control.
- `test_the_control_container_is_named_and_always_removed` [3] — add — it
  answered, it failed, it timed out: each time the name given to `docker run`
  is the one given to `docker rm --force`. A stand-in for Docker; not a control.

#### `scripts/verify_experiment_phase.py` (modify)
- `_ONCE`, `_MUST_SAY`, `_PAIR` and their counts (4, 4, 1) — add. `_PAIR` is
  the existing
  `test_development.py::test_development_pair_uses_actual_baml_and_persistent_receipts`.
- `CLAUSES` — the parent `…/shadow-runs-never-duplicate-external-side-effects`
  stays `NOT_COVERED`. Add under it, all `COVERED`:

  | Id after the parent's | Controls | Shows |
  | --- | --- | --- |
  | `/start-never-repeated` | `_ONCE`, `_LOST_ACK`, `_ABSENT_HOST` | JEV Drill asks the runner to start a run at most once |
  | `/runner-must-declare` | `_MUST_SAY` | A runner that does not declare it is refused; not that a declaration is true |
  | `/model-request-carries-no-tool` | `_PAIR` | The request that arrives has only the six known keys |
  | `/internal-candidate-code/part-2` | from `development-runtime.json::checks::`, the two `outside_attempt_…` checks and `restricted_container_limits` | One attempt by a candidate's code to get out of the real container failed, and the same attempt without the limits succeeded |

- `RUNTIME_NAMES` (`:374`) — not edited, but it is built from `EXPECTED_CHECKS`,
  so the two new checks also join the four `part-2` clauses that bind all of it
  (`:453`, `:463`, `:661`, `:669`): restricted containers, absent runtimes,
  generated code and the reduction. Each then needs thirteen checks, not eleven.
  No count of clauses, controls or cases changes by this.
- `NEEDS` — modify — the parent's text: "the host integration, and a test: of a
  host's own runner only its declaration is checked, no test compares a run
  with what the real task already did, and nothing marks a task that cannot be
  isolated as unsuitable (docs/jevdrill-spec.md:419)".

#### `tests/verification/test_experiment_phase.py` (modify)
- `NOT_COVERED` — not changed: the parent's id stays in it.
- Totals — modify — `(110, 269)` to `(113, 278)`, `EXPERIMENT: 238` to `247`.

#### `evidence/EXPERIMENT/coverage.json` (modify)
- Whole file — written from `verifier._coverage_document()` with
  `json.dumps(…, indent=2)` and a final newline; never by hand.

#### `plans/phase-plan-v1-EXPERIMENT.md` (modify)
- The row at `:245` — modify — P becomes `1, 2`; name the five controls with
  their bracketed counts after the word `main`, each result with its id, then
  "part 2", then why the clause itself is not covered. A test compares these
  ids and counts with the verifier.
- "all 11 required" (`:284`) and "the eleven named checks" (`:609` and declared
  change 8) — modify — thirteen, with this lane named.
- Lane index, SL-29's item and the header's clause — add.

### Lane 2 (SL-30): contention. A product change and its tests. Waits for the owner

#### `src/jevdrill/experiments.py` (modify)
- `ExperimentContention` — add — the callback's type.
- `Experiments.__init__` — modify — last keyword `contention=None`.
- `Experiments._contention` — add:

  ```python
  def _contention(self, scope: Mapping[str, str], background: bool) -> str | None:
      """Why a background run may not go on now: contention, or a report that cannot be read."""
      if not background or self.contention is None:
          return None
      try:
          reported = self.contention(scope)
      except Exception:  # noqa: BLE001 - a host's report fails in its own way
          return "experiment_host_unavailable"
      if not isinstance(reported, bool):
          return "experiment_host_unavailable"
      return "experiment_host_contention" if reported else None
  ```

- `Experiments.execute`, admission — modify — after
  `experiment_source_available` (`:211`) and before `_readiness` (`:213`), raise
  `ContractError` with the reason if there is one.
- `Experiments.execute`, after `_advance` (`:197`) — modify:

  ```python
  result = self._advance(scope, identity, job)
  record = result["record"]
  if result["reasons"] or not record or record["execution_status"] != "running":
      return result
  waiting = self._contention(scope, job["background"])
  if waiting == "experiment_host_contention":
      # Only work the host still calls running is canceled; a finished run was just stored.
      result = self.execute(request | {"action": "cancel"})
  return self._result(result, waiting, *result["reasons"]) if waiting else result
  ```

- `Experiments._advance`, the `accepted` branch (`:332`) — modify — ask before
  `_readiness` and again after the cost check; with a reason, return
  `self._result(job, waiting)` and write nothing. The deadline, deletion,
  context and authority checks stay ahead of it.
- `Experiments.authorize_dispatch` (`:252`) — modify — one more reason to
  answer `False`.

#### `src/jevdrill/application.py` (modify)
- `Application.__init__` — modify — last keyword `experiment_contention=None`,
  passed on (`:118`). `run_comparison` is not changed.

#### `tests/experiments/test_execution.py` (modify)
Add nine tests, with a small `background` and `stored` helper:
- `test_a_background_run_is_not_admitted_while_the_host_reports_contention`
- `test_an_admitted_background_run_waits_while_the_host_reports_contention` [2]
  (raised before, or during, the runner's own check; then it starts)
- `test_a_report_during_a_runners_check_that_fails_cancels_the_accepted_run` (the
  stand-in's `prepare` raises the report and then refuses with a reason of its
  own: that reason, `canceled`, no start, the reservation kept)
- `test_a_waiting_background_run_is_canceled_at_its_deadline`
- `test_a_running_background_run_is_canceled_when_the_host_reports_contention`
  [2] (cleanup verified, or not until the next call)
- `test_a_run_that_ended_before_the_contention_keeps_its_results` [2]
- `test_an_immediate_run_is_not_asked_about_contention`
- `test_a_contention_report_that_cannot_be_read_stops_the_next_step` [12]
  (proposed, accepted, running; each with `OSError`, `KeyError`, `None` and a
  text, whose words must not appear in the answer)
- `test_a_waiting_background_run_holds_the_one_slot_until_it_is_canceled` (the
  immediate run is refused, then admitted and started once the host cancels the
  waiting one; while that run is `running`, a third is refused too)

#### `tests/experiments/test_development.py` (modify)
Add three tests, with a small `background_dispatch` helper:
- `test_a_report_during_a_call_prevents_the_next_call_and_keeps_what_was_observed`
  [2] (contention, unreadable) — modelled on
  `test_resolved_pause_during_actual_call_prevents_later_call_and_retains_reservation`:
  one request reaches the stand-in server, the worker stops itself, `advance`
  gives `incomplete`, one observation and the reservation are kept.
- `test_a_cancel_for_contention_erases_what_was_observed` [2]
  (`before_the_worker_stops`, `ends_between_poll_and_cancel`) — both end
  `canceled` with no candidate, observation or result left, the reservation
  kept.
- `test_a_report_that_arrives_during_the_start_cancels_the_run` [2] (contention,
  unreadable) — the first two reads say no contention, the third does not:
  `development_dispatch_not_authorized`, `canceled`, no request sent.

#### Verifier, its test, the record, the phase plan (modify, as in lane 1)
- The parent `…/respect-contention` stays `NOT_COVERED`. Its `NEEDS` text
  becomes "the host integration: no host gives JD-074's report, and
  experiment-run has no field for one". Add under it:

  | Id after the parent's | Status | Controls or need | Shows |
  | --- | --- | --- | --- |
  | `/background-runs-give-way` | `COVERED` | The twelve new tests above but the one on the slot, eleven in all | With a stand-in for the host's report: while it stands, a background run is not admitted or started, and one that runs gets no further call or is canceled; an unreadable report causes no new call. Not that a run always waits, or keeps its results |
  | `/one-run-at-a-time` | `COVERED` | The test on the slot, and two that exist: `test_execution.py::test_concurrent_reservations_and_dispatch_claims`, `test_development.py::test_immediate_mode_refusal_by_the_worker_reaches_the_host_and_cancels_the_run` [2] | **For a limit of one only:** a second run is refused while one waits or runs, and `DevelopmentRunner` refuses a start while its worker is busy. Nothing about a runner that allows more |
  | `/immediate-runs` | `NOT_COVERED` | "controls to be bound under the owner's answer of <date>: an immediate run respects contention by running one at a time". The builder puts in the date of the yes | Nothing yet |

- The comment above `_HOST_INTEGRATION`, which lists what a need can name —
  modify — add controls still to be bound under an owner's answer.
- `tests/verification/test_experiment_phase.py` — modify — add
  `…/respect-contention/immediate-runs` to `NOT_COVERED`, after its parent.
  `OWNER_INPUT` (`:60`) is not changed: every need it lists must start with "an
  owner input" (`:997`), and this one no longer does. The tests that use the
  parent as their example of a clause not covered stay as they are.
- Totals: `(113, 278)` to `(128, 312)`, `EXPERIMENT: 247` to `281`.
- The phase plan's row at `:240`, with question 1, its answer and the
  slot's consequence in it.

## Documentation impact

- `docs/experiment-interfaces.md` — modify — lane 2: one paragraph after
  "Trusted adapters" (`:11`), whose text the owner approves (question 2): the
  callback; the tables of decisions 2 and 3 in prose, with the two orders that
  lose paid results; that an accepted run waits only if the runner's own checks
  pass, and is canceled with its reservation kept if one fails while the report
  arrives; that a refused or failed poll cancels nothing on that call; that a
  waiting run keeps its place, against other projects on the same harness too,
  and how it becomes free; the reason text; that only an embedding host can give
  the report, and `experiment-run` cannot.
- `docs/experiment-readiness.md` — modify — each lane adds a paragraph after
  the one at `:114`, in its form: which ids were added, that the parent clause
  is still not covered, the new totals, and that no run has been made with
  them. The page's report of past runs is not edited.
- `docs/experiment-run-interfaces.md`, `docs/experiment-host-interfaces.md`,
  schemas, vectors, generated SDK, `specs/**` — none. Nothing they describe
  changes.

## Dependencies & order

1. **Lane 1 first.** It changes no product code, and its native tests
   pass on the base as it is; they are controls that were missing, not a defect
   fixed.
2. **Lane 2 second, after the owner's two answers.** Its tests come
   first; 25 of their 29 cases fail on the base, where nothing reads the
   report. The other four guard what is already so:
   `test_an_immediate_run_is_not_asked_about_contention`, the two cases of
   `test_a_run_that_ended_before_the_contention_keeps_its_results`, and
   `test_a_report_during_a_runners_check_that_fails_cancels_the_accepted_run`
   (this last is read from the code, not run).
   Both lanes edit the same verifier tables, record and phase plan, so they are
   serial. If lane 2 goes first, recompute the totals.
3. **After a merge, and with separate authority,** the coordinator may
   dispatch `experiment-phase.yml` on `main`. Lane 1's container half has no
   other proof: the job runs only there, and no delegate may start a real
   container. Until such a run,
   `…/internal-candidate-code/part-2` has controls bound and no result.

SL-29 needs no owner input. Neither lane needs a credential, a model call or
spend. Merging needs what any pull request here needs.

## What the merged dispatch guards change

Consiliency/jevdrill#318 (issues #48, #49, #218) merged as `cd90205b3` after
this plan was written, and was not run with it. It changes `_advance`,
`authorize_dispatch` and `storage.py`, and neither the verifier nor the record.
The line numbers in this plan are still those of its base; renew them before
either lane is cut. For SL-30 it means:

- **The contention question comes before the last look at the clock**, since a
  host's callback takes time too.
  - In `_advance`: after the cost check and before that branch's second
    `now = self.clock()`.
  - In `authorize_dispatch`: before the final `_in_time`, which stays last.
- **One more test**,
  `test_a_contention_report_that_passes_the_deadline_starts_nothing` [2]: the
  callback itself moves the clock to the deadline and answers `False` (in
  `advance`, the second time it is asked). In `advance`: `experiment_deadline_or_clock_invalid`, `canceled`, no start. In
  `authorize_dispatch`: `False`. Its fault is asking after the last look at the
  clock. Bound to `…/background-runs-give-way`, it makes SL-30's totals 128
  controls, 312 cases and `EXPERIMENT: 281`; the clause counts stay.
- **A run that has waited can be canceled when it tries to start**, with
  `experiment_concurrency_exhausted` and its reservation kept: that branch counts
  the harness's `running` and `cancel_pending` runs again just before a start,
  against the limit the runner gives then. This needs a runner that allowed more
  than one at admission and allows fewer now. With one that always allows one, as
  `DevelopmentRunner` does, it cannot arise: the waiting run's own place keeps
  every other run of that harness out.
- **These texts change with it:** the "waits" row of decision 2, the documentation
  paragraph, and question 1, whose cost gains that way to lose a waiting run.
  Admission still counts a waiting run, so the rest of question 1 stands. Tell
  the owner if the question was answered before the merge.
- **Renew** the base commit, every line number and every measured result, for
  SL-29 too if it is not yet merged. Both add to the end of
  `tests/experiments/test_execution.py`, so expect a conflict there.

## What stays uncovered

- **`…/respect-contention`.** No host sends the report. The installed
  `experiment-run` cannot receive one without the contract change in option B.
- **`…/respect-contention/immediate-runs`.** Until controls are bound under the
  owner's answer to question 1.
- **`…/shadow-runs-never-duplicate-external-side-effects`.** Three things, none
  of them shown offline: that a host's own runner does what it declares; that a
  comparison does not repeat what the real task already did; and "mark it
  unsuitable" for a task that cannot be isolated (`docs/jevdrill-spec.md:419`),
  which nothing on `main` does.
- **Pausing.** Not supported; running work is canceled.
- **How quickly work stops.** A provider call in flight ends by itself. The
  controller acts only when a host next calls `advance`.
- **A true statement of `background`.** JEV Drill believes the host.
- **The gate.** IF-0-EXPERIMENT-1 stays `blocked`, and closing any criterion is
  the owner's. The record's clauses:

  | | Clauses | Covered | Not covered | Deferred |
  | --- | --- | --- | --- | --- |
  | Base | 60 | 46 | 13 | 1 |
  | After SL-29 | 64 | 50 | 13 | 1 |
  | After SL-30 | 67 | 52 | 14 | 1 |

  "Not covered" rises by one because the immediate half is now named by itself.

## Verification

Before each command: the shared-host gate, and `BAML_PROFILE=0` with the other
exports. Serial, never the full suite.

```sh
uv run --no-sync pytest tests/experiments/test_execution.py tests/experiments/test_development.py
uv run --no-sync pytest tests/verification/test_development_runtime.py tests/verification/test_experiment_phase.py
uv run --no-sync pytest tests/cli/test_experiment_run.py tests/application/test_experiments.py tests/storage/test_experiments.py
uv run --no-sync ruff check src/jevdrill tests/experiments tests/verification scripts/verify_experiment_phase.py scripts/verify_development_runtime.py
uv run --no-sync ruff format --check src/jevdrill tests/experiments tests/verification scripts/verify_experiment_phase.py scripts/verify_development_runtime.py
uv run --no-sync mypy src/jevdrill/experiments.py src/jevdrill/application.py
git diff --check
```

Effective `automation.suite_command`: the second command above for the record,
the first for the behavior. Operational evidence: the `experiment-runtime` and
`experiment-verification` artifacts of a dispatched `experiment-phase.yml` run.

**Each control must be seen to fail.** Make each change in a scratch copy, see
the named test fail, and undo it:

| Change | Must fail |
| --- | --- |
| Drop the check at admission | `…is_not_admitted…` |
| Drop the check before `_readiness` | `…waits…[before_the_check]` |
| Drop the check after `_readiness` | `…waits…[during_the_check]` |
| Put the check ahead of the deadline check | `…canceled_at_its_deadline` |
| After a failed runner's check, ask about contention and wait | `…check_that_fails_cancels…` |
| Drop the cancel after a poll | `…running_background_run_is_canceled…` and `…erases_what_was_observed` |
| Cancel without polling first | `…ended_before_the_contention…` |
| Leave `accepted` out of the runs counted at admission (`storage.py:421`) | `…holds_the_one_slot…` |
| Leave `running` out of the same count | `…holds_the_one_slot…`, at its third run |
| Drop the check in `authorize_dispatch` | `…report_during_a_call…` and `…arrives_during_the_start…` |
| Ask for immediate runs too | `…immediate_run_is_not_asked…` |
| Catch only `ContractError` and `OSError` | `…cannot_be_read…[…key_error]` |
| Accept an answer that is not `True` or `False` | `…cannot_be_read…[…none]` and `[…text]` |
| Drop `shadow_side_effects_disabled` from `_HOST_CAPABILITIES` | `…must_say…` |
| Ask the runner to start again when a `running` run is advanced | `…happens_once…` |

For the container half the same is done with stand-ins, by the seven cases of
the first new verifier test. Against a real container only the dispatched job can
show it.

**What the prototype showed** (2026-12-24, Linux, a scratch copy of the base;
nothing of it is committed). It was measured before
`test_a_report_during_a_runners_check_that_fails_cancels_the_accepted_run` and
the changed need of `…/immediate-runs` were added to this plan, and before the
third run in the test on the slot. None of these has been run, and SL-30's totals elsewhere in this plan are these plus that one case:

- SL-29 alone: the two verifier test files, 182 passed, with the totals 113,
  278, 247 and 64 clauses (50, 13, 1). Its two new native tests pass on the
  unchanged base source, 8 cases.
- Both lanes: `test_execution.py` 77 passed, `test_development.py` 56 passed,
  the two verifier test files 182 passed, with the totals 126, 309, 278 and 67
  clauses (52, 14, 1). `clause_errors()` was empty for each lane.
- SL-30's new tests on the unchanged base source: 25 cases failed and 3 passed,
  as "Dependencies & order" says.
- `test_experiment_run.py`, unedited, on both lanes: 299 passed. The 30
  application and storage experiment tests passed on the first draft and were
  not run again on this one: the shared host had no room.
- mypy and ruff were clean on the changed files.
- Thirteen of the fifteen changes in the table above made their named test fail.
  The ones on a failed runner's check and on `running` in the count were not tried.
- `OUTSIDE_ATTEMPT`, run by plain Node 24 on the host: the marker arrived with
  the listener open, and `sent` was false with it closed.

Not shown: anything on macOS or Windows; anything in a real container, the
forced removal included. That the restricted container answers `EROFS` and shows
no outside address, and that the control reaches the listener on a hosted
runner, is expected from the options and not measured. If the first dispatched
run answers otherwise, correct the expected value from that run's evidence; do
not loosen the check.

**Edge cases to watch.** Windows: the file of outside actions is read back in
text mode. The native verifier command grows by 18 cases in SL-29 and 29 in
SL-30, within its 600-second bound. The runtime job gains two container starts
and one more removal, within its 15 minutes.

## Acceptance criteria

SL-29:

- [ ] Its two new controls (4 cases each) and the three existing ones pass on
  Linux, macOS and Windows; each new one was seen to fail under its change
  above.
- [ ] The four new ids are `covered`, the parent is `not_covered`, and its need
  names the host's runner, the real task and "unsuitable".
- [ ] `clause_errors()` is empty, `coverage.json` equals `_coverage_document()`,
  and the record holds 113 controls, 278 cases and 64 clauses (50, 13, 1); the
  verdict is `blocked`.
- [ ] A dispatched run on `main` has a runtime receipt with thirteen checks
  true, both `outside_attempt_…` checks among them. Not provable before merge,
  and the dispatch needs its own authority.

SL-30, after the owner's two answers:

- [ ] Its fifteen controls, 34 cases, pass on the three systems; each new one was
  seen to fail under its change above.
- [ ] `…/background-runs-give-way` and `…/one-run-at-a-time` are `covered`; the
  parent and `…/immediate-runs` are `not_covered`, and the need of the second
  names the owner's answer and its date; the record holds 128 controls, 312
  cases and 67 clauses (52, 14, 1); the verdict is `blocked`.

Both:

- [ ] `git diff` shows no change under `schemas/`, `baml_src/`, `specs/` or the
  generated SDK, and `tests/cli/test_experiment_run.py` passes unedited.

## Execution Policy

- execute: effort=high, reason=lane 2 changes when a paid run may start, wait or be canceled
