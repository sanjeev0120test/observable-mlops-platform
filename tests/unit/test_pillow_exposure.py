"""Pillow GHSA-rr9w-vmjp-9cg9 stays unreachable from first-party code."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
SCAN_ROOTS = (
    ROOT / "services",
    ROOT / "scripts",
    ROOT / "tests",
    ROOT / "mlops",
    ROOT / "aiops",
    ROOT / "governance",
    ROOT / ".github",
)
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "docs"}
SKIP_FILES = {Path(__file__).resolve()}
FIRST_PARTY_SUFFIXES = {".py", ".yml", ".yaml"}
PIL_IMPORT = re.compile(r"^\s*(from PIL\b|import PIL\b)", re.MULTILINE)
MATPLOTLIB_IMPORT = re.compile(r"^\s*(from matplotlib\b|import matplotlib\b)", re.MULTILINE)
IMAGE_MATH = re.compile(r"\bImageMath\b")


def _load_bump_module():
    path = ROOT / "scripts" / "bump_pillow_if_patched.py"
    spec = importlib.util.spec_from_file_location("bump_pillow_if_patched", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _first_party_files() -> list[Path]:
    files: list[Path] = []
    for root in SCAN_ROOTS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in FIRST_PARTY_SUFFIXES:
                continue
            if path.resolve() in SKIP_FILES:
                continue
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            files.append(path)
    return files


def test_first_party_code_does_not_import_pillow_or_matplotlib():
    hits: list[str] = []
    for path in _first_party_files():
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        if PIL_IMPORT.search(text) or MATPLOTLIB_IMPORT.search(text) or IMAGE_MATH.search(text):
            hits.append(rel)
    assert not hits, f"first-party Pillow/matplotlib/ImageMath use: {hits}"


def test_lockfile_records_transitive_pillow():
    bump = _load_bump_module()
    version = bump.lock_pillow_version((ROOT / "uv.lock").read_text(encoding="utf-8"))
    parsed = bump.parse_version(version)
    assert parsed == (13, 0, 0) or parsed >= bump.PATCHED


def test_pillow_bump_waits_until_pypi_publishes_the_patch():
    bump = _load_bump_module()
    assert bump.decision("13.0.0", "13.0.0") == "waiting"
    assert bump.decision("13.0.0", "13.1.0") == "bump"
    assert bump.decision("13.1.0", "13.1.0") == "already-patched"


def test_security_policy_documents_the_pillow_wait_and_daily_bump():
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "GHSA-rr9w-vmjp-9cg9" in text
    assert "pillow-patch.yml" in text
    assert "13.1.0" in text


def test_pillow_patch_workflow_starts_required_ci_after_opening_a_pr():
    text = (ROOT / ".github/workflows/pillow-patch.yml").read_text(encoding="utf-8")
    assert "persist-credentials: false" in text
    assert "enable-cache: false" in text
    assert "gh workflow run ci.yml" in text
    assert "gh workflow run auto-merge.yml" in text
    # Dispatched checks do not satisfy the ruleset; the result is copied to a commit status.
    assert "statuses: write" in text
    assert "--exit-status" in text
    assert "context=ci-ok" in text
