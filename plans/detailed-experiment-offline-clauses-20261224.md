# Detailed plan: contention and outside effects, the two EXPERIMENT clauses that need only engineering

## Task

**Outcome served:** the EXPERIMENT record can say, with controls that can fail,
that a background run gives way when the host reports contention and that a
comparison run cannot repeat an action outside itself. It does not open the
gate: the verdict stays `blocked` ("What stays uncovered").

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

So neither clause can be met whole without a host. Each is split, as earlier
clauses were (`/host-side`, `/part-2`), so that the record never calls the
host's half covered.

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

**2. What a background run does.**

| State when the host reports contention | Result |
| --- | --- |
| Proposed, `admit` | Denied, `experiment_host_contention`. Nothing stored or reserved, runner not asked |
| `accepted`, `advance` | Waits: denied with the same reason, record unchanged, not started and not canceled. Its deadline still runs and still cancels it. Asked twice, before the runner's own checks and just before the start, because those checks can take seconds |
| `running`, `advance` | The runner is polled first. A run that has ended is stored as usual, so paid results are not thrown away. A run still `running` is canceled |
| `running`, inside `DevelopmentRunner` | The next provider call is refused. The run ends `incomplete` and keeps what it had observed |
| `cancel_pending`, or an immediate run (`background` false) | Unaffected; for an immediate run the host is not asked |

Waiting, not canceling, before the start: a cancel never gives the reservation
back. Canceling, not pausing, after it: the protocol has no pause.

**3. A report that cannot be read** (`OSError` or `ContractError`) starts
nothing, refuses the worker's next call and cancels nothing. The answer is
`experiment_host_unavailable`.

**4. How "immediate paths respect contention" is read.** JD-074 keeps the
immediate path apart from the host's report. What binds it is contention
between runs: one run at a time for a harness, and one worker. Two existing
tests show that and are bound to the clause. This is a reading, not the
owner's; it is written beside the clause for the gate.

**5. One new reason text**, `experiment_host_contention`. `reasons` is a list
of free strings in the contract, so no vocabulary changes. `experiment-run`
gives no callback and can never answer it, so its page's list of reasons stays
true.

## Changes

