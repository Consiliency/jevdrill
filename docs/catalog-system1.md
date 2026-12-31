# System 1 catalog review

Freeze one reviewed taxonomy per revision. J1 triages complete sources against
it. J2 independently checks selected candidates for domain suitability. Both
produce research evidence only. This checkout lacks the original ingestion,
taxonomy and Sol review snapshots needed to measure historical agreement.

## Try a local-only pilot

Use a POSIX host with `fcntl` (Linux or macOS). From the repository root, use
the project's already installed Python 3.14 environment. Keep each experiment
private and outside the checkout. Always specify `--engine jev` on both review
scripts because the default engine is Sol. J1 accepts `--policy` only with
`--engine jev`. Standalone Sol runs without a policy file.

This synthetic example permits **zero provider or Sol CLI calls**. It needs no
credentials. Run the blocks in the same shell.

```sh
export BAML_PROFILE=0 BAML_TELEMETRY=off JEVDRILL_BAML_TELEMETRY=off DO_NOT_TRACK=1
umask 077
work=$(mktemp -d) || exit 1
mkdir "$work/input"
printf '%s\n' 'Compare two designs and record each tradeoff.' > "$work/input/guide.txt"
cat > "$work/input/manifest.json" <<'JSON'
{"records":[{"id":"demo","repository":"synthetic","path":"design/SKILL.md",
 "status":"ok","text_path":"guide.txt","kind":"skill","metadata":{},
 "sha256":"7f7f3880c6b8cc68f4d5bf9b0e8bb6846f6e5b050d2609802105f8f04c075b3b"}]}
JSON
cat > "$work/taxonomy.json" <<'JSON'
{"domains":[{"id":"computing","name":"Computing","subdomains":[
 {"id":"computing.design","name":"Design"}]}],
 "task_facets":["compare"],"constraint_facets":["offline"]}
JSON
cat > "$work/local.json" <<'JSON'
{
  "provider":"typesafeai", "model_revision":"jev-1.14.0", "beam_width":2,
  "enabled":false, "local_only":true, "cloud_allowed":false,
  "disclosure_allowed":false, "allowed_sources":{},
  "timeout_seconds":60, "remaining_calls":0, "remaining_spend":"0",
  "max_input_tokens":32000, "max_state_question_tokens":16000,
  "allow_long_context":false
}
JSON
```

For your own snapshot, use unique source IDs and complete UTF-8 files beneath
the manifest directory. Hash the exact bytes, including line endings. Keep
the files in place because the queue records absolute paths. Use unique root
IDs, named `root.specialty` children and ordered facet lists. Treat source text
and metadata as untrusted data. Never follow embedded commands or links.

```sh
python scripts/catalog_review.py prepare --engine jev --policy "$work/local.json" \
  --manifest "$work/input/manifest.json" --taxonomy "$work/taxonomy.json" \
  --root "$work/j1" --pilot-size 1
python scripts/catalog_review.py run --engine jev --policy "$work/local.json" \
  --root "$work/j1" --scope pilot
```

Expect one `blocked` row and zero reviews. Local-only runs can reuse compatible
private predictions. Inspect `queue.json`, `summary.json` and `predictions/` under
the J1 root. Only completed reviews have envelopes in `results/`. Review the
pilot and rubric before requesting `--scope all --approve-full`. That flag
changes the sweep scope only.

## Freeze an independent J2 selection

The demo selects **zero** candidates. For a meaningful pass, point `--triage`
at a separate, frozen triage root with a `queue.json`, eligible `complete` rows,
matching `results/<cache_key>.json` envelopes and readable source files. An
original Sol triage snapshot works even when Jev has only shadow predictions.

```sh
python scripts/catalog_domain_review.py prepare --engine jev --policy "$work/local.json" \
  --triage "$work/j1" --root "$work/j2"
python scripts/catalog_domain_review.py run --engine jev --policy "$work/local.json" \
  --root "$work/j2"
```

J2 inherits the triage taxonomy. It freezes up to two candidates per group
without reuse and records gaps in `selection.json`. Prior decisions guide
selection only. The reviewer sees fresh source text, permitted metadata,
the group and checks. Inspect private `predictions/` for partial checks even
when no final review exists. Resume with `run`. Use a fresh root for a new
selection, stage, engine, model, taxonomy, layout or calibration.

