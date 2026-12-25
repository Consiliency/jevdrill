"""Time the `docker info` command of the product's readiness check, without gating on it.

The runtime job of `.github/workflows/experiment-phase.yml` runs this between the step that
starts the image twice and the runtime proof (Consiliency/jevdrill#279). It runs the command that
`src/jevdrill/integrations/development.py` runs, `docker info --format '{{json .}}'`, with 30
seconds where the product allows 5; then once more, to compare. For each call it prints one line:
the exit code, or the class name of the exception alone; whether the output read as a JSON object
(read at exit 0 only, as the product reads it); and the time this script measured around the
whole call (`wall_ms`). It never prints the command's output or its error text. It returns 0
whatever the command returns or raises. It writes no file, reads no environment variable and
imports nothing of `jevdrill`.

The time is the command's alone, in this script's own process, with 30 seconds allowed. It is not
the product's decision at 5 seconds, and it is not the time of any call the proof makes.
"""

import json
import subprocess
import sys
from time import monotonic

# The readiness check's command, but for the limit (src/jevdrill/integrations/development.py).
COMMAND = ["docker", "info", "--format", "{{json .}}"]
DEADLINE_SECONDS = 30
LABELS = ("first", "second")


def read_json(output):
    """`object`, `other` or `invalid`: what the output parses to, as the product parses it."""
    try:
        value = json.loads(output)
    except ValueError, RecursionError:
        return "invalid"
    return "object" if isinstance(value, dict) else "other"


def timed_call(label):
    """One call of the command, timed; its line, for every return and every exception."""
    result = error = None
    began = monotonic()
    try:
        result = subprocess.run(COMMAND, capture_output=True, check=False, timeout=DEADLINE_SECONDS)
    except Exception as caught:  # noqa: BLE001 - the measurement never gates the job
        error = caught
    wall = int((monotonic() - began) * 1000)
    if error is not None:
        status, shape = f"raised:{type(error).__name__}", "none"
    else:
        status = f"exit:{result.returncode}"
        shape = read_json(result.stdout) if result.returncode == 0 else "none"
    return (
        f"docker info, {label} call: status={status} json={shape} "
        f"wall_ms={wall} deadline_s={DEADLINE_SECONDS}"
    )


def main(argv):
    if argv:
        print("usage: time_docker_info.py (takes no argument)", file=sys.stderr)
        return 2
    for label in LABELS:
        line = timed_call(label)
        print(line, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
