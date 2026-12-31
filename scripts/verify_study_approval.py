"""Check the form of an owner's approval of a Jev-only study, and the owner's signature.

This script approves nothing, holds no approval and no key, and sends nothing. A signature shows
that the holder of the approval's key vouched for exact bytes. It does not show that they are true.
"""

import base64
import hashlib
import re
import struct
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from jevdrill.integrations.development import judgment_reservation

# A signature the owner's key made for another purpose does not count for a study.
SIGNATURE_PURPOSE = "jevdrill-study-v1"
_KEY_TYPE = b"ssh-ed25519"

FIELDS = {
    "schema_version",
    "kind",
    "study_id",
    "authorization_revision",
    "source_digest",
    "protocol_digest",
    "starts_at",
    "expires_at",
    "judgment",
    "candidates",
    "pass_marks",
    "owner_public_key",
}
JUDGMENT = {
    "model",
    "context_tokens",
    "input_rate",
    "output_rate",
    "rate_revision",
    "max_calls",
    "spend_microusd",
}
CANDIDATES = {"rate_revision", "context_tokens", "output_tokens", "fixed_default", "cheapest"}
CANDIDATE = {"model", "input_rate", "output_rate", "completion_time_ms"}
PASS_MARKS = {"minimum_accepted_tasks", "maximum_unneeded_tasks"}
# What the owner decided on 2026-12-29. An approval may be stricter and not looser.
JEV_VERSION = "jev-1.16.0"
MOST_CALLS = 768  # also the judge's own ceiling
MOST_MICROUSD = 3_000_000
LEAST_ACCEPTED = 10
MOST_UNNEEDED = 1
LOOSER = "a limit or mark is looser than the owner's of 2026-12-29"


def _string(value):
    return struct.pack(">I", len(value)) + value


def _public_key(line):
    """The key's bytes and its wire form, from one line of an OpenSSH public key file."""
    parts = line.split() if isinstance(line, str) else []
    if len(parts) < 2 or parts[0].encode() != _KEY_TYPE or len(line.splitlines()) != 1:
        raise ValueError("not one ssh-ed25519 public key line")
    wire = base64.b64decode(parts[1], validate=True)
    key = wire[-32:]
    if wire != _string(_KEY_TYPE) + _string(key):
        raise ValueError("not an ssh-ed25519 public key")
    return key, wire


def fingerprint(line):
    """The key's fingerprint, as `ssh-keygen -lf` prints it."""
    digest = hashlib.sha256(_public_key(line)[1]).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def signature_errors(public_key, content, signature):
    """Check what `ssh-keygen -Y sign -n jevdrill-study-v1` wrote for exactly these bytes."""
    try:
        key, wire = _public_key(public_key)
        lines = signature.strip().splitlines()
        if (
            lines[0] != "-----BEGIN SSH SIGNATURE-----"
            or lines[-1] != "-----END SSH SIGNATURE-----"
        ):
            raise ValueError("not an SSH signature")
        raw = base64.b64decode("".join(lines[1:-1]), validate=True)
    except AttributeError, IndexError, ValueError:
        return ["the owner's signature or key cannot be read"]
    purpose = _string(SIGNATURE_PURPOSE.encode())
    for name in ("sha512", "sha256"):
        # The whole signature file but its last 64 bytes follows from the key, the purpose and the
        # hash: any difference is another key, another purpose or another form.
        head = purpose + _string(b"") + _string(name.encode())
        expected = b"SSHSIG" + struct.pack(">I", 1) + _string(wire) + head
        expected += struct.pack(">I", 4 + len(_KEY_TYPE) + 4 + 64) + _string(_KEY_TYPE)
        expected += struct.pack(">I", 64)
        if raw[:-64] == expected:
            signed = b"SSHSIG" + head + _string(hashlib.new(name, content).digest())
            try:
                Ed25519PublicKey.from_public_bytes(key).verify(raw[-64:], signed)
            except InvalidSignature:
                return ["the owner's signature is not for these bytes"]
            return []
    return ["the signature is of another key, purpose or form than the approval's"]


def _rate(value):
    """A price in USD for one million tokens, written as a string; None if it is not one."""
    try:
        rate = Decimal(value) if isinstance(value, str) else None
    except InvalidOperation:
        return None
    return rate if rate is not None and rate.is_finite() and 0 <= rate <= 10_000 else None


