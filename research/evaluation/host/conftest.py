"""A line per finished test phase, kept while the probe child runs.

The conformance fixture (tests/conformance/conftest.py) names a file in its own temporary
directory in JEVDRILL_HOST_CASE_LOG, for the probe child only. pytest writes failure text only at
the end of a session, and a watchdog stop ends the child before that; so each phase's outcome,
seconds and failure text are appended here as the phase finishes, one JSON line each, flushed and
closed. Without the variable this file does nothing. It prints nothing.

An exception raised here would end the child's session as an internal error, so none escapes: a
line that cannot be built or written is counted, and the next line written carries the count as
`lost_before`. Lines lost after the last line written are not counted anywhere.
"""

import json
import os

lost = 0


def pytest_runtest_logreport(report):
    global lost
    path = os.environ.get("JEVDRILL_HOST_CASE_LOG")
    if not path:
        return
    try:
        line = {
            "id": report.nodeid,
            "when": report.when,
            "outcome": report.outcome,
            "seconds": report.duration,
        }
        if not report.passed:
            line["text"] = "\n".join(
                [
                    report.longreprtext,
                    *(f"--- {title} ---\n{body}" for title, body in report.sections),
                ]
            )
        if lost:
            line["lost_before"] = lost
        with open(path, "a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")
            log.flush()
    except Exception:  # noqa: BLE001 - any exception here would end the session
        lost += 1
        return
    lost = 0
