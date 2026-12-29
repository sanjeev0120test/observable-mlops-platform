"""Decide whether uv.lock can take a patched Pillow release.

Pillow 13.1.0 is the first release that fixes GHSA-rr9w-vmjp-9cg9. Until PyPI
publishes that version, this script reports a wait and exits 0. When a patched
release exists and the lockfile is still older, it exits 10 so the scheduled
workflow can refresh the lock and open a pull request.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "uv.lock"
PATCHED = (13, 1, 0)
LOCK_PILLOW = re.compile(
    r'^\[\[package\]\]\nname = "pillow"\nversion = "([^"]+)"',
    re.MULTILINE,
)


def parse_version(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in value.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    if not parts:
        raise ValueError(f"unparseable version: {value}")
    return tuple(parts)


def lock_pillow_version(text: str) -> str:
    match = LOCK_PILLOW.search(text)
    if not match:
        raise ValueError("uv.lock has no pillow package")
    return match.group(1)


def pypi_latest() -> str:
    request = urllib.request.Request(
        "https://pypi.org/pypi/pillow/json",
        headers={"User-Agent": "observable-mlops-platform-pillow-patch"},
    )
    with urllib.request.urlopen(request, timeout=30) as resp:
        payload = json.load(resp)
    return str(payload["info"]["version"])


def decision(locked: str, latest: str) -> str:
    locked_v = parse_version(locked)
    latest_v = parse_version(latest)
    if locked_v >= PATCHED:
        return "already-patched"
    if latest_v < PATCHED:
        return "waiting"
    return "bump"


def main() -> int:
    locked = lock_pillow_version(LOCK.read_text(encoding="utf-8"))
    latest = os.environ.get("PILLOW_LATEST") or pypi_latest()
    status = decision(locked, latest)
    print(f"pillow lock={locked} pypi={latest} status={status}")
    return 10 if status == "bump" else 0


if __name__ == "__main__":
    sys.exit(main())
