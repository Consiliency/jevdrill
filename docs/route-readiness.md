# ROUTE readiness

The ROUTE verifier selects its phase-owned tests explicitly, including every required executed control. The HOST, LEARN and EXPERIMENT collectors are on `main`, each with a workflow that is dispatched by hand (see [roadmap status](roadmap-status.md) for what has run). None adds a path to this selection: the HOST collector calls this one unchanged and then runs its own commands, the LEARN collector calls HOST's in the same way, and the EXPERIMENT collector LEARN's. Each reducer binds its own commands and assertions. The HOST conformance tests against the installed host integration are on `main`, under `tests/conformance/`; only the HOST collector's own command runs them, in the three workflows that are dispatched by hand. One LEARN test on `main` needs that installed integration (`tests/application/test_learning.py::test_installed_discovery_host_tasks_reports_analysis_and_entered_denials`); the `Unit tests` workflow deselects it.

ROUTE implements discovery, durable task routing/reporting and replay on the
strict BAML boundary. Discovery advances its own questions through catalog
metadata, records uncertainty and returns admitted instructions. A successful
stored discovery can feed each independently constrained task through route-v2.
The application does not decompose objectives or launch executors; HOST must be
replanned against the interfaces in `docs/route-interfaces.md`.

The current verdict is the `route-verification` artifact of the ROUTE verification
workflow for the commit under test. A local run writes the same report to
`evidence/ROUTE/verification.json`, which is not committed. Acceptance requires
all seven EC-ROUTE criteria and IF-0-VC-2, matching current-source native
Linux/macOS/Windows Python 3.14 manifests, pinned generation, shared fixtures,
privacy/crash controls, installed-package checks and the five-second cold CLI
boundary. The reducer checks executed test identities and outcomes as well as
command, source and assertion digests. Old four-criterion reports and skipped or
missing controls fail. Earlier reports stay with the record of Consiliency/jevdrill#1
and are not on `main`.

```sh
BAML_CLI=/path/to/baml-cli uv run python scripts/verify_route_phase.py --local-only
uv run python scripts/verify_route_phase.py --reduce-only
```

Local-only collects one native platform and does not close the full matrix.
Collection is bounded to ten minutes; reports flag runs above the five-minute
proof-cost target. Neither allowance changes the product deadline.

The CLI accepts one JSON document on stdin and produces one JSON response on
stdout. Use `--storage PATH` and the host's spawn-inclusive
`--remaining-budget-ms N`. ROUTE's commands are `discover`, `route`, `report`,
`inspect`, `delete`, `inspect-discovery` and `delete-discovery`. Exit codes are
0 handled response, 2 invalid input/version, 3 idempotency conflict and
4 infrastructure/deadline failure. Native Windows verification uses the installed
interpreter with `-m jevdrill.cli`, following the existing unsigned-launcher
configuration; it does not change security policy.

