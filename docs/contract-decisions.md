# CONTRACT implementation decisions

Status: implementation decisions pending phase verification; not a contract freeze.

The user selected public Consiliency/jevdrill as the Git home. Initialization is complete; no source publication or canonical adoption is implied.

## Source coverage

`evidence/CONTRACT/coverage.json` accounts for every JD decision and every paragraph/list/table/example block in all 25 draft sections. Review R/C/P items link to amended criteria. Source digests and exact criterion text detect drift. The checker verifies reference integrity; semantic adequacy still requires review. No mapping is evidence that a requirement is implemented.

Original stage ordering is superseded by JD-046/JD-062/JD-065. Automatic objective recommendation, skill rewriting, additional provider/host adapters and direct MCP/API exposure remain later scope. The CLI and first agent-harness adapter remain in scope. Historical research counts are context, never target acceptance values.

## Contract construction

BAML is the authored field/type authority. Generated Python remains untouched. A deterministic boundary layer derives strict schema from generated models and supplements it using authored metadata in `baml_src/boundary.json`; this metadata references fields rather than restating their types. All declared fields are required, including nullable fields, unless explicitly marked omittable. Unsupported metadata paths fail generation.

Public JSON is validated before generated Pydantic parsing. Unknown fields, nonfinite values, wrong scalar types and invalid semantic combinations are rejected. Python and Node consume the same schemas and fixtures; semantic rules travel with them. Public models are immutable after parsing. Nested values must not permit mutation to change a recorded plan unnoticed; canonical hashes revalidate before use.

Report acknowledgments distinguish accepted, duplicate, conflict and rejected. Only accepted/duplicate acknowledge durable storage. Corrections append linked events. Completion is not acceptance; host preference is never a test result. Terminal execution state cannot regress when earlier events arrive.

CLI version 1 uses exit codes 0 for a handled typed response, 2 for invalid input/version, 3 for conflicting idempotency reuse, 4 for transport/storage failure preventing a normal response. JSON status is authoritative. The host starts the total deadline before process launch; cancellation must not authorize execution from a partial response. Retrying an uncertain commit uses the original key.

Breaking contract changes require a major version. Version 1 initially has no deprecated field aliases. Adapters negotiate supported major versions before use. Every amended contract adds positive/negative fixtures and repeats Python/Node parity and the OS matrix, including named validators.

## Open questions

The owner approved the October 12 judgment amendment in
`evidence/EXPERIMENT/fix-review-20261011/round-3/version-amendment.json`.
`JudgmentPolicy` and `JudgmentRecord` accept historical `JudgeCandidate-v1` and
current `JudgeCandidate-v2`, preserving v1 parsing in route, replay and recovery
schemas. Only v2 may dispatch the changed task suitability template. This is an
additive literal amendment within existing schema versions, not a replacement of
historical records. Rendered request templates and the selected-profile projection
bind new cache and judge revisions. Existing study artifacts and consumed grants
remain unchanged. This amendment grants implementation and offline verification
only; it grants no study collection, empirical acceptance, merge or deployment.

Q-01/Q-03: contract implementation owns exact event/adapter shapes and cancellation behavior, blocking CONTRACT freeze. Q-04: toolchain implementation owns platform/version proof, blocking CONTRACT freeze. Q-05: vocabulary implementation owns deterministic scope enforcement, blocking CONTRACT freeze.

Q-06/Q-07: routing/costing implementation owns provider inventory, token bounds and budgets, blocking ROUTE acceptance. No enabled model or spending authority is inferred. Q-08: catalog implementation starts with no optional resources automatically enabled; user admission remains explicit and blocks only use of that resource.

Q-09/Q-10: storage/privacy implementation owns storage recovery and archive details; ROUTE supplies collection exclusions, opt-out and deletion before storing real tasks, LEARN supplies archival. Q-11: experiment implementation owns isolation and budgets before EXPERIMENT execution. Missing limits disable experiments.

Q-12/Q-13: evaluation implementation and the user own consequential quality floors, regression margins and empirical calibration. Schemas permit explicit thresholds; no live release-holdout evaluation or policy promotion is permitted until thresholds are recorded before exposure. This does not block offline boundary tests or synthetic metric fixtures.

