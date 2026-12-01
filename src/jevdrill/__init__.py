"""JEV Drill application package."""

import os
import sys

# BAML profiles calls unless BAML_PROFILE turns that off: it writes each call's arguments,
# unencrypted, under the working directory. The variable is set here, before the package loads
# BAML. If BAML is loaded already, setting it does nothing and its value now is not evidence of
# its value then, so the profiler is not known to be off.
os.environ["BAML_PROFILE"] = "0"
profiling_known_off = {"baml_bridge", "baml_sdk"}.isdisjoint(sys.modules)
