import base64
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import lz4.frame
import pytest

ROOT = Path(__file__).resolve().parents[2]


def generator():
    spec = importlib.util.spec_from_file_location(
        "generator", ROOT / "scripts/check_generated_contracts.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def artifact(payload):
    fingerprint = b"synthetic"
    version = (43).to_bytes(4, "little")
    header = (
        len(fingerprint).to_bytes(4, "little")
        + fingerprint
        + b"\0"
        + len(payload).to_bytes(8, "little")
    )
    header += hashlib.sha256(version + header + payload).digest()
    return b"BAMLART\0" + version + len(header).to_bytes(8, "little") + header + payload


def test_normalization_checks_hash_and_only_declared_paths():
    module = generator()
    path = b"baml_src/jev.baml"
    prefix = len(path).to_bytes(4, "little")
    linux = artifact(prefix + path + b"instruction")
    windows = artifact(prefix + path.replace(b"/", b"\\") + b"instruction")
    assert module.normalize_artifact(linux, [path.decode()]) == module.normalize_artifact(
        windows, [path.decode()]
    )
    assert module.normalize_artifact(linux, []) != module.normalize_artifact(windows, [])
    changed = artifact(prefix + path + b"different instruction")
    assert module.normalize_artifact(linux, [path.decode()]) != module.normalize_artifact(
        changed, [path.decode()]
    )
    with pytest.raises(ValueError, match="checksum mismatch"):
        module.normalize_artifact(linux[:-1] + b"X", [path.decode()])
    with pytest.raises(ValueError, match="unsupported"):
        module.normalize_artifact(b"corrupted" + linux[9:], [path.decode()])


def test_unit_hash_translation_requires_the_entire_reviewed_windows_payload(monkeypatch):
    module = generator()
    name = "baml_src/jev.baml"
    prefix = len(name).to_bytes(4, "little")
    portable = prefix + name.encode()
    native = prefix + name.replace("/", "\\").encode()
    reviewed = portable + module.WINDOWS_UNIT + b"instruction"
    monkeypatch.setattr(module, "WINDOWS_PAYLOAD_SHA256", hashlib.sha256(reviewed).hexdigest())

    def normalized(payload):
        return module.normalize_artifact(artifact(payload), [name])

    expected = artifact(portable + module.PORTABLE_UNIT + b"instruction")
    assert normalized(native + module.WINDOWS_UNIT + b"instruction") == expected
    # A different instruction, a different unit or POSIX input cannot use the exception.
    changed = portable + module.WINDOWS_UNIT + b"changed"
    assert normalized(native + module.WINDOWS_UNIT + b"changed") == artifact(changed)
    assert normalized(native + bytes(32) + b"instruction") != expected
    assert normalized(reviewed) == artifact(reviewed)


def test_windows_template_line_endings_are_normalized_after_hash_validation(tmp_path, monkeypatch):
    module = generator()
    monkeypatch.setattr(module, "disable_recording", lambda source: source)
    source = b"# generated\nclass Example:\r\n    text = 'a\\r\\nb'\r\n"
    template = tmp_path / "_invocation_types.py"
    template.write_bytes(source)
    (tmp_path / "_inlinedbaml.py").write_bytes(b"")
    manifest = tmp_path / ".baml-generator-output.json"
    files = [
        {"relative_path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        for path in (template, tmp_path / "_inlinedbaml.py")
    ]
    manifest.write_text(json.dumps({"files": files}))
    template.write_bytes(source.replace(b"\r\n", b"\n"))
    with pytest.raises(ValueError, match="manifest checksum mismatch"):
        module.prepare_sdk(tmp_path)
    template.write_bytes(source)
    module.prepare_sdk(tmp_path)
    assert template.read_bytes() == source.replace(b"\r\n", b"\n")
    assert (
        json.loads(manifest.read_bytes())["files"][0]["sha256"]
        == hashlib.sha256(template.read_bytes()).hexdigest()
    )


def test_obsolete_schema_fails_closed(tmp_path):
    for name in ("baml.toml", "scripts/check_generated_contracts.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, tmp_path / name)
    for name in ("baml_src", "src/baml_sdk", "schemas"):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "schemas/Retired.json").write_text("{}\n")
    result = subprocess.run(
        [sys.executable, "scripts/check_generated_contracts.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "obsolete schema files" in result.stderr


def test_nested_source_filename_normalization_preserves_authored_text():
    module = generator()
    path = "ns_typesafe_patch/ns_internal/jev.baml"

    def outputs(filename, content):
        encoded = base64.b64encode(lz4.frame.compress(artifact(b"program")))
        result = {
            Path("_inlinedbaml.py"): f"BYTECODE: bytes = {encoded!r}".encode(),
            Path("_baml_sources.py"): f"FILES: dict[str, str] = { {filename: content}!r}".encode(),
        }
        result[Path(".baml-generator-output.json")] = json.dumps(
            {
                "schema_version": 2,
                "files": [
                    {"relative_path": name.as_posix(), "sha256": hashlib.sha256(value).hexdigest()}
                    for name, value in result.items()
                ],
            }
        ).encode()
        return result

    linux = outputs(path, r"Preserve instruction C:\workspace")
    windows = outputs(path.replace("/", "\\"), r"Preserve instruction C:\workspace")
    assert module.normalized_outputs(linux) == module.normalized_outputs(windows)
    changed = outputs(path.replace("/", "\\"), "Changed instruction")
    assert module.normalized_outputs(linux) != module.normalized_outputs(changed)


def test_wrong_compiler_fails_closed(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "generator", ROOT / "scripts/check_generated_contracts.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, stdout="baml-cli 0.0.0"),
    )
    with pytest.raises(ValueError, match="compiler version mismatch"):
        module.generate()


def test_embedded_policy_disables_recording_without_an_environment_override():
    import tomllib

    from baml_sdk import _inlinedbaml

    config = tomllib.loads(_inlinedbaml.EMBEDDED_BAML_TOML)
    assert config["bridge"]["env_var_names"]["BAML_TELEMETRY"] == "JEVDRILL_BAML_TELEMETRY"
    policy = config["__baml_codegen"]["telemetry"]
    assert policy["recording_level"] == "off"
    assert "recording_level_envvar" not in policy
    assert policy["omit_http_bodies"] and policy["omit_source"]


def test_generation_rejects_a_changed_recording_policy():
    from baml_sdk import _inlinedbaml

    # A new compiler that omits the expected binding must be reviewed before import.
    source = f"EMBEDDED_BAML_TOML: str = {_inlinedbaml.EMBEDDED_BAML_TOML!r}"
    with pytest.raises(ValueError, match="unexpected BAML telemetry policy"):
        generator().disable_recording(source)
