# Pinned TypeSafe client patch

Derived from [BoundaryML/baml, baml-language-0.20.1](https://github.com/BoundaryML/baml/tree/baml-language-0.20.1/baml_language/crates/baml_builtins2/baml_std/typesafeai), licensed under Apache-2.0. The full license is in `LICENSE` and ships in the Python package as `BAML_TYPESAFE_LICENSE`.

Original 0.20.1 SHA-256 digests

- `client.baml`: `16037c676b8cb05ededc0493572fbbe4132227e2c76a8a170f5e4d4834b4b538`
- `ns_internal/jev.baml`: `02dfddea40678d582d3fb4bf069705acb394ecb183832e9090c038437d56d8c3`

The [0.28.0 provider](https://github.com/BoundaryML/baml/blob/baml-language-0.28.0/baml_language/crates/baml_builtins2/baml_std/typesafeai/ns_internal/jev.baml) has SHA-256 `8cc95cd33d73e431279009eb834c2ea4e76da324a61e625257dea90f80dc85da`. Drill uses the pinned client directly for timeouts, request construction, reflection, and answer decoding. The local copy of `client.baml` has been retired.

The remaining `observe` function adapts the provider's invocation to accept independently missing or invalid counters. It reports a numeric observation before decoding the answers, then attaches standard usage only when both counters are known. The upstream response type still requires both counters when usage is present. Calls use BAML transport with wire capture disabled. No HTTP proxy or second provider call is introduced.

Remove this copy after a reviewed upstream version preserves partial counters and passes the request, score-boundary, failure, privacy, timeout and cancellation tests in `tests/contracts/test_jev_boundary.py`. A numeric-success test alone is insufficient. Do not update this copy independently of its source bindings and parity evidence.
