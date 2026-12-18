"""JEV Drill application package."""

import os
import sys

# Keep the legacy profiler opt-out and the import-order guard for hosts that
# preloaded another bridge. Our 0.28.0 SDK disables recording in its embedded
# policy before runtime initialization, even when imported directly.
os.environ["BAML_PROFILE"] = "0"
profiling_known_off = {"baml_bridge", "baml_sdk"}.isdisjoint(sys.modules)
