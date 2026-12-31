# JEV Drill

JEV Drill provides progressive guidance discovery, independent task routing and durable local reporting/replay. Discovery returns admitted guidance and uncertainty; the harness owns decomposition and execution. See [ROUTE readiness](docs/route-readiness.md), [the credential check](docs/sanitization-contract.md), [CONTRACT readiness](docs/contract-readiness.md) and the [roadmap](specs/phase-plans-v1.md).

Where the later phases stand ([roadmap status](docs/roadmap-status.md) has the runs and the limits):

- **HOST** (host integration) and **LEARN** (local learning): the owner closed both gates on 2026-12-01, each on a passing run on Linux, macOS and Windows. The evidence is synthetic software conformance: no model was called, and there is no live evaluation or performance claim. One clause of LEARN is deferred: its evidence does not inform later discovery or task selection.
- **EXPERIMENT**: blocked. The code and its verifier are on `main`, but no criterion is verified. Some clauses wait for owner decisions, others for host integration or tests that do not exist.
- **PREPARE** (release preparation): begun. The decision map and one dry-run check are on `main`. No PREPARE criterion is met and its gate stays open.

For local development, install CPython 3.14 and run `uv sync --locked` and `npm ci`. Set `BAML_CLI` to the verified BAML 0.28.0 compiler, then run `uv run python scripts/verify_contract_phase.py`. Missing platform evidence keeps the phase open. [Toolchain details](docs/toolchain.md) and [contract rules](docs/contracts.md) describe the generated package and strict validation boundary.

Use `jevdrill discover` with `DiscoveryInputs`, then pass its discovery identity and trace digest with each task's `DiscoveryRouteInputs` to `jevdrill route`. Route candidates that a fixed constraint already excludes are not sent to Jev for judgment. JSON travels through stdin/stdout. `inspect-discovery --discovery-id ID --scope JSON --replay` replays recorded transitions without a provider call; `delete-discovery --work-objective-id ID --scope JSON` permanently tombstones the objective. Legacy route-v1 inputs remain supported. Run `uv run python scripts/verify_route_phase.py --local-only` for local evidence; the reducer requires matching native Linux/macOS/Windows reports for all seven criteria.

**For now, use no optional guidance by default.** Leave `guidance_options` empty on the candidates that you give `route`, and the routed plan holds none. Follow that plan, not the list that `discover` returns. Required guidance that you set yourself is not affected. The reason: the one study of Jev's choices [failed](docs/jev-study-result.md), and there is no evidence yet that guidance improves answers. This is advice; the code does not enforce it.

`jevdrill notices` reads a strict NoticeRequest from stdin and returns pending project/workspace notices without acknowledging them.

`jevdrill analyze`, `maintenance` and `recovery` provide consent-scoped observational evidence, bounded retention and authenticated portable recovery. See [LEARN interfaces](docs/learn-interfaces.md). Local and user-wide learning require explicit consent. Scheduler configurations are generated for inspection; OS keys and scheduler installation remain host setup actions. Observations supply no causal benefit or policy promotion authority.

Governed comparisons and recorded policy evaluation need trusted adapters, which a host program passes when it constructs the application in Python. For a comparison, `experiment-run` starts a runner program that the host supplies. Four installed experiment commands (`experiment`, `experiment-execution`, `policy` and `policy-lifecycle`) are constructed from storage alone and have no execution, grading or promotion authority. `experiment-run` takes its permission and its runner from a local file: see [its page](docs/experiment-run-interfaces.md). See [EXPERIMENT interfaces](docs/experiment-interfaces.md). `uv run python scripts/verify_discovery_calibration.py --offline-only` runs the offline calibration diagnostic described in [the evaluation protocol](docs/evaluation-protocol.md); it calls no provider and produces no phase gate.

The pull request that first held this work was closed and replaced by a reviewed stack: see [where its record is](docs/pr1-review-record.md).

## Existing research

Source discovery, versioned ingestion, model triage, independent domain review and paired evaluation for a prospective Jev advisor router. Research began on 2026-09-26. No discovered skill has earned validated admission: a four-fixture paired pilot showed no incremental benefit, with both arms passing 12 of 12 checks. No discovered skill was installed, executed or professionally certified, and unknown licensing remains unknown. The skill catalog, its source reviews and the research notes are not published.

Published here, among other files:

- [JEV Drill product specification](docs/jevdrill-spec.md): plain-English draft covering joint model/effort/guidance routing, project context, capability checks, structured handoff, local storage, telemetry, experiments, and later learning.
- [System 1 catalog guide](docs/catalog-system1.md): research scripts for Jev triage, independent domain review and offline agreement with original Sol reviews. An operator runs them by hand, and Sol remains the default engine. Jev triage has not been calibrated against the original reviews, and nothing in this repository runs it automatically.
- [Evaluation protocol](docs/evaluation-protocol.md), with its public development fixtures: [36 evaluation cases](research/evaluation/cases.json) and [12 discovery calibration tasks](research/evaluation/discovery-calibration/protocol.json).

## Tools and remaining work

PMCP Firecrawl, Context7, web search, local inspection and public GitHub retrieval were used. The local BrightData launcher was repaired to select its managed Node release, and a live BrightData search succeeded. Startup diagnostics are tracked in [Consiliency/pmcp#302](https://github.com/Consiliency/pmcp/issues/302). No executable or matching gateway capability named `def` was found; no local `firecrawld` executable was found, although Firecrawl through PMCP worked.

Remaining admission work includes inspecting referenced support files, resolving artifact-specific reuse rights, harder repeated task evaluations, and domain-professional review. The unpublished benchmark records still need comparable model/version/effort observations before they can support a combined model-effort router. Optimization or prompt distillation should follow task-level evaluation rather than replace it.
