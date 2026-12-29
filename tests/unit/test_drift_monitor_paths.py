"""Path allowlisting and input sanitization for the drift-monitor HTTP API."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

_REPO_ROOT = Path(__file__).parent.parent.parent
_MAIN_PATH = _REPO_ROOT / "services" / "drift-monitor" / "src" / "main.py"
_SRC = str(_REPO_ROOT / "services" / "drift-monitor" / "src")


def _load_drift_main(report_dir: Path, reference_path: Path):
    os.environ["REPORT_OUTPUT_DIR"] = str(report_dir)
    os.environ["REFERENCE_DATA_PATH"] = str(reference_path)
    os.environ.setdefault("OTEL_SDK_DISABLED", "true")
    if _SRC not in sys.path:
        sys.path.insert(0, _SRC)
    spec = importlib.util.spec_from_file_location("drift_monitor_main", _MAIN_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["drift_monitor_main"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def drift_env(tmp_path_factory):
    root = tmp_path_factory.mktemp("drift-monitor")
    data_dir = root / "allowlisted"
    data_dir.mkdir()
    reference = data_dir / "reference.parquet"
    current = data_dir / "current.parquet"
    frame = pd.DataFrame(
        {
            "cpu_usage_pct": [40.0, 42.0, 41.0, 43.0, 44.0],
            "mem_usage_pct": [50.0, 51.0, 52.0, 53.0, 54.0],
            "restart_count": [0.0, 1.0, 0.0, 0.0, 1.0],
        }
    )
    frame.to_parquet(reference, index=False)
    drifted = frame.copy()
    drifted["cpu_usage_pct"] = drifted["cpu_usage_pct"] + 20
    drifted.to_parquet(current, index=False)
    reports = root / "reports"
    reports.mkdir()
    module = _load_drift_main(reports, reference)
    return {
        "module": module,
        "root": root,
        "data_dir": data_dir,
        "reference": reference,
        "current": current,
        "reports": reports,
    }


@pytest.fixture
def drift_main(drift_env, monkeypatch):
    module = drift_env["module"]
    monkeypatch.setattr(module, "REFERENCE_DATA_PATH", str(drift_env["reference"]))
    monkeypatch.setattr(module, "REPORT_DIR", drift_env["reports"])
    module._reference_df = None
    return module


class TestPathAllowlisting:
    def test_reference_path_uses_demo_behavior(self, drift_main, drift_env):
        assert drift_main._resolve_current_dataset(str(drift_env["reference"])) is None

    def test_missing_allowlisted_path_uses_demo_behavior(self, drift_main, drift_env):
        missing = drift_env["data_dir"] / "does-not-exist.parquet"
        assert drift_main._resolve_current_dataset(str(missing)) is None

    def test_allowlisted_existing_file_is_accepted(self, drift_main, drift_env):
        resolved = drift_main._resolve_current_dataset(str(drift_env["current"]))
        assert resolved == drift_env["current"].resolve()

    def test_parent_escape_is_rejected(self, drift_main, drift_env):
        escaped = drift_env["data_dir"] / ".." / "outside.parquet"
        with pytest.raises(HTTPException) as exc:
            drift_main._resolve_current_dataset(str(escaped))
        assert exc.value.status_code == 400

    def test_absolute_path_outside_root_is_rejected(self, drift_main, tmp_path):
        outsider = tmp_path / "secret.parquet"
        outsider.write_bytes(b"not-a-dataset")
        with pytest.raises(HTTPException) as exc:
            drift_main._resolve_current_dataset(str(outsider.resolve()))
        assert exc.value.status_code == 400

    def test_repo_data_root_is_allowlisted(self, drift_main, monkeypatch):
        monkeypatch.chdir(_REPO_ROOT)
        candidate = Path("data") / "synthetic" / "pod_metrics.parquet"
        # Missing generated parquet still stays inside the repo data root.
        resolved = drift_main._resolve_current_dataset(str(candidate))
        expected = candidate.resolve()
        synthetic = (_REPO_ROOT / "data" / "synthetic" / candidate.name).resolve()
        assert resolved is None or resolved in {expected, synthetic}


class TestModelNameSanitization:
    @pytest.mark.parametrize("name", ["pod-failure-prediction", "model_1", "A.b-c"])
    def test_safe_names_accepted(self, drift_main, name):
        assert drift_main._require_safe_model_name(name) == name

    @pytest.mark.parametrize("name", ["../etc/passwd", "foo/bar", "foo bar", "", "modèle"])
    def test_unsafe_names_rejected(self, drift_main, name):
        with pytest.raises(HTTPException) as exc:
            drift_main._require_safe_model_name(name)
        assert exc.value.status_code == 400


class TestCheckDriftEndpoint:
    @pytest.fixture
    def client(self, drift_main):
        return TestClient(drift_main.app)

    def test_rejects_path_escape(self, client, drift_env):
        resp = client.post(
            "/api/v1/check-drift",
            json={
                "model_name": "pod-failure-prediction",
                "current_dataset": str(drift_env["root"] / "outside.parquet"),
            },
        )
        assert resp.status_code == 400

    def test_rejects_unsafe_model_name(self, client, drift_env):
        resp = client.post(
            "/api/v1/check-drift",
            json={
                "model_name": "../../tmp/pwn",
                "current_dataset": str(drift_env["reference"]),
            },
        )
        assert resp.status_code == 400

    def test_demo_when_current_is_reference(self, client, drift_env):
        resp = client.post(
            "/api/v1/check-drift",
            json={
                "model_name": "pod-failure-prediction",
                "current_dataset": str(drift_env["reference"]),
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["n_reference"] == 5
        assert body["n_current"] == 5

    def test_loads_allowlisted_current_dataset(self, client, drift_env):
        resp = client.post(
            "/api/v1/check-drift",
            json={
                "model_name": "pod-failure-prediction",
                "current_dataset": str(drift_env["current"]),
            },
        )
        assert resp.status_code == 200
        assert resp.json()["n_current"] == 5


class TestAirflowPasswordGate:
    def test_skips_when_password_unset(self, drift_main, monkeypatch):
        monkeypatch.delenv("AIRFLOW_PASSWORD", raising=False)
        monkeypatch.delenv("DRIFT_MONITOR_ALLOW_INSECURE_DEFAULTS", raising=False)
        assert drift_main._airflow_password() is None

    def test_lab_default_requires_explicit_flag(self, drift_main, monkeypatch):
        monkeypatch.delenv("AIRFLOW_PASSWORD", raising=False)
        monkeypatch.setenv("DRIFT_MONITOR_ALLOW_INSECURE_DEFAULTS", "1")
        assert drift_main._airflow_password() == "admin"

    def test_env_password_wins(self, drift_main, monkeypatch):
        monkeypatch.setenv("AIRFLOW_PASSWORD", "from-env")
        monkeypatch.delenv("DRIFT_MONITOR_ALLOW_INSECURE_DEFAULTS", raising=False)
        assert drift_main._airflow_password() == "from-env"