Two lanes, one pull request each, in this order. Each needs its own scope
ruling, as the phase plan says; SL-26 to SL-28 were used by merged work (#286, #290 to #297, #287, #289), so these are SL-29 and SL-30.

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
- `without_the_restriction(image_id, source, inputs)` — add — the control:
  `docker run --rm --pull=never --network=host --user=65534:65534 -i
  --entrypoint=node <image> -e <NODE_EVALUATOR>`, 10 seconds. Without it, "no
  message arrived" could mean only that the attempt is broken.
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

#### `scripts/verify_experiment_phase.py` (modify)
- `_ONCE`, `_MUST_SAY`, `_PAIR` and their counts (4, 4, 1) — add. `_PAIR` is
  the existing
  `test_development.py::test_development_pair_uses_actual_baml_and_persistent_receipts`.
- `CLAUSES` — modify:
  - `…/shadow-runs-never-duplicate-external-side-effects`: `COVERED` by
    `_ONCE`, `_MUST_SAY`, `_LOST_ACK`, `_ABSENT_HOST`, `_PAIR`;
  - `…/part-2` — add — `COVERED` by `RUNTIME_NAMES`;
  - `…/host-side` — add — `NOT_COVERED`.
- `NEEDS` — modify — the parent's entry gives way to `…/host-side`: "the host
  integration: of a host's own runner only its declaration is checked".

#### `tests/verification/test_experiment_phase.py` (modify)
- `NOT_COVERED` — modify — the clause's id becomes its `/host-side` id.
- Totals — modify — `(110, 269)` to `(113, 278)`, `EXPERIMENT: 238` to `247`.

#### `evidence/EXPERIMENT/coverage.json` (modify)
- Whole file — written from `verifier._coverage_document()` with
  `json.dumps(…, indent=2)` and a final newline; never by hand.

#### `plans/phase-plan-v1-EXPERIMENT.md` (modify)
- The row at `:245` — modify — P becomes `1, 2`; name the five controls with
  their bracketed counts after the word `main`, then "part 2", then what is not
  covered. A test compares these ids and counts with the verifier.
- "all 11 required" (`:284`) and "the eleven named checks" (`:609` and declared
  change 8) — modify — thirteen, with this lane named.
- Lane index, SL-29's item and the header's clause — add.

### Lane 2 (SL-30): contention. A product change and its tests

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
          return "experiment_host_contention" if self.contention(scope) else None
      except ContractError, OSError:
          return "experiment_host_unavailable"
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
Add seven tests, with a small `background` and `stored` helper:
- `test_a_background_run_is_not_admitted_while_the_host_reports_contention`
- `test_an_admitted_background_run_waits_while_the_host_reports_contention` [2]
  (raised before, or during, the runner's own check; then it starts)
- `test_a_waiting_background_run_is_canceled_at_its_deadline`
- `test_a_running_background_run_is_canceled_when_the_host_reports_contention`
  [2] (cleanup verified, or not until the next call)
- `test_a_run_that_ended_before_the_contention_keeps_its_results` [2]
- `test_an_immediate_run_is_not_asked_about_contention`
- `test_a_contention_report_that_cannot_be_read_starts_and_cancels_nothing` [3]

#### `tests/experiments/test_development.py` (modify)
- `test_contention_during_a_call_prevents_the_next_call_and_keeps_what_was_observed`
  — add — modelled on
  `test_resolved_pause_during_actual_call_prevents_later_call_and_retains_reservation`,
  with a background run: one request reaches the stand-in server, the run ends
  `incomplete`, one observation and the reservation are kept.

#### Verifier, its test, the record, the phase plan (modify, as in lane 1)
- `…/respect-contention`: `COVERED` by the eight tests above and by two that
  exist, `test_execution.py::test_concurrent_reservations_and_dispatch_claims`
  and
  `test_development.py::test_immediate_mode_refusal_by_the_worker_reaches_the_host_and_cancels_the_run`
  [2].
- `…/respect-contention/host-side` — add — `NOT_COVERED`; needs "the host
  integration: no host gives JD-074's report, and experiment-run has no field
  for one".
- `tests/verification/test_experiment_phase.py` uses this clause as its example
  of one not covered: in `NOT_COVERED`, in the verdict test (around `:969`), in
  `_move_to_contention` and three `CLAUSE_FAULTS`, and in one `RECORD_FAULTS`.
  All move to the `/host-side` id.
- Totals: `(113, 278)` to `(123, 294)`, `EXPERIMENT: 247` to `263`.
- The phase plan's row at `:240`, with decision 4's reading in it.

## Documentation impact

- `docs/experiment-interfaces.md` — modify — lane 2: one paragraph after
  "Trusted adapters" (`:11`): the callback, the table of decision 2 in prose,
  the reason text, that only an embedding host can give it, and that
  `experiment-run` cannot.
- `docs/experiment-readiness.md` — modify — each lane adds a paragraph after
  the one at `:114`, in its form: which clause gained controls, the new totals,
  and that no run has been made with them. The page's report of past runs is
  not edited.
- `docs/experiment-run-interfaces.md`, `docs/experiment-host-interfaces.md`,
  schemas, vectors, generated SDK, `specs/**` — none. Nothing they describe
  changes.

## Dependencies & order

1. **Lane 1 first.** It changes no product code, and its native tests should
   pass on the base as it is; they are controls that were missing, not a defect
   fixed. Run them on the base first: one that fails there is a finding.
2. **Lane 2 second.** Its tests come first; they must fail on the base, where
   nothing reads the report, except
   `test_an_immediate_run_is_not_asked_about_contention`, which guards what is
   already so. Both lanes edit the same verifier tables, record and
   phase plan, so they are serial. If lane 2 goes first, recompute the totals.
3. **After each merge, the coordinator** may dispatch `experiment-phase.yml` on
   `main`. Lane 1's container half has no other proof: the job runs only there,
   and no delegate may start a real container. Until such a run, `…/part-2` has
   a control bound and no result.

No owner input, credential, model call or spend is needed. Merging needs what
any pull request here needs.

## What stays uncovered

- **`…/respect-contention/host-side`.** No host sends the report. The installed
  `experiment-run` cannot receive one without the contract change in option B.
- **`…/shadow-runs-never-duplicate-external-side-effects/host-side`.** A host's
  runner can declare `shadow_side_effects_disabled` and still act. No offline
  test can show otherwise; it needs that host's runner and its own tests.
- **Marking a task unsuitable** when it cannot be isolated
  (`docs/jevdrill-spec.md:419`): nothing on `main` does this. The clause does
  not ask for it. Later.
- **Pausing.** Not supported; running work is canceled.
- **How quickly work stops.** A provider call in flight ends by itself. The
  controller acts only when a host next calls `advance`.
- **A true statement of `background`.** JEV Drill believes the host.
- **The gate.** The record goes from 60 clauses (46 covered, 13 not covered, 1
  deferred) to 63 (49, 13, 1). The count of 13 does not fall, because each
  clause's host half is now named on its own. IF-0-EXPERIMENT-1 stays
  `blocked`, and closing any criterion is the owner's.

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
| Drop the cancel after a poll | `…running_background_run_is_canceled…` |
| Cancel without polling first | `…ended_before_the_contention…` |
| Drop the check in `authorize_dispatch` | `…during_a_call…` and `…cannot_be_read…[running]` |
| Ask for immediate runs too | `…immediate_run_is_not_asked…` |
| Drop `shadow_side_effects_disabled` from `_HOST_CAPABILITIES` | `…must_say…` |
| Ask the runner to start again when a `running` run is advanced | `…happens_once…` |

For the container half the same is done with stand-ins, by the seven cases of
the new verifier test. Against a real container only the dispatched job can
show it.

**What the prototype showed** (2026-12-24, Linux, both lanes together in a
scratch copy of the base; nothing of it is committed):

- `test_execution.py` and `test_development.py`: 118 passed.
- The two verifier test files: 178 passed, 1 failed.
  `test_verifier_outputs_are_ignored_by_git` failed because the scratch copy was
  no git repository (`git check-ignore`, exit 128). It has to pass in a worktree.
- `test_experiment_run.py` and the application and storage experiment tests,
  unedited: 329 passed. mypy and ruff: clean on the files given to them.
- Each of the ten changes in the table above made its named test fail.
- Record: 123 controls, 294 cases, 263 of them this verifier's own; 63 clauses
  (49, 13, 1); `clause_errors()` empty. Lane 1's totals alone (113, 278, 247)
  are arithmetic and were not run.
- `OUTSIDE_ATTEMPT`, run by plain Node 24 on the host: the marker arrived with
  the listener open, and `sent` was false with it closed.

Not shown: the new tests against the unchanged base source (the shared host had
no room for that run), so what "Dependencies & order" says of the base is
expected and not measured; anything on macOS or Windows; anything in a real
container. That the
restricted container answers `EROFS` and shows no outside address, and that the
control reaches the listener on a hosted runner, is expected from the options
and not measured. If the first dispatched run answers otherwise, correct the
expected value from that run's evidence; do not loosen the check.

**Edge cases to watch.** Windows: the file of outside actions is read back in
text mode. The native verifier command grows by 28 cases, within its 600-second
bound. The runtime job gains two container starts, within its 15 minutes.

## Acceptance criteria

- [ ] EC-EXPERIMENT-2, clause `respect-contention`: its ten controls pass on
  Linux, macOS and Windows, each new one seen to fail under its change above.
- [ ] EC-EXPERIMENT-2, clause `shadow-runs-never-duplicate-external-side-effects`:
  its five native controls pass on the three systems.
- [ ] A dispatched run on `main` has a runtime receipt with thirteen checks
  true, both `outside_attempt_…` checks among them. Not provable before merge.
- [ ] `verifier.clause_errors()` is empty, `coverage.json` equals
  `_coverage_document()`, and the verdict lists 13 clauses `not_covered`, both
  new `/host-side` ids among them, with status `blocked`.
- [ ] `git diff` shows no change under `schemas/`, `baml_src/`, `specs/` or the
  generated SDK, and `tests/cli/test_experiment_run.py` passes unedited.

## Execution Policy

- execute: effort=high, reason=lane 2 changes when a paid run may start, wait or be canceled
