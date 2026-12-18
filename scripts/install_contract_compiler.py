"""Install the pinned compiler, comparing its archive with the sha256 pinned here."""
import argparse
import hashlib
import http.client
import json
import os
import platform
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

BASE = "https://github.com/boundaryml/baml/releases/download/baml-language-0.28.0/"
# Release asset digests matched against upstream .sha256 files on 2026-12-18.
PINS = {
    "baml-language-0.28.0-aarch64-apple-darwin.tar.gz": "7c8a4a8ab53149b9257b17d3121e1630c0b79275f7b2c72aaf6a68c0855fc51c",
    "baml-language-0.28.0-x86_64-pc-windows-msvc.zip": "fdaf42289778f210f02f8fdb8ee332988673a674d19ab97dc5cc8671d81ecc55",
    "baml-language-0.28.0-x86_64-unknown-linux-gnu.tar.gz": "3b58db25b97db7f7061d99015dbe359116225dcb08eecc54440fa7205534d99e",
}
WAITS = (5, 20)  # Seconds before the second and the third try.


def download(url):
    for number, wait in enumerate((*WAITS, None), 1):
        try:
            # A new request each time, so a new redirect is issued. The whole body is read here,
            # so one shorter than announced is a refused try and never a checksum mismatch.
            with urllib.request.urlopen(url, timeout=60) as response:
                return response.read()
        except (OSError, http.client.HTTPException) as error:
            reason = " ".join(f"{type(error).__name__}: {error}".split())
            print(
                f"compiler download: try {number} of {len(WAITS) + 1} refused: {reason}",
                file=sys.stderr,
            )
            if wait is None:
                raise
        time.sleep(wait)


def install(directory):
    machine = {"AMD64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}[platform.machine()]
    target = {"Linux": "unknown-linux-gnu", "Darwin": "apple-darwin", "Windows": "pc-windows-msvc"}[platform.system()]
    suffix = "zip" if platform.system() == "Windows" else "tar.gz"
    name = f"baml-language-0.28.0-{machine}-{target}.{suffix}"
    if name not in PINS:
        raise ValueError(f"compiler archive has no pinned checksum: {name}")
    content = download(BASE + name)
    actual = hashlib.sha256(content).hexdigest()
    if actual != PINS[name]:
        raise ValueError(
            f"compiler archive checksum mismatch: {name}: pinned {PINS[name]}, downloaded {actual}"
        )
    directory.mkdir(parents=True, exist_ok=True)
    archive = directory / name
    archive.write_bytes(content)
    if suffix == "zip":
        with zipfile.ZipFile(archive) as file:
            file.extractall(directory)
    else:
        with tarfile.open(archive) as file:
            file.extractall(directory, filter="data")
    executables = list(directory.rglob("baml-cli.exe" if suffix == "zip" else "baml-cli"))
    if len(executables) != 1:
        raise ValueError("expected one compiler executable")
    result = {"path": str(executables[0].resolve()), "archive_sha256": actual, "version": "0.28.0"}
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a") as file:
            file.write(f"BAML_CLI={result['path']}\nJEVDRILL_PLATFORM={platform.system()}\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(install(args.directory)))
