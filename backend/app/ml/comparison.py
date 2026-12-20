"""Candidate-versus-active model comparison on one shared validation split (Requirement 17).

Every number here is computed from real predictions; nothing is estimated or invented.

* Regression models report MAE, RMSE and R². RMSE is the primary metric (lower is better).
* Classification models report accuracy and macro F1. Macro F1 is the primary metric
  (higher is better).
* ``percent_diff = (candidate - active) / |active| * 100`` of the primary metric.
* ``verdict`` is ``similar`` when ``|percent_diff| <= tolerance``, otherwise ``improved`` or
  ``worse`` according to the metric's direction. ``not_comparable`` is decided before any
  metric is computed (different task, target or input features, no active model, or no
  stored validation split).

The validation split is the candidate's held-out test split, saved by the training pipeline
as ``holdout.joblib`` next to the model. Both models predict exactly those rows;
``split_hash`` identifies them.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, f1_score, mean_absolute_error, mean_squared_error, r2_score

HOLDOUT_FILE = "holdout.joblib"
MODEL_FILE = "model.joblib"
LOWER_IS_BETTER = "lower_is_better"
HIGHER_IS_BETTER = "higher_is_better"
VERDICTS = ("improved", "similar", "worse", "not_comparable")

# task -> (primary metric, direction, all reported metrics)
PRIMARY: dict[str, tuple[str, str]] = {
    "regression": ("rmse", LOWER_IS_BETTER),
    "classification": ("f1_macro", HIGHER_IS_BETTER),
}
REPORTED: dict[str, tuple[str, ...]] = {
    "regression": ("mae", "rmse", "r2"),
    "classification": ("accuracy", "f1_macro"),
}


def percent_diff(candidate: float, active: float) -> float | None:
    """``(candidate - active) / |active| * 100``; ``None`` when ``active`` is zero (undefined)."""
    if active == 0:
        return None
    return (candidate - active) / abs(active) * 100.0


def verdict(candidate: float, active: float, tolerance_pct: float, direction: str) -> str:
    """Verdict from two measured primary-metric values (Requirements 17.3, 17.4).

    ``tolerance_pct`` is a percentage (2.0 means 2 %). When ``active`` is zero the percentage
    is undefined: equal values are ``similar``, otherwise the raw values decide.
    """
    pct = percent_diff(candidate, active)
    if pct is None:
        if candidate == active:
            return "similar"
    elif abs(pct) <= tolerance_pct:
        return "similar"
    better = candidate < active if direction == LOWER_IS_BETTER else candidate > active
    return "improved" if better else "worse"


def regression_metrics(y_true, y_pred) -> dict[str, float]:
    y_true, y_pred = np.asarray(y_true, dtype=float), np.asarray(y_pred, dtype=float)
    return {"mae": float(mean_absolute_error(y_true, y_pred)),
            "rmse": float(math.sqrt(mean_squared_error(y_true, y_pred))),
            "r2": float(r2_score(y_true, y_pred))}


def classification_metrics(y_true, y_pred) -> dict[str, float]:
    t, p = np.asarray(y_true).astype(str), np.asarray(y_pred).astype(str)
    return {"accuracy": float(accuracy_score(t, p)),
            "f1_macro": float(f1_score(t, p, average="macro", zero_division=0))}


def metrics_for(task: str, y_true, y_pred) -> dict[str, float]:
    return regression_metrics(y_true, y_pred) if task == "regression" else classification_metrics(y_true, y_pred)


def split_hash(X: pd.DataFrame, y) -> str:
    """SHA-256 over the validation rows (features and target) so the split is identifiable."""
    h = hashlib.sha256()
    h.update(X.to_csv(index=False).encode("utf-8"))
    h.update(b"\x00")
    h.update(",".join(str(v) for v in np.asarray(y).tolist()).encode("utf-8"))
    return h.hexdigest()


@dataclass
class ModelInfo:
    """What the comparator needs to know about one stored model."""

    model_id: str
    name: str
    version: int
    task: str
    target: str | None
    features: list[str]
    artifact_dir: str
    dataset_id: str | None = None
    dataset_sha256: str | None = None


@dataclass
class Evaluation:
    verdict: str
    reason: str | None
    primary_metric: str
    direction: str
    tolerance_pct: float
    percent_diff: float | None
    split_hash: str | None
    sample_count: int
    candidate_metrics: dict[str, float] = field(default_factory=dict)
    active_metrics: dict[str, float] | None = None
    warnings: list[str] = field(default_factory=list)


def _not_comparable(cand: ModelInfo, tol: float, reason: str, *, metrics: dict | None = None, sh: str | None = None,
                    n: int = 0, warnings: list[str] | None = None) -> Evaluation:
    primary, direction = PRIMARY.get(cand.task, ("rmse", LOWER_IS_BETTER))
    return Evaluation("not_comparable", reason, primary, direction, tol, None, sh, n,
                      candidate_metrics=metrics or {}, active_metrics=None, warnings=warnings or [])


def load_holdout(artifact_dir: str) -> tuple[pd.DataFrame, np.ndarray] | None:
    """The candidate's stored validation split, or ``None`` when training did not save one."""
    path = Path(artifact_dir) / HOLDOUT_FILE
    if not path.is_file():
        return None
    # Only files written by this service are loaded (never user uploads).
    data = joblib.load(path)
    return data["X"], np.asarray(data["y"])


