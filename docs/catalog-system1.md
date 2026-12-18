# System 1 catalog review

Freeze one reviewed taxonomy per revision. J1 triages complete sources against
it. J2 independently checks selected candidates for domain suitability. Both
produce research evidence only. This checkout lacks the original ingestion,
taxonomy and Sol review snapshots needed to measure historical agreement.

## Try a local-only pilot

Use a POSIX host with `fcntl` (Linux or macOS). From the repository root, use
the project's already installed Python 3.14 environment. Keep each experiment
private and outside the checkout. Always specify `--engine jev` on both review
scripts because the default engine is Sol.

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
  `budget.json` reserves calls and spend before dispatch, including failed
  attempts. Reservations accumulate per root, so allocate separate stage budgets.
- Without matching approved `calibration`, scored predictions stay in
  `shadow`. Missing ranked probabilities yield `scores_unavailable`. Automatic
  completion needs reviewed holdout evidence, exact stage/group, model,
  taxonomy, schema, rubric, beam and layout bindings, curation confidence,
  choice probability and margin floors and per-score cutoffs. See
  [the calibration checks](../scripts/catalog_review.py) in `_calibrated`.
  For uncertain calibrated decisions, Sol fallback requires a separately
  authorized `sol` policy with provider `chatgpt_subscription`, its own source
  allowlist, consent and budgets, and verified zero input and output rates.
  Leave it absent to keep such escalations unresolved.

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
Fix the content-hash split and acceptance floors before fitting. Optional
`--min-support` and `--min-agreement` yield advisory thresholds only. The
report always sets `approved` to false. Agreement measures consistency with
prior judgments and establishes neither effectiveness nor savings.