Q-14: Git-home choice is resolved; governance implementation still owns adoption/representation proofs before PREPARE. No canonical adoption is performed here.

EXPERIMENT implements Q-11 software controls with trusted immediate/deferred adapters, conservative full-context reservations and a restricted Linux runtime. The proof of that runtime needs a container; no workflow that a push or a pull request triggers runs it, and the `EXPERIMENT verification` workflow, dispatched by hand, does ([EXPERIMENT readiness](experiment-readiness.md)); its October 2026 record is with [the record of Consiliency/jevdrill#1](pr1-review-record.md). Q-12/Q-13 remain empirical owner decisions: no additional critical failures is required, and noncritical family tolerances must be calibrated separately. Default commands grant no execution or promotion authority. Missing evidence is unknown; absent outcomes do not become measured critical failures. A new development allowance and actual bounded JEV configuration are required for the linked selection study.

## Changes to accepted decisions

**JD-043, local defaults (owner decision, 2026-11-22).** JD-043 says that local task and context retention and local analysis are enabled by default, with opt-out. The owner has decided that they are off by default: nothing is retained or analysed until a setting turns it on, as `src/jevdrill/settings.py` has it. Only the default changes. JD-043's exclusions for credentials and projects, its rule that external providers for background experiments need separate authorization, and its rule on compact retained measurements stand. The text of JD-043 in `specs/jevdrill-design-input.md` is left as written, because `evidence/CONTRACT/coverage.json` pins it; this paragraph takes precedence over it. See Consiliency/jevdrill#94.

**JD-079, default experiment limits (owner decision, 2026-11-22).** JD-079 says that once experiments are enabled, JEV Drill defaults to one background experiment at a time and two candidate plans per experiment. The owner has decided that no default is supplied: every proposal states its own counts, at least two candidates and a concurrency of at least one, and a proposal that leaves either out is refused, as `baml_src/contracts.baml` and `baml_src/boundary.json` have it. Only the default changes, and no code changes. The rest of JD-079 stands, including: explicit time and compute limits before execution; configured per-experiment and daily spending ceilings for external model calls, in addition to provider authorization; that immediate bakeoffs also respect the host's remaining task budget and deadline; and that limits do not themselves enable experiments or expand permissions. The text of JD-079 in `specs/jevdrill-design-input.md` is left as written, because `evidence/CONTRACT/coverage.json` pins it; this paragraph takes precedence over it. EC-EXPERIMENT-1 in `specs/phase-plans-v1.md` still says "default limits allow one background experiment/two candidates"; the roadmap is not edited by this record. See Consiliency/jevdrill#99.

**JD-045, maintenance and analysis (owner decision, 2026-12-01).** JD-045 says that maintenance owns eligible analysis through the application layer. The owner has decided that a completed maintenance run saves no analysis. A maintenance request carries no settings, so it cannot know whether the user has enabled local analysis or excluded a path; evidence is updated only by an `analyze` request, under that request's settings. A completed run still passes the stored objectives of the last analysis through the credential check, as `docs/sanitization-contract.md` says. The rest of JD-045 stands. The text of JD-045 in `specs/jevdrill-design-input.md` is left as written, because `evidence/CONTRACT/coverage.json` pins it; this paragraph takes precedence over it. See Consiliency/jevdrill#192.

**EC-ROUTE-6, small catalogs (owner decision, 2026-12-29).** EC-ROUTE-6 in `specs/phase-plans-v1.md` says that the application itself advances domain → specialty → task → candidate descriptions → selected instructions. The owner has decided that discovery asks about the resources directly, without the domain, specialty and task questions, when a catalog has at most 8 resources that can be asked about, unless `max_candidates` is below their number: then those questions stay. Reason: those questions only order the search, and with answers of about 285 ms they used up the 5 seconds. Larger catalogs are unchanged, and so are the limits, the contracts and the stored records' form. The rest of EC-ROUTE-6 stands. Its text is left as written; this paragraph takes precedence over it. What counts toward the 8, and the untested assumption that Jev answers a resource's question the same way without the category questions, are in `docs/route-interfaces.md`. See Consiliency/jevdrill#347.