def _count(value, lowest=1):
    return type(value) is int and lowest <= value <= 2**53 - 1


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _time(value):
    try:
        moment = datetime.fromisoformat(value)
    except TypeError, ValueError:
        return None
    return moment if moment.utcoffset() == timedelta(0) else None


def approval_errors(approval):
    """Name each part of an approval that is missing, unknown or unusable.

    Of the values it judges only those that the owner's decision of 2026-12-29 limits.
    """
    if not isinstance(approval, dict) or set(approval) != FIELDS:
        return ["the approval does not have exactly its fields"]
    errors = []
    if approval["schema_version"] != 1 or approval["kind"] != "jev_only_study":
        errors.append("the approval is not of a Jev-only study")
    if not isinstance(approval["study_id"], str) or not re.fullmatch(
        "[a-z0-9][a-z0-9-]{0,63}", approval["study_id"]
    ):
        errors.append("invalid study id")
    if not _text(approval["authorization_revision"]) or any(
        not isinstance(approval[key], str) or not re.fullmatch("[0-9a-f]{64}", approval[key])
        for key in ("source_digest", "protocol_digest")
    ):
        errors.append("invalid approval revision or digest")
    start, end = _time(approval["starts_at"]), _time(approval["expires_at"])
    if start is None or end is None or not start < end:
        errors.append("invalid start or end: both in UTC, the start first")
    judgment = approval["judgment"]
    if (
        not isinstance(judgment, dict)
        or set(judgment) != JUDGMENT
        or not _text(judgment["model"])
        or not _text(judgment["rate_revision"])
        or not all(_count(judgment[key]) for key in ("context_tokens", "max_calls"))
        or not _count(judgment["spend_microusd"])
        or not _rate(judgment["input_rate"])
    ):
        errors.append("invalid Jev model, rate or limit")
    elif judgment["model"] != JEV_VERSION:
        errors.append(f"the approval names another version of Jev than the owner's {JEV_VERSION}")
    elif judgment["max_calls"] > MOST_CALLS or judgment["spend_microusd"] > MOST_MICROUSD:
        errors.append(LOOSER)
    elif _rate(judgment["output_rate"]) != 0:
        # Nothing limits the length of a Jev answer: only a free one has a highest price.
        errors.append("Jev's output must be free: its price has no upper bound")
    elif (
        judgment["max_calls"]
        * judgment_reservation(judgment["context_tokens"], judgment["input_rate"])
        > judgment["spend_microusd"]
    ):
        errors.append("the money limit does not cover the approved number of Jev calls")
    candidates = approval["candidates"]
    if (
        not isinstance(candidates, dict)
        or set(candidates) != CANDIDATES
        or not _text(candidates["rate_revision"])
        or not all(_count(candidates[key]) for key in ("context_tokens", "output_tokens"))
        or any(
            not isinstance(row, dict)
            or set(row) != CANDIDATE
            or not _text(row["model"])
            or not _count(row["completion_time_ms"])
            or any(_rate(row[key]) is None for key in ("input_rate", "output_rate"))
            for row in (candidates["fixed_default"], candidates["cheapest"])
        )
    ):
        errors.append("invalid description of the two models that routing chooses between")
    elif candidates["fixed_default"]["model"] == candidates["cheapest"]["model"] or any(
        _rate(candidates["cheapest"][key]) > _rate(candidates["fixed_default"][key])
        for key in ("input_rate", "output_rate")
    ):
        errors.append("the cheapest model must be another one, at no higher price")
    marks = approval["pass_marks"]
    if (
        not isinstance(marks, dict)
        or set(marks) != PASS_MARKS
        or not all(_count(value, 0) for value in marks.values())
    ):
        errors.append("invalid pass marks")
    elif (
        marks["minimum_accepted_tasks"] < LEAST_ACCEPTED
        or marks["maximum_unneeded_tasks"] > MOST_UNNEEDED
    ):
        errors.append(LOOSER)
    try:
        _public_key(approval["owner_public_key"])
    except ValueError:
        errors.append("invalid owner's public key: one ssh-ed25519 line is needed")
    return errors
