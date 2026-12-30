# Public contract boundary

Status: route-v1 remains supported; ROUTE adds discovery-v1 and a linked route-v2 wrapper. Current native acceptance is recorded by the ROUTE reducer.

Author fields in `baml_src/contracts.baml` and `baml_src/discovery.baml`, constraints in `baml_src/boundary.json`, then run `scripts/check_generated_contracts.py --write` with the pinned compiler. Generated Pydantic code lives in `src/baml_sdk`; published JSON schemas live in `schemas`. Never edit these outputs. Drill keeps the default Python package name `baml_sdk`. Synchronous adapters use the generated `_sync` functions. The unsuffixed functions are asynchronous.

The generator verifies the compiler manifest before it [disables recording](experiment-interfaces.md#bridge-recording), converts Python template line endings to LF, cleans blank lines and updates the affected hashes. Comparison decodes the Base64 and LZ4 program data and checks the [ABI 43 artifact checksum](https://github.com/boundaryml/baml/blob/baml-language-0.28.0/baml_language/crates/baml_artifact/src/lib.rs) before normalizing complete, length-prefixed authored source filenames to POSIX separators.

The 0.28.0 Windows compiler also produces a different [compilation unit hash](https://github.com/BoundaryML/baml/blob/baml-language-0.28.0/baml_language/crates/bex_vm_types/src/identity.rs#L57-L74) for Drill. Comparison translates this one field only when Windows paths were present and the entire payload after path normalization matches its reviewed SHA-256. All instructions, interface and dependency hashes, the compiler fingerprint and the recording policy must still match. The checked-in program keeps its original compiler bytes.

When BAML changes, compare the two checksum-verified artifacts again. Refresh the Windows payload and unit pins in `scripts/check_generated_contracts.py` only after confirming that path normalization leaves exactly the single 32-byte unit hash difference. A change elsewhere requires investigation.

Use `jevdrill.contracts.parse_contract(name, payload)` at every public boundary. It checks JSON portability, strict schemas and named semantic rules before creating an immutable serialized snapshot. Generated Pydantic constructors alone are permissive and are not public input validators. Model and dictionary views are fresh copies. `ContractError` avoids including rejected input values.

The registry terms include `execution_plan`, `execution_run`, `routing_decision`, `measurement`, `settings` and `comparison_experiment`; their exact identifiers and owners are in `vocabulary.yaml`. Five routing outcomes are separate tagged shapes. Only `ready` includes an executable plan. Contract shapes do not establish model availability, spending authority or execution permission.

## Canonical payload digest

Version 1 uses SHA-256 over UTF-8 JSON with no whitespace. Each value is tagged: `["null"]`, `["boolean", value]`, `["string", value]`, `["number", hex]`, `["array", tagged_items]`, or `["object", sorted_key_value_pairs]`. Number hex is the big-endian IEEE-754 double representation; negative zero becomes positive zero. Whole-number magnitudes above 2^53−1, nonfinite numbers and lone Unicode surrogates are rejected. Keys sort by Unicode scalar value, arrays retain order, and strings are not normalized. Money uses decimal strings.

The complete validated payload is hashed, with no implicit field exclusions. Durable idempotency lookup will scope keys by project, producer and operation; HOST must test that same-key/same-digest is duplicate and same-key/different-digest is conflict. The digest helper does not implement durable storage.

## Events and transport

`boundary.json` records execution and experiment transitions. Corrections append a new event referencing the superseded event; self-correction is rejected. Storage must preserve originals, rebuild projections and prevent late events from regressing terminal outcomes. These persistence behaviors belong to HOST/LEARN.

Report acknowledgment variants are accepted, duplicate, conflict and rejected. Durable acknowledgment is reserved for accepted/duplicate after commit. CLI exits are 0 for typed responses, 2 for invalid input/version, 3 for idempotency conflicts and 4 for transport/storage/deadline failure. The CLI discriminates discovery inputs and route-v1/route-v2 inputs before selection. Version 1 accepts no deprecated aliases. Future changes require regenerated fixtures and repeated language/platform checks.

## JEV telemetry

The pinned bridge is tested with a synthetic loopback server. JEV wire capture is disabled. Treat upstream events as sensitive because they can contain message text, model names and response headers. `telemetry.retain_jev_call` retains only numeric timing and usage fields from JEV call events. Other events and all bodies, headers, arguments and provider metadata are discarded. Missing usage stays unknown; separate usage events are not added to the same call's counters. Production candidate and discovery adapters send their requests themselves, not through the bridge ([how a request is sent](route-readiness.md)). They keep independently known counters before answer decoding, as the [TypeSafe patch](../baml_src/ns_typesafe_patch/UPSTREAM.md) does in the generated functions. See [experiment interfaces](experiment-interfaces.md) for the separate bridge recording controls.

Cancellation is tested through the async bridge. Adapters must preserve cancellation and convert typed provider errors into redacted routing failures. The previous bridge rejected Python provider objects in FunctionSpec client overrides during its interface-union check. Keep client overrides inside BAML until Python-side overrides have been verified with the pinned bridge.