The store that `--storage` names is opened by its real path, with every link in the path followed. It is not opened, and the command exits 4, when the store file has a second hard-link name, or when a separate SQLite log stands beside the symbolic link given for it. A store that an earlier version used through a link can have kept material left beside that link, which a deletion then does not remove. Before trying another name or removing a link, follow [the precautions for a refused store](experiment-run-interfaces.md#before-reopening-a-refused-store).

Request privacy and provider authority apply before each built-in or injected discovery adapter call.

Requests needing a new injected task or discovery judgment with an explicit spending ceiling fail before preparation or dispatch; that adapter mode is unsupported. Built-in adapters retain their verified pricing checks. The request model must match the configured adapter model, and the supported token counter is `utf8-bytes-upper-bound-v1`. DevelopmentJudge is pinned to `jev-1.13.0`. An injected judge or observer that names no `model_revision` is taken to be for `jev-latest`.

The built-in adapters accept two values of `model_revision` in a judgment policy: `jev-latest` and the fixed version `jev-1.16.0`. There is no new default: the caller names one of the two, and any other value is refused with nothing sent. The request sends the name that the policy gives, and both names send the same request otherwise. Bounds, time limits and answer checks are the same for both. JEV Drill does not reuse a stored route or discovery made under one name for a request that names the other, and the same idempotency key with the other name is a conflict. A route under one name does accept a discovery made under the other when the caller links it with `discovery_ref` (`tests/integrations/test_jev_fixed_version.py`).

**Records name the version that was requested. They do not prove which version answered.** `jev-latest` is a name that the provider can point at another version at any time. The adapters do not read the version that the provider's reply states, and no record keeps it.

For both names the credential is the environment variable `TYPESAFE_API_KEY`. The adapter reads it at each call; when it is missing or blank, nothing is sent and the judgment fails as any failed call does. When a call fails under either name, the error that `JevAdapter.judge` raises names the kind of failure in its `__cause__`, for example `RateLimited`, and holds none of the provider's text. That `__cause__` is not a `BamlError`.

**How `route` and `discover` send a Jev request.** Both built-in adapters send it the same way for both names and to both of the provider's addresses, the normal one and the US one below (`tests/integrations/test_jev_us_address.py`):

- **They do not follow redirects.** Only a reply with status 200 is an answer. A reply that redirects is a failed judgment, and nothing is sent to the address it names. A reply longer than 65,536 bytes is a failure too.
- **They do not use a proxy.** They read no proxy setting from the environment. **Someone who must go through a proxy to reach the provider cannot send these requests:** each one is a failed judgment.
- **They check certificates** against the authorities that Python itself finds. `SSL_CERT_FILE` and `SSL_CERT_DIR` in the environment of JEV Drill are passed on, so a network that inspects TLS traffic can name its own authority there. `SSL_CERT_FILE` adds to the system's authority directory. To trust only your own, set `SSL_CERT_DIR` too. On Windows, the certificates that the system trusts always count as well. No other certificate setting is read.
- **Each request starts a small process.** It is a Python process of its own, started from `sys.executable`, that ends at the time limit, also when JEV Drill itself was killed. It gets the request and the credential on its standard input. **Do not allow these requests where `sys.executable` is not Python,** for example in a program that has Python built in: that other program would receive the credential and the task text. Where `sys.executable` is not set, the judgment fails and nothing is sent.

**The provider's US address is an operator's choice, off by default.** `JEVDRILL_JEV_ADDRESS=us` in the environment of the `jevdrill` process, or `jev_address="us"` for `Application` in a Python host, sends every built-in routing and discovery request of `route` and `discover` to `https://api.us.typesafe.ai/v1` and to no other address. Unset or `default` is the normal address, and nothing then differs from a program without the setting. `route` and `discover` refuse any other value, and an argument that differs from the environment, before anything is sent. The command line then exits 2 with `invalid_input`, and one line on standard error names the variable but not its value. A caller's request cannot change the setting (`tests/integrations/test_jev_us_address.py`).

- **What the provider promises.** Requests to this address are processed in the US, as TypeSafe's page on [regional endpoints](https://docs.typesafe.ai/api/regional-endpoints) said on 2026-12-29. JEV Drill cannot check this.
- **A failure stays a failure.** Nothing is sent to the normal address in its place and nothing is tried again.
- **Price.** The US address costs 1.1 times the normal price, as read on 2026-12-29. JEV Drill cannot tell which address a caller's rate is for, so it multiplies every given input rate by 1.1 for estimates, reservations and spending ceilings. A caller who already gives the US rate gets an estimate that is 10% too high.
- **Injected judges and observers are refused** while the setting is on, because they choose their own address. That includes the judge of a study (`DevelopmentJudge`): run a study with the setting off.
- **Records do not name the address in plain words.** It is part of the digests that decide reuse, so a new request does not reuse a route or discovery made through the other address. The same discovery key after a change of the setting is a conflict. The same route key returns the stored route and sends nothing. As with the two version names, a route accepts a discovery made through the other address when the caller links it.
- **What it does not cover.** The [catalog scripts](catalog-system1.md) and the studies stay on the normal address.

Discovery reserves provider work durably before dispatch. Each key has its own
immutable allowance; interrupted same-key recovery makes no new provider call.
It atomically commits supported partial guidance or interrupted failure.
Terminal observations are audit-only. Objective tombstones span producers in
one project/workspace and invalidate all attempts, retries, replay and linked
route commits. Existing task records keep their independent lifecycle.

Raw objective/context/description retention is opt-in. Retained discovery content uses the ordinary artifact lifecycle, keyed by its discovery ID: archive prompt, encrypted archival after the grace period, and expiry. Seeds, questions and replay traces remain metadata-only; retries do not recreate expired raw content. Objective deletion removes the associated artifacts.

Portable v1 recovery preserves successful discovery metadata but omits raw discovery artifacts, whose objective-to-content lifecycle mapping is local. Local encrypted archival and restore remain available before expiry; portable recovery does not revive deleted objective content.

Metadata replay validates
questions, answers, FIFO transitions, budget deltas and deterministic selection
from recorded admission/compatibility/context facts without regenerating prompts
or using a live catalog. Excluded attachments are left out before submission and
persistence. Selected catalog instructions remain local except
for explicitly returned guidance. No hidden reasoning is retained.

What the credential check refuses, and what it does not detect, is described in one place: [the credential-check contract](sanitization-contract.md).

The pinned TypeSafe patch and attribution are preserved. Missing usage/prices
remain unknown; conservative UTF-8 packing is a bound, not measured usage.
Output planning reservations do not enforce provider output. A requested hard
output ceiling rejects before dispatch. Spending ceilings require verified input
pricing and zero output rate. Task spending/token ceilings require verified
whole-run execution limits and later host enforcement; planning estimates alone
cannot establish compliance.

Evidence uses synthetic public inventories, caller flows and loopback BAML
judgments. It establishes software behavior, not live latency, model quality,
professional suitability, production companion readiness or policy promotion.
Replan HOST, then LEARN/EXPERIMENT/PREPARE in dependency order. Independent live
quality evidence and real decomposition remain downstream work.

The credential check also runs on supplied objective descriptions and recorded learning context before assessment and history retention, and on every mapping key. A refused analysis request stores nothing. Routing persists monotonic learning restrictions before committing a replayable decision, so a post-commit crash cannot drop an opt-out. Storage version 4 preserves one learning dependency per task and objective; migration retains known version-3 rows, and deletion also consults retained context lineage to invalidate dependencies omitted by the earlier key. This does not claim to reconstruct already-lost historical evidence.
