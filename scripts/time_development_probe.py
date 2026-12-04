"""Time the product's readiness probe on an image's first start, without gating on it.

The runtime job of `.github/workflows/experiment-phase.yml` runs this between the pull and the
step that starts the image twice (Consiliency/jevdrill#250). It calls the product's own probe,
`RestrictedContainerRunner.evaluate`, with the source and inputs the product's readiness check
passes, but with 30 seconds where the product allows 2; then once more, to compare. For each call
it prints one line: the status, whether the answers are right, the time the product measured
(`duration_ms`, present only when the output parsed) and the time this script measured around
the whole call (`wall_ms`). It returns 0 whatever the probe returns or raises, and prints an
exception by its class name alone. It writes no file and reads no environment variable.
"""

import sys
from time import monotonic
from uuid import uuid4

from jevdrill.integrations.experiments import RestrictedContainerRunner

# The readiness check's call, but for the deadline (src/jevdrill/integrations/development.py).
SOURCE = "function solve(x) { return x; }"
INPUTS = [[1]]
DEADLINE_SECONDS = 30
LABELS = ("first", "second")


def make_runner(image_id):
    """The product's runner for the inspected image; a test replaces this."""
    return RestrictedContainerRunner(image_id)


def timed_call(runner, label):
    """One call of the probe, timed; its line, for every return and every exception."""
    began = monotonic()
    try:
        result = runner.evaluate(SOURCE, INPUTS, began + DEADLINE_SECONDS, run_id=str(uuid4()))
    except Exception as error:  # noqa: BLE001 - the measurement never gates the job
        status, answers, duration = f"raised:{type(error).__name__}", "none", "none"
    else:
        status = result.get("status")
        answers = result.get("answers")
        answers = "none" if answers is None else "ok" if answers == [1] else "wrong"
        duration = result.get("duration_ms")
        duration = "none" if duration is None else duration
    wall = int((monotonic() - began) * 1000)
    return (
        f"probe on the {label} start: status={status} answers={answers} "
        f"duration_ms={duration} wall_ms={wall} deadline_s={DEADLINE_SECONDS}"
    )


def main(argv):
    if len(argv) != 1:
        print("usage: time_development_probe.py IMAGE_ID", file=sys.stderr)
        return 2
    runner = make_runner(argv[0])
    for label in LABELS:
        line = timed_call(runner, label)
        print(line, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
