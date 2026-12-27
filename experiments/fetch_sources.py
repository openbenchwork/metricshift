#!/usr/bin/env python3
"""Download and verify pinned public sources and the promtool binary."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / ".runtime"
SOURCES = RUNTIME / "sources"
BIN = RUNTIME / "bin"
LOCK = ROOT / "sources.lock.json"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, dest: Path, expected_sha: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and sha256_file(dest) == expected_sha:
        return
    tmp = dest.with_suffix(dest.suffix + ".part")
    last_error: Exception | None = None
    for attempt in range(6):
        req = urllib.request.Request(url, headers={"User-Agent": "metricshift-fetch/0.1"})
        digest = hashlib.sha256()
        try:
            with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as fh:
                while True:
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    fh.write(chunk)
                    digest.update(chunk)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_error = exc
            tmp.unlink(missing_ok=True)
            if attempt == 5:
                break
            time.sleep(min(2**attempt, 16))
            continue
        got = digest.hexdigest()
        if got != expected_sha:
            tmp.unlink(missing_ok=True)
            raise SystemExit(f"sha256 mismatch for {url}: expected {expected_sha}, got {got}")
        tmp.replace(dest)
        return
    raise SystemExit(f"download failed for {url}: {last_error}")


def fetch(verbose: bool = True) -> dict:
    SOURCES.mkdir(parents=True, exist_ok=True)
    BIN.mkdir(parents=True, exist_ok=True)
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    for entry in lock["files"]:
        dest = SOURCES / entry["id"]
        _download(entry["url"], dest, entry["sha256"])
        if sha256_file(dest) != entry["sha256"]:
            raise SystemExit(f"hash verification failed for {entry['id']}")
    prom = lock["promtool"]
    tarball = RUNTIME / prom["asset"]
    _download(prom["url"], tarball, prom["sha256"])
    promtool = BIN / "promtool"
    if not promtool.exists() or promtool.stat().st_mtime < tarball.stat().st_mtime:
        with tempfile.TemporaryDirectory(dir=RUNTIME) as tmpdir:
            with tarfile.open(tarball, "r:gz") as tf:
                member = tf.getmember(prom["member"])
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise SystemExit("promtool member missing from tarball")
                out = Path(tmpdir) / "promtool"
                with open(out, "wb") as fh:
                    shutil.copyfileobj(extracted, fh)
                os.chmod(out, 0o755)
                shutil.move(str(out), promtool)
        os.chmod(promtool, 0o755)
    if verbose:
        print(
            f"verified {len(lock['files'])} pinned source files and promtool {prom['version']} "
            f"({promtool})"
        )
    return lock


def main() -> int:
    fetch(verbose=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