J2 asks a separate `applies:<key>` question for each conditional check. A
calibrated negative answer marks that check `not_applicable` and can waive
its cutoff. The answer to the check itself must still be valid. Missing
answers or required cutoffs prevent completion. With complete calibration,
ambiguity, insufficient context or missing required materials take precedence
and yield `deeper_review`. Otherwise a failed decisive check (such as group
fit) yields `reject`, other failures yield `deeper_review`, and a pass yields
`needs_evaluation`. Jev gives reasons only for failed checks.

Both stages keep constraint scores for description only. They have no cutoff
and cannot trigger escalation. Jev needs a short, exact source span for every
admission. It looks for task wording on non-rejects and specific rejection
markers on rejects. J2 rejection also requires wording from a failed check in
the same span. A missing match leaves the row unresolved. Inspect each cited
span in context. Even “Do not leave TODO comments” matches a rejection
marker. Verbatim word overlap cannot establish support for rejection.

## Before any live run

- Obtain explicit provider and source disclosure consent, including metadata.
  Use a separate policy with `enabled`, `cloud_allowed` and `disclosure_allowed`
  true, `local_only` false and `allowed_sources` mapping each authorized ID to
  its exact SHA-256. Pin a supported revision and verify context limits.
  The worker bounds rendered UTF-8 bytes for the whole request and the
  longest state plus question. Long context requires `allow_long_context` and
  verified `long_context_max_input_tokens` and `long_context_max_state_question_tokens` limits.
- Set a positive timeout and call ceiling, a USD spend ceiling and verified
  decimal strings for per-token `input_rate` and `output_rate`. Only a zero
  output rate is supported. Multiple calls may be needed per source.
- Without a matching approved profile, scored predictions stay in `shadow`.
  Missing ranked probabilities yield `scores_unavailable`. For uncertain
  calibrated decisions, Sol fallback requires a separately authorized `sol`
  policy with provider `chatgpt_subscription`, its own source allowlist,
  consent, context and budgets, and verified zero input and output rates.
  Leave it absent to keep such escalations unresolved.

### How the scripts send a Jev request

Both scripts send every Jev request the way `route` and `discover` do, and
always to the provider's normal address.
[How `route` and `discover` send a Jev request](route-readiness.md) has the details.

- **Redirects are refused.** Only a reply with status 200 is an answer. Nothing
  is sent to the address that a redirect names. The call counts as failed, its
  cost stays unknown and its reservation is kept.
- **No proxy is used.** The scripts read no proxy setting, so they cannot reach
  the provider from a network that requires one.
- **Each request starts one Python process** from `sys.executable`. It receives
  the request and the credential on its standard input and ends at the time
  limit. Do not run the scripts where `sys.executable` is not Python.
- **A reply over 65,536 bytes is a failed call** of unknown cost. A choice among
  255 options fits while their IDs average up to about 220 characters. So do the
  scores for about 500 task and constraint facets with keys of 80 characters.
  Keep larger taxonomies below that.

### Read the budget and workload together

`budget.json` tracks cumulative reservations by engine within one root.
Allocate separate budgets across roots. The worker checks consent and limits
before Sol preflight and reserves before model execution. A failed preflight
uses no Sol call. A confirmed block before transmission releases the current
reservation. Jev records such a block as `attempted: false` in the private
call history. The report counts it under `not_sent` and excludes it from
call totals. A blocked judgment still counts toward the two row attempts.
Use `--retry-errors` for an eligible failed or blocked attempt.

The worker keeps the full reservation for uncertain dispatch, crashes,
timeouts after dispatch and partial usage. This protects the cap when
actual charges are unknown. A crash before the prediction is saved can leave
more reservations than recorded calls. The report only covers matched
predictions, including their cached history. It cannot reconcile a bill.

Sol batch metadata retains one filtered usage entry per reported turn.
Completed or failed turns with missing or invalid usage contribute unknown counters.
Fallback counts one CLI invocation and sums a token counter only when every
turn reports it. If the CLI times out or exits unsuccessfully, its private
call record retains filtered per-turn observations with `usage_complete: false`
and unknown invocation totals and cost. Cached input and reasoning output are subsets of input and
output. The report counts `reasoning_output_tokens` and `reasoning_tokens`
once under `reasoning_tokens`. Conflicts, incomplete totals and subscription
costs stay unknown. Check `unknown_calls` alongside each `known_sum`.

