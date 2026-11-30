"""A line per finished test phase, kept while the probe child runs.

The conformance fixture (tests/conformance/conftest.py) names a file in its own temporary
directory in JEVDRILL_HOST_CASE_LOG, for the probe child only. pytest writes failure text only at
the end of a session, and a watchdog stop ends the child before that; so each phase's outcome,
seconds and failure text are appended here as the phase finishes, one JSON line each, flushed and
closed. Without the variable this file does nothing. It prints nothing.

An exception raised here would end the child's session as an internal error, so none escapes: a
line that cannot be built or written is counted, and the next line written carries the count as
`lost_before`. Lines lost after the last line written are not counted anywhere. A line written
in part and then followed by another makes one line that cannot be read: both are lost to the
reader, the second's count with them.

Of each part of a failure text (pytest's own text, and each captured section) at most PART_KEEP
characters of its head and as many of its tail are written, so one very large capture is never
joined or written whole. The fixture caps each case's text again, lower.
"""

import json
import os

PART_KEEP = 8_000
lost = 0


def kept(text):
    """The text whole if it is short; otherwise its head and tail around a count."""
    if len(text) <= 2 * PART_KEEP:
        return text
    return (
        text[:PART_KEEP]
        + f"\n[... {len(text) - 2 * PART_KEEP} characters left out by the hook ...]\n"
        + text[-PART_KEEP:]
    )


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
                    kept(report.longreprtext),
                    *(f"--- {title} ---\n{kept(body)}" for title, body in report.sections),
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
