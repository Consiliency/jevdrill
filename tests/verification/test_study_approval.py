"""The form of an owner's approval of a Jev-only study, and the check of the owner's signature.

Every key here is a throwaway. KEY, SIGNATURE and OTHER_PURPOSE were written once by OpenSSH 10.2
(`ssh-keygen -t ed25519`, `ssh-keygen -Y sign`); that private key was deleted at once.
"""

import base64
import copy
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SPEC = importlib.util.spec_from_file_location(
    "study_approval_checks", ROOT / "scripts/verify_study_approval.py"
)
approvals = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(approvals)

CONTENT = b"synthetic record\n"
KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEJUa0xvSKATIKDbRIhTE87cTKjEVX/UsVTbC3EBdcVa "
    "throwaway-test-key"
)
SIGNATURE = """-----BEGIN SSH SIGNATURE-----
U1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAgQlRrTG9IoBMgoNtEiFMTztxMqM
RVf9SxVNsLcQF1xVoAAAARamV2ZHJpbGwtc3R1ZHktdjEAAAAAAAAABnNoYTUxMgAAAFMA
AAALc3NoLWVkMjU1MTkAAABAIZnifoaR1uZLFzrUQW3hXKGNTwNzbTbIbrbJ8vyvrytqEt
wmcQswtVrJLD3GTr2AmHv8BHpF8KzgeSX9Y97CBg==
-----END SSH SIGNATURE-----
"""
OTHER_PURPOSE = """-----BEGIN SSH SIGNATURE-----
U1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAgQlRrTG9IoBMgoNtEiFMTztxMqM
RVf9SxVNsLcQF1xVoAAAADZ2l0AAAAAAAAAAZzaGE1MTIAAABTAAAAC3NzaC1lZDI1NTE5
AAAAQIUBJX/rwJvXxe09Q4w3+LO1EpXnQF/3y5wT1ou5FKprtHvFqf4s18d83DhNLJwTPZ
ReqS8jZtc1mur+GOpEUgo=
-----END SSH SIGNATURE-----
"""
# Another valid ssh-ed25519 public key: the base point of the curve. No signature here is of it.
OTHER_KEY = (
    "ssh-ed25519 "
    + base64.b64encode(
        b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes.fromhex("58" + "66" * 31)
    ).decode()
)
WRONG_BYTES = "the owner's signature is not for these bytes"
WRONG_FORM = "the signature is of another key, purpose or form than the approval's"
UNREADABLE = "the owner's signature or key cannot be read"


def synthetic_approval():
    return {
        "schema_version": 1,
        "kind": "jev_only_study",
        "study_id": "synthetic-loopback-only",
        "authorization_revision": "synthetic-loopback-only",
        "source_digest": "0" * 64,
        "protocol_digest": "1" * 64,
        "starts_at": "2027-01-01T00:00:00Z",
        "expires_at": "2027-01-02T00:00:00Z",
        "judgment": {
            "model": "jev-1.16.0",
            "context_tokens": 1000,
            "input_rate": "0.5",
            "output_rate": "0",
            "rate_revision": "synthetic-rates",
            "max_calls": 768,
            "spend_microusd": 768 * 500,
        },
        "candidates": {
            "rate_revision": "synthetic-rates",
            "context_tokens": 100000,
            "output_tokens": 4096,
            "fixed_default": {
                "model": "synthetic-default",
                "input_rate": "1.00",
                "output_rate": "5.00",
                "completion_time_ms": 10000,
            },
            "cheapest": {
                "model": "synthetic-cheapest",
                "input_rate": "0.10",
                "output_rate": "0.50",
                "completion_time_ms": 30000,
            },
        },
        "pass_marks": {"minimum_accepted_tasks": 10, "maximum_unneeded_tasks": 1},
        "owner_public_key": KEY,
    }


def test_a_real_ssh_keygen_signature_passes():
    assert approvals.signature_errors(KEY, CONTENT, SIGNATURE) == []
    # The comment after the key, and the line endings of the signature file, carry nothing.
    bare = " ".join(KEY.split()[:2])
    assert approvals.signature_errors(bare, CONTENT, SIGNATURE.replace("\n", "\r\n")) == []
    # What `ssh-keygen -lf` printed for this key.
    assert approvals.fingerprint(KEY) == "SHA256:ZFDOqeQZkIXDtueQpnS2aHsyBQtc17/91SUWibEQKVA"


def flipped():
    lines = SIGNATURE.splitlines()
    raw = bytearray(base64.b64decode("".join(lines[1:-1])))
    raw[-1] ^= 1
    return "\n".join([lines[0], base64.b64encode(raw).decode(), lines[-1]])


