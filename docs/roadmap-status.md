# Roadmap status and execution order

## Current direction — after the stack, November 2026

- `main` is on Python 3.14.
- The implementation pull request (Consiliency/jevdrill#1) was split into a reviewed stack and closed as superseded: Consiliency/jevdrill#12, #18, #27, #44, #54, #66, #76 and #85. See [the split plan](../plans/pr1-stack-split-20261119.md) and [where the record of #1 is](pr1-review-record.md).
- **Passing on `main`, natively on Linux, macOS and Windows in GitHub CI:** the CONTRACT verifier (the `Contract conformance` workflow) and the ROUTE verifier, with the controls of EC-ROUTE-1 to 7 and IF-0-VC-2 (the `ROUTE verification` workflow). The progressive discovery loop is implemented. The sections below that call it a gap describe October. Closing a phase is the owner's decision; this bullet reports what the workflows do.
- **On `main`, with no EXPERIMENT gate in any verdict reported here:** the local learning and experiment commands and their modules, with unit tests on three platforms (the `Unit tests` workflow), and the offline calibration diagnostic (the `EXPERIMENT offline boundaries` workflow, on Linux), which produces no phase gate. One LEARN test needs the installed host integration and the `Unit tests` workflow deselects it on all three platforms, and no workflow that a push or a pull request triggers runs the restricted container; the `EXPERIMENT verification` workflow, dispatched by hand, does.
- **On `main`, with a phase verifier and a dispatched run whose verdict reads `"status": "passed"`:** HOST. The HOST verifier and its workflow (`HOST verification`) are on `main`. They need the agent-harness host integration, and `evidence/HOST/adapter-handoff.json` pins Consiliency/agent-harness source commit `992594861` (in-tree version 0.7.48). A run was made at that pin, on `main` at `388321ada`: [run 46588521013](https://github.com/Consiliency/jevdrill/actions/runs/46588521013). Its three native jobs, on Linux, macOS and Windows, and its reduce job all succeeded. Its verdict, the run's `host-verification` artifact, reads `"status": "passed"` and `"controls_passed": true`, with `errors` and `not_covered` empty, `EC-HOST-3/live-evaluation` under `outside_reading`, and all three platforms under `proof_cost_over_five_minutes`. The evidence is synthetic software conformance, and no model was called. EC-HOST-3 rests on evidence of that kind, which the roadmap's amendment of 2026-12-01 names; the amendment says of itself: "It closes no criterion and no gate." Limits stay with the nine clauses of Consiliency/jevdrill#120, among them, in `coverage.json`'s words, "concurrent calls" for explicit reports and "that the child's own work stays local" for ordinary macOS execution. [HOST readiness](host-readiness.md) lists them all, and what the run does not show. The verdict lists `IF-0-HOST-1` under `produced_if_gates`. That is what this run's artifact says. A run does not close a gate or a criterion: closing is the owner's decision. On 2026-12-01 the owner closed IF-0-HOST-1 on this run and recorded EC-HOST-3 as met on synthetic evidence, with no live evaluation and no performance claim. EC-HOST-1, EC-HOST-2 and EC-HOST-4 the owner had recorded as met on 2026-11-30, on an earlier run, 46477551406. The limits stay, and the closing is not an independent verification.
- **On `main`, with a phase verifier and a dispatched run whose verdict reads `"status": "passed"`:** LEARN. The LEARN verifier and its workflow (`LEARN verification`) are on `main`. They use the host integration at the commit `evidence/HOST/adapter-handoff.json` pins. A run was made at that pin, on `main` at `388321ada`: [run 46593634785](https://github.com/Consiliency/jevdrill/actions/runs/46593634785). Its three native jobs, on Linux, macOS and Windows, and its reduce job all succeeded. Its verdict, the run's `learn-verification` artifact, reads `"status": "passed"` and `"controls_passed": true`, with `errors`, `missing_lists` and `not_covered` empty, `EC-LEARN-5/evidence-informs-later-discovery-and-selection` under `deferred`, and all three platforms under `proof_cost_over_five_minutes`. That clause is deferred by the roadmap's amendment of 2026-12-01 and is not covered. LEARN evidence does not inform later discovery or task selection. EC-LEARN-2 and EC-LEARN-3 rest in part on generated scheduler configuration and simulated keys and key-store states, and one clause of EC-LEARN-4 in part on the same key-store states; nothing is proven against an installed scheduler or a real OS key store. [LEARN readiness](learn-readiness.md) says what the run shows and what it does not. The verdict lists `IF-0-LEARN-1` under `produced_if_gates`. That is what this run's artifact says. A run does not close a gate or a criterion: closing is the owner's decision. On 2026-12-01, after closing IF-0-HOST-1, the owner closed IF-0-LEARN-1 on this run. The owner recorded EC-LEARN-1 to EC-LEARN-4 as met, accepting the substitute evidence for EC-LEARN-2 and EC-LEARN-3, and EC-LEARN-5 as met except for its deferred clause, "Comparable evidence can inform later discovery and task selection", which is not covered, stays open, and, for task selection, is EXPERIMENT's to meet for IF-0-EXPERIMENT-1; for discovery, a later paragraph of the roadmap takes it out of v1 as owed after it. The limits stay, and the closing is not an independent verification.
- **On `main`, with a phase verifier and a dispatched run whose verdict reads `"status": "blocked"`, as it is built to:** EXPERIMENT. The EXPERIMENT phase verifier and its workflow (`EXPERIMENT verification`) are on `main`; the verifier's own tests run in the `Unit tests` workflow. The workflow was dispatched seven times, as GitHub listed its runs on 2026-12-24. [Run 47204737279](https://github.com/Consiliency/jevdrill/actions/runs/47204737279), on `main` at `d1499f63c`, ended before the reduction and wrote no verdict: its native Windows job failed (Consiliency/jevdrill#251) and its runtime job failed (Consiliency/jevdrill#250), and the cause of neither is established. [Run 47219697374](https://github.com/Consiliency/jevdrill/actions/runs/47219697374) was made on `main` at `54b98a08c`, with the host integration at the commit `evidence/HOST/adapter-handoff.json` pins. Its three native jobs and its runtime job succeeded, and its reduce job failed at the reduction, as the workflow is built to do for any verdict but `"passed"`. Its verdict, the run's `experiment-verification` artifact, reads `"status": "blocked"` and `"controls_passed": true`, with `errors` and `runtime_errors` empty, 14 clauses under `not_covered`, `EC-LEARN-5/evidence-informs-later-discovery-and-selection` under `deferred`, nothing under `produced_if_gates`, and all three platforms under `proof_cost_over_five_minutes`. Nine of the 14 need an owner input, two the host integration and three a test that does not exist. `"blocked"` is the verdict the plan designs while those clauses stand; it is not a result for the phase, and the red reduce job is not by itself the failure of a control. The evidence is software checks on synthetic data, and no model was called. In that run the workflow started the container image twice before the runtime proof, in 2,985 ms and then 156 ms; the product's readiness probe then allowed a start 2 seconds (5 seconds since Consiliency/jevdrill#333), so the run says nothing of a host's first request (Consiliency/jevdrill#250). [Run 47281068718](https://github.com/Consiliency/jevdrill/actions/runs/47281068718), on `main` at `a0cf2166e` after the workflow's actions were moved to newer pinned versions, reads the same: four jobs succeeded, the reduce job failed at the reduction, and every field of its verdict equals the earlier one's but the commit, the run and the input digest. Its two starts took 3,680 ms and then 129 ms. [Run 47320024141](https://github.com/Consiliency/jevdrill/actions/runs/47320024141), on `main` at `176e38d86`, was made after two tests were bound to the fallback clause and after a step was added that times the product's readiness probe with 30 seconds allowed. Four jobs succeeded and the reduce job failed at the reduction. Its verdict reads `"status": "blocked"`, with no error, 13 clauses under `not_covered` and the same clause under `deferred`. The probe's first call, on the image's first start on that runner, completed in 3,373 ms, and its second in 214 ms. That is one figure from one hosted runner and not the product's decision at 2 seconds (Consiliency/jevdrill#250). [Run 47569139702](https://github.com/Consiliency/jevdrill/actions/runs/47569139702), on `main` at `c93b0609c`, reads the same: four jobs succeeded, the reduce job failed at the reduction, and every field of its verdict equals that of run 47320024141 but the commit, the run and the input digest. [Run 47672286139](https://github.com/Consiliency/jevdrill/actions/runs/47672286139), on `main` at `887a7b806`, wrote no verdict: its three native jobs succeeded, its runtime job failed, and its reduce job ended at the step that requires a successful runtime job. Two of the 12 runtime tests failed, the first refused with `development_runtime_unavailable`; the cause is not established (Consiliency/jevdrill#279, closed on 2026-12-09 without establishing it). [Run 47705080657](https://github.com/Consiliency/jevdrill/actions/runs/47705080657), on `main` at `87b79037e`, was made after a step was added that times `docker info` before the proof. Its first call took 2,178 ms and its second 83 ms, where the product then allowed 1 second (now 5). That fits a slow first answer as the reason for the refusal in run 47672286139, but does not show that it was. Four jobs succeeded and the reduce job failed at the reduction. Its verdict again equals that of run 47320024141 in every field but the commit, the run and the input digest: `"status": "blocked"`, with no error and the same 13 clauses under `not_covered`. In these three runs the probe's first call completed in 1,016 ms, 1,267 ms and 3,021 ms. The last run is the latest: `main` has changed since, and no run covers those changes. [EXPERIMENT readiness](experiment-readiness.md) reports run 47219697374, says what it shows and what it does not, and names the two runs after it; it does not yet name the last three. A run does not close a gate or a criterion: closing is the owner's decision, and no decision of the owner on EXPERIMENT exists. No EXPERIMENT criterion is verified on `main`. The October 2026 reports for the HOST, LEARN and EXPERIMENT phases were made on Python 3.13 with unpublished code. They are part of the record of #1 and establish nothing for `main`.
- **The plans for HOST, LEARN, EXPERIMENT and PREPARE are revised** against the amended roadmap: the [HOST plan](../plans/phase-plan-v1-HOST.md), the [LEARN plan](../plans/phase-plan-v1-LEARN.md), the [EXPERIMENT plan](../plans/phase-plan-v1-EXPERIMENT.md) and the [PREPARE plan](../plans/phase-plan-v1-PREPARE.md). Each is a reviewed plan, written against the draft host integration (Consiliency/agent-harness#2071). None verifies a criterion. The revision landed no code, verifier, workflow or evidence and closed no gate.
- **Next:** execution, phase by phase in the roadmap's order, each lane with its scope fixed and reviewed before it is cut. The pin step is done; each lane that needs the host integration is cut against the commit pinned at the time; the HOST verifier has landed, and the LEARN verifier after it; the EXPERIMENT verifier and its workflow after that, with seven dispatched runs, of which the first and the sixth wrote no verdict and the other five each wrote a `blocked` one. Of PREPARE, the decision map (`evidence/decision-coverage.json`) and one dry-run check (`scripts/verify_prepare_dry_run.py`) are on `main` besides its plan. No PREPARE criterion is met and its gate stays open.
- **What waits for the owner:** closing any other gate; the tolerances and a study authority, without which EXPERIMENT stays blocked; a private held-out set and frozen thresholds, required for any quality or benefit claim and for the release evaluation; each deferral that changes public scope; and every act of publication, release dispatch, adoption or promotion. Each plan lists its owner inputs as they stood when it merged; the first host-integration commit is pinned. The EXPERIMENT plan prepares one study, of Jev's choices alone (its lane SL-26, by the owner's decision of 2026-12-29); the owner approved one run of it, with its exact values, on 2026-12-29. No plan grants spend, credential access or authorization.
- What the reviews left for that work is filed as issues; Consiliency/jevdrill#80 concerns the EXPERIMENT verifier, which is on `main`, and Consiliency/jevdrill#90 the HOST verifier and its tests.
- The 36 evaluation cases in `research/evaluation/cases.json` and the 12 tasks of `research/evaluation/discovery-calibration/protocol.json` are public development fixtures.
- The full study does not run from `main`: its driver accepts no authority. Of the smaller study of Jev's choices alone, the owner approved one run on 2026-12-29, until 2027-01-08 (UTC), at most 300 calls and 1.00 USD; this line says nothing of its result, and no result of it would show answer quality or cover a clause of EC-EXPERIMENT-4. The one study authority expired on 2026-10-15 and its terms are no longer in the script ([evaluation protocol](evaluation-protocol.md)).

The sections below are earlier status reports, kept as written. Where one disagrees with this block, this block holds.

## Planning publication — October 8, 2026

The planning documents and review records were consolidated from
`codex/v0-linux` at `9a1a94f81`, including its uncommitted planning documents,
onto the existing `main` foundation. Implementation commits and unfinished code
remain in their original worktrees. Statements below about existing implementation
refer to that development work, not proof that it is included in this planning
merge. Historical evidence paths may refer to local, unpublished artifacts.

ROUTE is the current reviewed implementation plan. HOST, LEARN, EXPERIMENT and
PREPARE retain explicit replanning notices. Their old roadmap pins and historical
manifest completion entries do not establish acceptance of the expanded scope.
Archived review snapshots retain their original bytes, including whitespace and
local-path references; raw process logs are excluded from publication.

## Current correction: progressive discovery

The roadmap now explicitly requires progressive guidance discovery, its handoff
to harness-owned decomposition, and independent configuration selection for the
resulting tasks. See the [implementation and criterion map](drill-roadmap-map.md).
The supplied-candidate selector and routing/reporting infrastructure exist; the
complete progressive question-and-state loop remains an implementation gap.

**ROUTE has been replanned against EC-ROUTE-5–7.** The owner-authorized
Gemini/Grok/Astra confirmation and Astra president ruling completed successfully.
The chair required atomic terminal recovery and independent request ledgers;
both are now explicit plan/test requirements and passed owner-requested Codex
self-review. Unanimous panel approval remains unclaimed.
See `plans/phase-plan-v1-ROUTE_reviews.md`. Implement ROUTE's five serial lanes,
then revise HOST, LEARN, EXPERIMENT and PREPARE in dependency
order. The older downstream plans and earlier gate reports do not cover
the added criteria. Retain historical evidence; do not repin plans or rerun old
reducers and treat that as acceptance of the expanded scope. New acceptance
commands must cover the added behaviors. No additional live comparison is needed
to begin this work.

This correction supersedes the execution order below. The October 3 report and
`evidence/ROADMAP/current-status.json` describe the earlier acceptance scope; their
wording about most core software existing does not establish complete discovery.

## Historical October 3 status

Reviewed October 3, 2026. The authority remains `specs/phase-plans-v1.md` and
the individual phase plans. This status report does not amend their acceptance
criteria or close a gate.

## Current position

The Linux internal V0 checkpoint has an installed-package proof and a successful
scoped live Codex execution through routing and durable reporting. The latest
live proof is `evidence/REPORT-v0/routed-pinned-verification.json`: the answer,
submission fingerprints, token receipt, selected/applied plan, queue recovery
and decision replay passed. Its 11,669 ms total starts after initial routing and
includes execution, reporting, recovery and replay. It was a Codex subscription
execution, not a TypeSafe JEV inference or a model comparison.

New companion timing metadata separates preparation/routing, the launch call,
and inline reporting. Provider-only generation remains unknown. The timings
apply to future instrumented executions; they cannot reconstruct that live
total. Software verification for this change is separate from the frozen live
proof. Installing or activating the changed companion requires fresh verification
of that candidate.

Most of the core software exists. Completing the roadmap requires production
integration, representative evaluation and current acceptance evidence in
addition to any remaining code. Test counts alone do not establish phase gates.

Historical combined HOST and LEARN PASS reports were located in the
`jevdrill-contract` worktree, together with a blocked EXPERIMENT report. The
original BAML proof was located in the primary checkout: it records one live JEV
call taking 350 ms wall time, not a benchmark. Historical metadata is archived
with provenance under `evidence/ROADMAP/history/`; missing coverage and spec-delta
inputs have been recovered. Fresh native collectors must establish acceptance
against a shared current source digest before historical gates can be reused.
The current acceptance map below is generated from original verifier results;
it records successful software checks separately from operational gaps.

| Phase | Available implementation and evidence | Work needed for acceptance |
| --- | --- | --- |
| CONTRACT | BAML contracts, generated Python and portable schemas, vocabulary rules and native collectors. | Use matching current-source platform reports and the original reducer; historical reports stay archived. |
| ROUTE | Deterministic routing, SQLite reporting/replay, candidate/guidance checks, privacy handling and native collectors. | Use matching current-source reports and the original reducer. The scoped live Codex proof remains separate from the earlier BAML-to-TypeSafe JEV proof. |
| HOST | Main, delegated and lane integration, durable queue/notices, authority checks, macOS Linux-worker boundary and Windows containment code. Native collectors exercise the installed CLI and companion assertions. | Verify the combined current-source reducer. Ordinary fleet activation and concrete trusted host callbacks require separately scoped configuration. |
| LEARN | Comparable observation groups, deterministic analysis, maintenance, encrypted retention/recovery, deletion and notices. Required historical inputs have been recovered. | Verify the combined current-source reducer. Provision scheduling and archive keys only when explicitly enabling those operations. |
| EXPERIMENT | Proposal/admission services, durable reservations, bounded development BAML workers, recorded-evidence evaluator boundaries and candidate-ordering rollout/rollback. Small development comparisons are recorded. | Supply and verify real execution/evaluation integrations; collect representative development calibration; freeze task-family quality floors, tolerances, sample requirements and objective rules before fresh policy evaluation. Existing synthetic cases and small exposed pilots cannot establish promotion readiness. Operational and native gate reports are absent here. |
| PREPARE | `plans/phase-plan-v1-PREPARE.md` defines two serial implementation lanes and preserves all three roadmap acceptance criteria. Its parser and dispatch validation passed. | After upstream gates, implement native release recovery, complete coverage, the untouched release holdout, governance dry-run, independent review and release/rollback manifest. Planning does not close acceptance; publication and adoption need separate authority. |

## Recommended execution order

1. **Finish the Linux internal V0 candidate.** Keep the verified CLI version,
   package and companion identities explicit. Verify the timing change offline
   through the installed reporting/replay path, then prepare the integration
   configuration and upgrade/rollback instructions. Keep background experiments
   and policy promotion disabled. Any further live run needs an allowance that
   does not reuse an exhausted ledger.
2. **Recover and reconcile the acceptance ledger.** Locate the original HOST,
   LEARN and EXPERIMENT reports from their recorded execution locations. Retain
   every historical failure. Compare source digests and phase-plan roadmap pins;
   produce an acceptance checklist tying each unchanged EC to current evidence,
   a code gap or a stated operational dependency. Refresh the candidate's
   CONTRACT and ROUTE checks first. Do not silently mark stale reports current.
3. **Complete HOST, then LEARN.** Use installed software and production
   construction paths. Supply real capability/identity callbacks; requested
   whole-run token or spending ceilings must reject executors that cannot enforce
   them. Restore/recollect native evidence and then run the respective reducers.
4. **Complete EXPERIMENT through a frozen study.** First verify execution,
   grading and recovery offline. Next prepare a representative development
   calibration protocol and resource/cost allowance for owner review. Use the
   accepted rule of no additional critical failures, with other quality tolerances
   calibrated separately for implementation, review and documentation. Retain raw
   measurements for later objective reclassification. Freeze thresholds before
   exposing fresh policy evaluation data. Candidate ordering is the only approved
   policy edit; promotion remains separately authorized.
5. **Plan and execute PREPARE after the upstream gates.** Freeze release
   thresholds before opening the untouched release holdout. Verify installation,
   upgrade, recovery and rollback on supported native platforms. Produce the
   release manifest and review bundle before requesting publication or adoption.

The continuation executes acceptance-ledger reconciliation under
`plans/detailed-roadmap-reconciliation-20261003.md`. Historical reports and their
provenance are retained under `evidence/ROADMAP/history/`. Recovered coverage and
spec-delta inputs are documented in `evidence/ROADMAP/recovery.json`; the current
EC map and collector results are in `evidence/ROADMAP/current-status.json`.
These current records take precedence over the historical overview above when
deciding what can execute next. The Linux V0 checkpoint can advance while full
platform gates remain open; this does not redefine the public release scope.

Timing verification is recorded separately in `evidence/TIMING-v0/verification.json`.
It exercises the changed companion with the existing isolated JEV wheel; it does
not rebuild that unchanged product package or constitute a new live deployment.

## Operational dependencies and owner decisions

- **Windows:** the owner declined paid signing. Smart App Control intermittently
  blocks fresh unsigned launchers. Use the installed JEV interpreter with
  `-m jevdrill.cli`; actual native package and reporting/replay tests cover this
  command prefix. Preserve failed launcher reports. No security change or purchase
  is required for this configuration.
- **macOS leases:** use an explicitly configured Linux worker, as already
  approved. Ordinary macOS routing stays local; no automatic transfer is implied.
- **Live studies:** prior bounded grants and conservative reservations remain
  intact. A larger calibration study needs an explicit new protocol and allowance;
  small observed token bills do not replenish reserved authority.
- **Learning operations:** scheduler installation, archive-key provisioning and
  any wider sharing need concrete host configuration. Local deterministic
  analysis does not by itself authorize these operational changes.
- **Promotion and release:** experimental participation does not authorize a
  policy rollout, fleet-default activation, publication or canonical adoption.
  Prepare their concrete evidence and rollback settings before asking the owner.

No payment, additional model call, policy activation, publication or holdout
exposure is required for the next local implementation step.

Offline acceptance collection now has a bounded ten-minute limit for the expanded
suite. `evidence/ROADMAP/current-status.json` flags actual single-node collections
above the roadmap's roughly five-minute proof-cost target. This verifier allowance
changes no product routing deadline, execution grant or experiment resource limit.
The restricted Linux development runtime has also passed its original verification
using an inspected, already installed Node 22 image. This does not establish model
quality, production host experiment acceptance or policy promotion readiness.
