# Toolchain

The implementation targets CPython 3.14 (`requires-python >=3.14`), following the owner decision of November 19, 2026 to move the organization to Python 3.14. The contract foundation was first verified on CPython 3.13, the minor used by the isolated BAML proof; that evidence is retained under `evidence/CONTRACT/history/python-3.13`. Other Python minors remain unsupported until their complete compatibility matrix is recorded.

Use `uv sync --locked` and `npm ci`. Runtime dependencies and developer tools are locked in `uv.lock`; Node is a development-only cross-language schema consumer. The installed CLI exposes the implemented routing and discovery commands.

Use the stable [BAML v1 compiler 0.28.0](https://github.com/BoundaryML/baml/releases/tag/baml-language-0.28.0) with [`baml-bridge==0.28.0`](https://pypi.org/project/baml-bridge/0.28.0/). The December 18, 2026 upgrade moves both components together so the generated SDK and its runtime agree on the [artifact format](contracts.md). This pin supersedes the 0.20.1 inputs in the reviewed phase plans. The earlier compatibility proof and the [TypeSafe client provenance](../baml_src/ns_typesafe_patch/UPSTREAM.md) remain separate records. Repeat generation, schema, package, loopback and native platform checks for the new pin.

For direct compiler or SDK use, set `BAML_PROFILE=0` before startup and follow the [telemetry controls](experiment-interfaces.md). Run `uv run python scripts/install_contract_compiler.py --directory <empty-directory>` with a fresh directory outside the checkout. The installer verifies the release archive against the SHA-256 pin for Linux x86_64, macOS arm64 or Windows x86_64 before extraction. Set `BAML_CLI` to the returned `path` and run `uv run python scripts/check_generated_contracts.py`. Generation rejects a mismatched compiler or bridge. Regenerate the checked-in SDK and schema exports with `--write` when needed.

Generated package imports require the bridge. The development dependency `lz4` lets the verifier inspect the compressed bytecode in the generated SDK.

The CONTRACT gate requires native Linux, macOS and Windows results for Python 3.14; see `evidence/CONTRACT/platforms`. The earlier 3.13 matrix passed on Linux x86_64/Python 3.13.15, macOS arm64/Python 3.13.7 and Windows AMD64/Python 3.13.15 and is historical evidence only. This establishes the contract foundation's tested matrix, not support for unimplemented storage, scheduling or host features. A workflow file, wheel availability or mocked OS name is not platform verification.

Use a per-user workspace `TMPDIR` on hosts with constrained `/tmp` quotas. The verifier creates its own pytest temporary directory. Text inputs use UTF-8 explicitly and generated schema bytes use LF line endings on every platform.
