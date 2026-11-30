"""A line per finished test phase, kept while the probe child runs.

The conformance fixture (tests/conformance/conftest.py) names a file in its own temporary
directory in JEVDRILL_HOST_CASE_LOG, for the probe child only. pytest writes failure text only at
the end of a session, and a watchdog stop ends the child before that; so each phase's outcome,
seconds and failure text are appended here as the phase finishes, one JSON line each, flushed and
closed. Without the variable this file does nothing. It prints nothing.
"""

import json
import os


def pytest_runtest_logreport(report):
    path = os.environ.get("JEVDRILL_HOST_CASE_LOG")
    if not path:
        return
    line = {
        "id": report.nodeid,
        "when": report.when,
        "outcome": report.outcome,
        "seconds": report.duration,
    }
    if not report.passed:
        line["text"] = "\n".join(
            [report.longreprtext, *(f"--- {title} ---\n{body}" for title, body in report.sections)]
        )
    with open(path, "a", encoding="utf-8") as log:
        log.write(json.dumps(line) + "\n")
        log.flush()
