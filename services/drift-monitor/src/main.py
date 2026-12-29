"""
UC1 — ML Drift Monitor service.
Wires the HTTP API to the real drift_engine.compute_drift() pipeline.
Computes KS statistic, PSI and a kernel-MMD permutation test.
Generates Evidently HTML reports and triggers Airflow retrain DAG on breach.

Endpoints:
  POST /api/v1/check-drift   — run full drift check against reference dataset
  GET  /api/v1/report        — latest HTML report path
  GET  /health
  GET  /metrics
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException
from prometheus_client import Counter, Gauge, generate_latest, CONTENT_TYPE_LATEST
from pydantic import BaseModel
from starlette.responses import Response

try:
    from drift_engine import compute_drift
except ImportError:  # pragma: no cover — container runs `uvicorn src.main:app`
    from .drift_engine import compute_drift

logger = logging.getLogger(__name__)

app = FastAPI(title="Drift Monitor", version="0.2.0")

# FIXED: metric name now matches alert rule ml_model_psi_score (was drift_monitor_psi_score)
DRIFT_DETECTED = Counter(
    "drift_monitor_drift_detected_total",
    "Total drift events detected",
    ["model"],
)
# This is the metric the Prometheus alert rule references
ML_MODEL_PSI_SCORE = Gauge(
    "ml_model_psi_score",
    "Current PSI score per model and feature",
    ["model", "feature"],
)
ML_MODEL_KS_STAT = Gauge(
    "ml_model_ks_statistic",
    "Current KS statistic per model and feature",
    ["model", "feature"],
)
RETRAIN_TRIGGERS = Counter(
    "drift_monitor_retrain_triggered_total",
    "Total retrain DAG triggers fired",
    ["model"],
)

REPORT_DIR = Path(os.getenv("REPORT_OUTPUT_DIR", "/app/reports"))
REPORT_DIR.mkdir(parents=True, exist_ok=True)

MLFLOW_TRACKING_URI = os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000")
AIRFLOW_URL = os.getenv("AIRFLOW_URL", "http://airflow-apiserver:8080")
AIRFLOW_USER = os.getenv("AIRFLOW_USER", "admin")

# Reference dataset path — materialized at startup from DVC or env override
REFERENCE_DATA_PATH = os.getenv(
    "REFERENCE_DATA_PATH",
    "data/synthetic/pod_metrics.parquet",
)

_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_DATASET_FILE_RE = re.compile(r"^[A-Za-z0-9._-]+\.(parquet|csv)$")
_reference_df: pd.DataFrame | None = None


def _allowed_data_roots() -> tuple[Path, ...]:
    """Return resolved allowlisted roots for current_dataset reads."""
    roots: list[Path] = []
    for candidate in (Path("data"), Path(REFERENCE_DATA_PATH).expanduser().parent):
        resolved = candidate.resolve()
        if resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _reject_dataset_path() -> None:
    raise HTTPException(
        status_code=400,
        detail="current_dataset must resolve under the allowlisted data root",
    )


def _normalized_under_root(path_text: str, root: Path) -> bool:
    """Return True when a normalized path string stays inside root."""
    root_norm = os.path.normcase(os.path.normpath(str(root)))
    path_norm = os.path.normcase(os.path.normpath(path_text))
    try:
        return os.path.commonpath([root_norm, path_norm]) == root_norm
    except ValueError:
        return False


def _allowlisted_dataset_file(filename: str) -> Path | None:
    """Open only a sanitized basename under an allowlisted root."""
    if _DATASET_FILE_RE.fullmatch(filename) is None:
        _reject_dataset_path()
    for root in _allowed_data_roots():
        for folder in (root, root / "synthetic"):
            candidate = folder / filename
            if candidate.is_file() and _path_is_within(candidate, root):
                return candidate
    return None


def _resolve_current_dataset(requested: str) -> Path | None:
    """Resolve current_dataset under the allowlisted data root.

    Returns None when the caller asked for the reference dataset, omitted a
    path, or named a missing file under the root (demo / synthetic-drift path).
    Raises HTTP 400 when the resolved path escapes every allowlisted root.
    """
    if requested is None or not str(requested).strip():
        return None

    text = str(requested).strip()
    if "\x00" in text or ".." in Path(text.replace("\\", "/")).parts:
        _reject_dataset_path()
    if text == REFERENCE_DATA_PATH:
        return None

    filename = os.path.basename(text.replace("\\", "/"))
    if Path(text).is_absolute() or (len(text) >= 2 and text[1] == ":"):
        if not any(_normalized_under_root(text, root) for root in _allowed_data_roots()):
            _reject_dataset_path()

    resolved = _allowlisted_dataset_file(filename)
    if resolved is None:
        return None
    reference = Path(REFERENCE_DATA_PATH).expanduser().resolve()
    if resolved.resolve() == reference:
        return None
    return resolved


def _require_safe_model_name(model_name: str) -> str:
    if not model_name or _MODEL_NAME_RE.fullmatch(model_name) is None:
        raise HTTPException(
            status_code=400,
            detail="model_name must match [A-Za-z0-9._-]+",
        )
    return model_name


def _airflow_password() -> str | None:
    """Return the Airflow password, or None when the trigger must be skipped.

    The lab default `admin` is used only when AIRFLOW_PASSWORD is unset and
    DRIFT_MONITOR_ALLOW_INSECURE_DEFAULTS=1 is set explicitly.
    """
    password = os.getenv("AIRFLOW_PASSWORD")
    if password:
        return password
    if os.getenv("DRIFT_MONITOR_ALLOW_INSECURE_DEFAULTS") == "1":
        logger.warning(
            "AIRFLOW_PASSWORD unset; using lab default because "
            "DRIFT_MONITOR_ALLOW_INSECURE_DEFAULTS=1"
        )
        return "admin"
    logger.warning(
        "Skipping Airflow retrain trigger: AIRFLOW_PASSWORD is unset. "
        "Set AIRFLOW_PASSWORD, or set DRIFT_MONITOR_ALLOW_INSECURE_DEFAULTS=1 for lab use."
    )
    return None


def _load_reference_df() -> pd.DataFrame:
    """Load reference dataset once, cache in module-level variable."""
    global _reference_df
    if _reference_df is None:
        path = Path(REFERENCE_DATA_PATH)
        if not path.exists():
            raise FileNotFoundError(
                f"Reference dataset not found at {path}. "
                "Run: python data/synthetic/generate_pod_metrics.py"
            )
        _reference_df = pd.read_parquet(path)
        logger.info("Reference dataset loaded: %d rows from %s", len(_reference_df), path)
    return _reference_df


def _trigger_airflow_retrain(model_name: str, psi_score: float) -> bool:
    """Trigger Airflow retrain DAG via REST API. Returns True if triggered successfully."""
    password = _airflow_password()
    if password is None:
        return False
    try:
        # Airflow 3 API: exchange credentials for a JWT, then call /api/v2.
        token_resp = httpx.post(
            f"{AIRFLOW_URL}/auth/token",
            json={"username": AIRFLOW_USER, "password": password},
            timeout=10.0,
        )
        token_resp.raise_for_status()
        token = token_resp.json()["access_token"]
        resp = httpx.post(
            f"{AIRFLOW_URL}/api/v2/dags/pod_failure_prediction_retrain/dagRuns",
            json={
                "logical_date": None,
                "conf": {
                    "trigger": "drift_monitor",
                    "psi_score": str(psi_score),
                    "model_name": model_name,
                },
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
        )
        if resp.status_code in (200, 201):
            logger.info("Retrain DAG triggered for %s (PSI=%.4f)", model_name, psi_score)
            return True
        logger.warning(
            "Airflow retrain trigger returned %d (Airflow may not be running): %s",
            resp.status_code,
            resp.text[:200],
        )
        return False
    except Exception as exc:
        logger.warning(
            "Airflow unreachable — retrain DAG not triggered (PSI=%.4f): %s",
            psi_score,
            exc,
        )
        return False


class DriftCheckRequest(BaseModel):
    model_name: str = "pod-failure-prediction"
    reference_dataset: str = REFERENCE_DATA_PATH
    current_dataset: str = REFERENCE_DATA_PATH
    primary_feature: str = "cpu_usage_pct"
    window_hours: int = 24


class DriftCheckResult(BaseModel):
    model_name: str
    ks_statistic: float
    psi_score: float
    nannyml_performance_estimate: float
    alibi_lsdd_p_value: float
    retrain_triggered: bool
    airflow_dag_triggered: bool
    report_path: str | None
    drifted_features: list[str]
    n_reference: int
    n_current: int


@app.get("/health")
def health() -> dict:
    ref_path = Path(REFERENCE_DATA_PATH)
    return {
        "status": "ok",
        "service": "drift-monitor",
        "version": "0.2.0",
        "reference_data_available": ref_path.exists(),
        "reference_data_path": str(ref_path),
    }


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/api/v1/check-drift", response_model=DriftCheckResult)
def check_drift(req: DriftCheckRequest) -> DriftCheckResult:
    """
    Run full drift detection pipeline: KS + PSI + performance estimate + kernel MMD + Evidently report.
    Triggers Airflow retrain DAG when PSI > RETRAIN_PSI_THRESHOLD (0.10).
    Updates Prometheus metrics ml_model_psi_score and ml_model_ks_statistic.
    """
    model_name = _require_safe_model_name(req.model_name)
    current_path = _resolve_current_dataset(req.current_dataset)

    try:
        reference_df = _load_reference_df()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    # For current data: use same synthetic dataset with injected drift offset
    # In production: query Feast online store or live feature pipeline
    try:
        if current_path is not None:
            current_df = pd.read_parquet(current_path)
        else:
            # Simulate a slight drift for demo (in production: real incoming data)
            rng = np.random.default_rng(42)
            current_df = reference_df.copy()
            # Inject realistic drift: shift CPU distribution slightly
            if "cpu_usage_pct" in current_df.columns:
                shift = rng.normal(0, 5, len(current_df))
                current_df["cpu_usage_pct"] = (current_df["cpu_usage_pct"] + shift).clip(0, 100)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Failed to load current dataset, using reference copy: %s", exc)
        current_df = reference_df.copy()

    drift_metrics = compute_drift(
        reference_df=reference_df,
        current_df=current_df,
        primary_feature=req.primary_feature,
        report_output_dir=REPORT_DIR,
        model_name=model_name,
    )

    # Update Prometheus gauges (aligns with alert rule ml_model_psi_score)
    ML_MODEL_PSI_SCORE.labels(model=model_name, feature=req.primary_feature).set(
        drift_metrics.psi_score
    )
    ML_MODEL_KS_STAT.labels(model=model_name, feature=req.primary_feature).set(
        drift_metrics.ks_statistic
    )

    airflow_triggered = False
    if drift_metrics.retrain_triggered:
        DRIFT_DETECTED.labels(model=model_name).inc()
        RETRAIN_TRIGGERS.labels(model=model_name).inc()
        airflow_triggered = _trigger_airflow_retrain(model_name, drift_metrics.psi_score)

    return DriftCheckResult(
        model_name=model_name,
        ks_statistic=drift_metrics.ks_statistic,
        psi_score=drift_metrics.psi_score,
        nannyml_performance_estimate=drift_metrics.nannyml_performance_estimate,
        alibi_lsdd_p_value=drift_metrics.alibi_lsdd_p_value,
        retrain_triggered=drift_metrics.retrain_triggered,
        airflow_dag_triggered=airflow_triggered,
        report_path=drift_metrics.report_path,
        drifted_features=drift_metrics.drifted_features,
        n_reference=drift_metrics.n_reference,
        n_current=drift_metrics.n_current,
    )


@app.get("/api/v1/report")
def get_report() -> dict:
    """Return path to the latest Evidently HTML drift report."""
    reports = sorted(REPORT_DIR.glob("*.html"))
    if not reports:
        return {"status": "no_reports", "message": "Run /api/v1/check-drift first"}
    latest = reports[-1]
    return {"status": "ok", "report_path": str(latest), "all_reports": [str(r) for r in reports]}


try:
    try:
        from otel_setup import init_telemetry
    except ImportError:  # uvicorn loads the module as src.main
        from .otel_setup import init_telemetry
    init_telemetry(app, service_namespace="observable-mlops")
except ImportError:
    pass