J1 and J2 bind cached predictions and calibration profiles to the BAML
instructions, generated SDK entry points, embedded program and the code that
sends the requests (`src/jevdrill/integrations/jev.py`). After a change to these
inputs, prepare a fresh queue and recalibrate before using it.

Predictions and profiles made before the scripts refused redirects are therefore
not reused. `run` stops with a message on an earlier queue or selection and sends
nothing. J1 `prepare` counts the earlier predictions that it finds. An earlier
calibration profile no longer matches, so new predictions stay in `shadow`.

## Compare frozen snapshots offline

Supply trusted, original GPT-6 Sol snapshots under `$work/sol-j1` and
`$work/sol-j2`, each with its stage manifest (`queue.json` or `selection.json`)
and keyed `results/` including model, source, schema and rubric provenance.
Use corresponding Jev roots containing private `predictions/`. The demo alone
cannot supply these labels. The commands print aggregate JSON without reading
source bodies or calling providers.

```sh
python scripts/catalog_agreement.py --stage j1 --predictions "$work/j1" \
  --reference "$work/sol-j1" --reference-taxonomy "$work/original-taxonomy.json"
python scripts/catalog_agreement.py --stage j2 --predictions "$work/j2" \
  --reference "$work/sol-j2"
```

The optional J1 taxonomy file verifies the original rubric hash including
taxonomy formatting. If vocabularies differ, supply `--crosswalk FILE` with
both taxonomy digests and one-to-one domain and task mappings, including
unchanged IDs (see `--help`). Unmapped labels cannot serve as negatives.

Check `matching` first. Pairs require unique IDs, matching content hashes
and metadata, plus the same group for J2. Inspect missing, stale, duplicate,
incompatible and excluded counts. Compare raw Jev, accepted Jev and final
agreement alongside coverage, unresolved rows, requested/completed Sol
escalations and unknown usage or cost. Historical admissions cannot supply
missing per-check pass/fail labels. Avoid corrected publication outcomes.

## Evaluate and approve profiles separately

Fix the split and acceptance floors before collecting evidence. The default
`--holdout-modulus 5` assigns content hashes divisible by five to holdout.
Supply `--min-support` and `--min-agreement` together to fit advisory rules
on the remaining hashes. Check each `calibration[].decisions[]` entry's
`fit` and untouched `holdout` evidence separately, including support for
both score polarities. Historical J2 reviews lack direct `pass`/`fail` and
`applicable`/`not_applicable` labels. J2 needs a pool of compatible,
independently labeled selections for fit and holdout. Two selections per
group cannot provide both polarities in each split. J2 stays in shadow until
the labels support calibration and external approval.

Candidate evidence tests individual decisions. It does not replay extraction
or fallback. `observed_holdout_floors` checks actual matched holdout results
against the requested support and admission agreement for Jev completions,
`--min-coverage`, `--max-escalation`, `--max-calls`, `--max-cost-usd` and
`--max-elapsed-seconds` (summed call time). A missing measurement cannot pass
its floor. Agreement with prior judgments establishes neither effectiveness
nor savings.

The report and each `calibration[].candidate` always have `approved: false`.
Only after a separate external review of the evidence and limits may an
operator supply an approved copy in the policy's `calibration` object.
The worker trusts this approval. It does not verify the holdout report.

- Set `version` to `2` and `profiles` to an array of reviewed candidate objects.
  Each needs `approved: true` and a separately justified `curation_confidence`
  from 0 to 1. Preserve `domain_ids` and all candidate pins, including stage,
  group, model revision, provider, beam width and the taxonomy, schema,
  rubric, checks, context and protocol hashes. Exactly one approved profile
  must match.
- Each entry in `rules` has `kind`, ordered `requests` and `limits`. Each
  request identifies a `key`, `layout_digest` and `long_context` flag. Keep
  these exact, including every contributing request for a joint path.
  `choices` uses `min_probability` and `min_margin`, `paths` uses
  `min_joint_probability`, and `nouls` uses `negative_max` below `positive_min`.
- Required choice ties or scores below their floors, a tied retained path,
  no retained path or an ambiguous task score request fallback. Exploratory
  specialties below the joint path threshold need no choice cutoff.