def _predict(model_dir: str, X: pd.DataFrame, task: str) -> np.ndarray:
    art = joblib.load(Path(model_dir) / MODEL_FILE)
    pred = art["pipeline"].predict(X[art["feature_columns"]])
    return np.asarray(pred, dtype=float) if task == "regression" else np.asarray(pred).astype(str)


def evaluate_pair(candidate: ModelInfo, active: ModelInfo | None, tolerance_pct: float) -> Evaluation:
    """Evaluate ``candidate`` and ``active`` on the candidate's validation split."""
    if candidate.task not in PRIMARY:
        # Clustering (or any task without a supervised target) has no comparable primary metric.
        return _not_comparable(candidate, tolerance_pct, "task_not_supported")
    if active is None:
        reason = "no_active_model"
    elif candidate.task != active.task:
        reason = "task_differs"
    elif (candidate.target or None) != (active.target or None):
        reason = "target_differs"
    elif set(candidate.features) != set(active.features):
        reason = "features_differ"
    else:
        reason = None

    holdout = load_holdout(candidate.artifact_dir)
    if holdout is None:
        return _not_comparable(candidate, tolerance_pct, reason or "validation_split_unavailable")
    X, y = holdout
    sh = split_hash(X, y)
    primary, direction = PRIMARY.get(candidate.task, ("rmse", LOWER_IS_BETTER))
    cand_metrics = metrics_for(candidate.task, y, _predict(candidate.artifact_dir, X, candidate.task))
    warnings: list[str] = []
    if reason is not None:
        # The candidate's own metrics are real; there is simply nothing to compare them with.
        return _not_comparable(candidate, tolerance_pct, reason, metrics=cand_metrics, sh=sh, n=len(y))
    assert active is not None
    if candidate.dataset_sha256 and active.dataset_sha256 and candidate.dataset_sha256 != active.dataset_sha256:
        warnings.append("different_training_dataset")
    act_metrics = metrics_for(active.task, y, _predict(active.artifact_dir, X, active.task))
    cand_v, act_v = cand_metrics[primary], act_metrics[primary]
    return Evaluation(verdict(cand_v, act_v, tolerance_pct, direction), None, primary, direction, tolerance_pct,
                      percent_diff(cand_v, act_v), sh, int(len(y)), cand_metrics, act_metrics, warnings)


def as_jsonable(value: Any) -> Any:
    """Plain-Python copy (numpy scalars to floats) for JSON columns."""
    if isinstance(value, dict):
        return {k: as_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [as_jsonable(v) for v in value]
    if isinstance(value, np.generic):
        return value.item()
    return value
