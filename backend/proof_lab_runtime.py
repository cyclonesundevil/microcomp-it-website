"""Provision the pinned, official Lean distribution on the Linux web service."""

import hashlib
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import subprocess
import tarfile
import tempfile


LEAN_RELEASE = "lean-4.19.0-linux"
LEAN_ARCHIVE = f"{LEAN_RELEASE}.tar.zst"
LEAN_URL = f"https://github.com/leanprover/lean4/releases/download/v4.19.0/{LEAN_ARCHIVE}"
LEAN_SHA256 = "6fe3ce97a58f44e2b3567d455b994eacec5bfe9ae7774f2a573444480ba813fe"
LEAN_ARCHIVE_BYTES = 343842845
RUNTIME_ROOT = Path(tempfile.gettempdir()) / "microcomp-proof-lab"
RUNTIME_LEAN = RUNTIME_ROOT / LEAN_RELEASE / "bin" / "lean"


def needs_provisioning():
    return (
        os.getenv("RENDER") == "true"
        and platform.system() == "Linux"
        and platform.machine() == "x86_64"
        and not os.getenv("PROOF_LAB_LEAN")
        and not shutil.which("lean")
    )


def lean_command():
    if configured := os.getenv("PROOF_LAB_LEAN"):
        return configured
    if needs_provisioning():
        if RUNTIME_LEAN.is_file():
            return str(RUNTIME_LEAN)
        raise FileNotFoundError("The Lean runtime is being provisioned")
    return "lean"


def _download_archive(destination):
    import requests

    digest = hashlib.sha256()
    received = 0
    with requests.get(LEAN_URL, stream=True, timeout=(10, 30)) as response:
        response.raise_for_status()
        with destination.open("wb") as output:
            for block in response.iter_content(1024 * 1024):
                received += len(block)
                if received > LEAN_ARCHIVE_BYTES:
                    raise RuntimeError("Unexpected Lean download size")
                output.write(block)
                digest.update(block)
    if received != LEAN_ARCHIVE_BYTES or digest.hexdigest() != LEAN_SHA256:
        raise RuntimeError("Lean archive failed integrity verification")


def _checker_files(archive):
    for member in archive:
        parts = PurePosixPath(member.name).parts
        if not parts or parts[0] != LEAN_RELEASE:
            continue
        relative = parts[1:]
        if relative == ("bin", "lean") or (
            relative[:1] == ("lib",)
            and (member.name.endswith(".olean") or ".so" in parts[-1])
        ):
            yield member


def _extract_archive(archive_path, destination):
    import zstandard

    with archive_path.open("rb") as compressed:
        with zstandard.ZstdDecompressor().stream_reader(compressed) as stream:
            with tarfile.open(fileobj=stream, mode="r|") as archive:
                archive.extractall(destination, members=_checker_files(archive), filter="data")


def provision_runtime():
    # Separate server workers share the instance filesystem.
    import fcntl

    RUNTIME_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (RUNTIME_ROOT / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if RUNTIME_LEAN.is_file():
            return
        with tempfile.TemporaryDirectory(dir=RUNTIME_ROOT) as staging:
            workspace = Path(staging)
            archive = workspace / LEAN_ARCHIVE
            _download_archive(archive)
            _extract_archive(archive, workspace)
            smoke = workspace / "Smoke.lean"
            smoke.write_text("import Std\nexample : 1 + 1 = 2 := by decide\n", encoding="utf-8")
            subprocess.run(
                [str(workspace / LEAN_RELEASE / "bin" / "lean"), str(smoke)],
                capture_output=True, timeout=25, check=True, cwd=workspace,
            )
            (workspace / LEAN_RELEASE).rename(RUNTIME_LEAN.parent.parent)
