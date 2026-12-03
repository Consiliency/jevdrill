"""Check the exposed development evaluator without claiming calibrated model quality."""

import json

from verify_discovery_calibration import ROOT, calibration_errors, offline, read_protocol

PENDING = "Q12/Q13 family-specific empirical calibration unresolved"
FAMILIES = {"implementation", "review", "documentation"}


def calibration_state(protocol):
    """The calibration values' state in the protocol, read from its own values.

    `values_set` means only that every value is present and well formed. It does not say that
    anyone approved or measured them.
    """
    calibration = protocol.get("calibration")
    if (
        not isinstance(calibration, dict)
        or set(calibration) != FAMILIES
        or not all(isinstance(settings, dict) for settings in calibration.values())
    ):
        # Every family must be there, each with its own settings, or nothing is set.
        return "invalid"
    errors = calibration_errors(protocol)
    if PENDING in errors:
        return "pending_Q12_Q13"
    return "invalid" if errors else "values_set"


def main():
    report = offline()
    state = calibration_state(read_protocol())
    result = {
        "schema_version": 1,
        "origin": "software_only_evaluator_diagnostic",
        "status": report["status"],
        "protocol_digest": report["protocol_digest"],
        "controls": report["controls"],
        "empirical_calibration": state,
        "promotion_authorized": False,
        "produced_if_gates": [],
    }
    output = ROOT / "evidence/EXPERIMENT/calibration-offline.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    return int(result["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