@pytest.mark.parametrize(
    "key,content,signature,error",
    [
        (KEY, CONTENT + b" ", SIGNATURE, WRONG_BYTES),
        (KEY, CONTENT, flipped(), WRONG_BYTES),
        (KEY, CONTENT, OTHER_PURPOSE, WRONG_FORM),
        (OTHER_KEY, CONTENT, SIGNATURE, WRONG_FORM),
        (KEY, CONTENT, "", UNREADABLE),
        (KEY, CONTENT, None, UNREADABLE),
        (KEY, CONTENT, SIGNATURE.replace("BEGIN SSH", "BEGIN PGP"), UNREADABLE),
        (KEY, CONTENT, SIGNATURE.replace("U1NI", "!!!!"), UNREADABLE),
        (None, CONTENT, SIGNATURE, UNREADABLE),
        (KEY.replace("ssh-ed25519 ", "ssh-rsa "), CONTENT, SIGNATURE, UNREADABLE),
        (KEY + "\n" + KEY, CONTENT, SIGNATURE, UNREADABLE),
    ],
)
def test_any_other_key_content_purpose_or_form_is_refused(key, content, signature, error):
    assert approvals.signature_errors(key, content, signature) == [error]


def test_a_complete_approval_is_well_formed():
    approval = synthetic_approval()
    assert approvals.approval_errors(approval) == []
    # Exactly the owner's limits and marks, and stricter ones.
    approval["judgment"].update(max_calls=768, spend_microusd=3_000_000)
    assert approvals.approval_errors(approval) == []
    approval["judgment"]["max_calls"] = 767
    approval["pass_marks"] = {"minimum_accepted_tasks": 11, "maximum_unneeded_tasks": 0}
    assert approvals.approval_errors(approval) == []


FIELDS = "the approval does not have exactly its fields"
JUDGMENT = "invalid Jev model, rate or limit"
FREE = "Jev's output must be free: its price has no upper bound"
FUNDS = "the money limit does not cover the approved number of Jev calls"
CANDIDATES = "invalid description of the two models that routing chooses between"
CHEAPEST = "the cheapest model must be another one, at no higher price"
MARKS = "invalid pass marks"
LOOSER = "a limit or mark is looser than the owner's of 2026-12-29"
VERSION = "the approval names another version of Jev than the owner's jev-1.16.0"
TIMES = "invalid start or end: both in UTC, the start first"
REVISION = "invalid approval revision or digest"
STUDY = "invalid study id"


@pytest.mark.parametrize(
    "path,value,error",
    [
        (("surprise",), 1, FIELDS),
        (("kind",), "full_study", "the approval is not of a Jev-only study"),
        (("study_id",), "../elsewhere", STUDY),
        (("study_id",), "", STUDY),
        (("source_digest",), "0" * 63, REVISION),
        (("protocol_digest",), None, REVISION),
        (("authorization_revision",), " ", REVISION),
        (("starts_at",), "2027-01-02T00:00:00Z", TIMES),
        (("starts_at",), "2027-01-01T00:00:00", TIMES),
        (("expires_at",), "2027-01-02T00:00:00+02:00", TIMES),
        (("expires_at",), None, TIMES),
        (("judgment", "model"), "", JUDGMENT),
        (("judgment", "model"), "jev-1.13.0", VERSION),
        (("judgment", "model"), "jev-1.16.1", VERSION),
        (("judgment", "model"), "jev-latest", VERSION),
        (("judgment", "model"), " jev-1.16.0", VERSION),
        (("judgment", "context_tokens"), 1000.0, JUDGMENT),
        (("judgment", "context_tokens"), True, JUDGMENT),
        (("judgment", "max_calls"), 769, LOOSER),
        (("judgment", "spend_microusd"), 3_000_001, LOOSER),
        (("judgment", "input_rate"), 0.5, JUDGMENT),
        (("judgment", "input_rate"), "0", JUDGMENT),
        (("judgment", "input_rate"), "NaN", JUDGMENT),
        (("judgment", "input_rate"), "-1", JUDGMENT),
        (("judgment", "output_rate"), "0.01", FREE),
        (("judgment", "output_rate"), None, FREE),
        (("judgment", "spend_microusd"), 768 * 500 - 1, FUNDS),
        (("candidates", "fixed_default"), None, CANDIDATES),
        (("candidates", "cheapest", "model"), None, CANDIDATES),
        (("candidates", "cheapest", "model"), "synthetic-default", CHEAPEST),
        (("candidates", "cheapest", "input_rate"), "1.01", CHEAPEST),
        (("candidates", "cheapest", "completion_time_ms"), 0, CANDIDATES),
        (("pass_marks", "minimum_accepted_tasks"), None, MARKS),
        (("pass_marks", "minimum_accepted_tasks"), 9, LOOSER),
        (("pass_marks", "maximum_unneeded_tasks"), 2, LOOSER),
        (("pass_marks", "maximum_unneeded_tasks"), -1, MARKS),
        (
            ("owner_public_key",),
            "ssh-ed25519 AAAA",
            "invalid owner's public key: one ssh-ed25519 line is needed",
        ),
    ],
)
def test_each_unusable_part_of_an_approval_is_named(path, value, error):
    approval = copy.deepcopy(synthetic_approval())
    target = approval
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert approvals.approval_errors(approval) == [error]


@pytest.mark.parametrize("value", [None, [], "text", {}])
def test_a_value_that_is_no_approval_is_refused_and_does_not_raise(value):
    assert approvals.approval_errors(value) == [FIELDS]


def test_the_script_holds_no_approval_no_key_and_no_command():
    text = (ROOT / "scripts/verify_study_approval.py").read_text(encoding="utf-8")
    assert "AAAAC3NzaC1lZDI1NTE5" not in text and "PRIVATE KEY" not in text
    assert not hasattr(approvals, "main")
