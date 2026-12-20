"""Forecast models trained from stored simulation telemetry (Requirement 19).

One regressor per parameter (``ph``, ``temperature``, ``oxygen``, ``flow``) predicts the
parameter's value ``horizon_s`` seconds ahead from its recent readings and the latest value of
the other three parameters.

* The training table is built from readings stored for *ended* simulations, grouped by
  ``simulation_id``. Its SHA-256 is computed over the CSV that is stored as a dataset.
* The split is BY SIMULATION (``split_by_simulation``): no simulation contributes rows to both
  the training and the validation set (Requirement 19.2).
* Training refuses with ``InsufficientDataError`` when there are fewer than the configured
  minimum samples or fewer than two ended simulations with data (Requirement 19.3); the error
  states the available and required counts.
* The model is built with the existing training pipeline's preprocessing and estimator
  factories (``app.ml.training``), registered as an ``ml_models`` candidate, and reports
  validation MAE, RMSE and R² next to a last-value (persistence) baseline on the same
  validation rows (Requirement 19.4).
* While a simulation runs and a forecast model is ``active`` for a parameter, ``run_once``
  stores a ``predicted`` row per parameter. Forecasts are display and recommendation only:
  nothing here dispatches an actuator command (Requirement 19.7).
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
import warnings
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from sqlalchemy import select

from app.config.schema import SystemConfig
from app.database.base import Database
from app.database.models import Dataset, MLModel, Prediction, Simulation, Telemetry, TrainingJob, utcnow
from app.database.repositories import MLRepository
from app.ml.comparison import HOLDOUT_FILE, MODEL_FILE, as_jsonable, regression_metrics
from app.ml.training import TrainingError, _build_preprocessor, _estimator
from app.services.events import EventRecorder
from app.services.model_registry import ModelRegistry

log = logging.getLogger("ooc.forecast")

PARAMETERS = ("ph", "temperature", "oxygen", "flow")
FEATURE_COLUMNS = ["value", "delta_1", "delta_5", "mean_5"] + [f"ctx_{p}" for p in PARAMETERS]
TARGET_COLUMN = "target"
DEFAULT_VAL_FRACTION = 0.25
MAX_ROWS_PER_SERIES = 5000
MIN_TRAIN_ROWS = 10
ACTIVE_SIM_STATUSES = ("running", "paused")
FORECAST_ALGORITHMS = ("ridge", "linear_regression", "random_forest", "extra_trees", "gradient_boosting")
EVALUATION_NOTE = ("Validation metrics are computed on whole simulations that were not used for fitting. They "
                   "describe the simulated data only. Forecasts are shown for display and recommendations; "
                   "they never send actuator commands.")

# parameter -> (times in seconds since the simulation's first reading, values)
Series = tuple[np.ndarray, np.ndarray]


def forecast_model_name(parameter: str) -> str:
    return f"forecast_{parameter}"


class InsufficientDataError(Exception):
    """Not enough stored telemetry to train a forecast; carries the available and required counts."""

    def __init__(self, available: Mapping[str, int], required: Mapping[str, int]):
        self.available = dict(available)
        self.required = dict(required)
        super().__init__(
            f"not enough simulation telemetry to train a forecast: available {self.available}, "
            f"required {self.required}")


# --------------------------------------------------------------------------- pure helpers
def split_by_simulation(sim_ids: Sequence[str], val_fraction: float = DEFAULT_VAL_FRACTION,
                        seed: int = 42) -> tuple[list[str], list[str]]:
    """Deterministic split of whole simulations into (train, validation) id lists.

    With two or more distinct ids both sides are non-empty. A simulation is on exactly one
    side, so no reading can appear in both sets.
    """
    ids = sorted(set(sim_ids))
    if len(ids) < 2:
        return ids, []
    n_val = min(len(ids) - 1, max(1, int(round(len(ids) * val_fraction))))
    ranked = sorted(ids, key=lambda i: hashlib.sha256(f"{seed}:{i}".encode()).hexdigest())
    val = set(ranked[:n_val])
    return [i for i in ids if i not in val], [i for i in ids if i in val]


def series_features(t: np.ndarray, v: np.ndarray, ctx: Mapping[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Feature columns for every sample of one parameter's series.

    ``ctx`` maps each parameter to its latest value at or before each sample time (NaN when none).
    """
    n = len(v)
    idx = np.arange(n)
    cs = np.concatenate([[0.0], np.cumsum(v)])
    lo = np.maximum(idx - 4, 0)
    out = {"value": v, "delta_1": v - v[np.maximum(idx - 1, 0)], "delta_5": v - v[np.maximum(idx - 5, 0)],
           "mean_5": (cs[idx + 1] - cs[lo]) / (idx + 1 - lo)}
    for p in PARAMETERS:
        out[f"ctx_{p}"] = ctx[p]
    return out


def _as_of(t_other: np.ndarray, v_other: np.ndarray, t: np.ndarray) -> np.ndarray:
    """Latest value of another series at or before each time in ``t`` (NaN before its first sample)."""
    if len(t_other) == 0:
        return np.full(len(t), np.nan)
    pos = np.searchsorted(t_other, t, side="right") - 1
    return np.where(pos >= 0, v_other[np.clip(pos, 0, None)], np.nan)


def _context(params: Mapping[str, Series], t: np.ndarray) -> dict[str, np.ndarray]:
    return {p: _as_of(*(params[p] if p in params else (np.array([]), np.array([]))), t) for p in PARAMETERS}


def build_dataset(series_by_sim: Mapping[str, Mapping[str, Series]], horizon_s: float,
                  parameters: Sequence[str] = PARAMETERS, max_rows_per_series: int = MAX_ROWS_PER_SERIES
                  ) -> pd.DataFrame:
    """Supervised table: one row per sample with its features and the value ``horizon_s`` later.

    Columns: ``simulation_id``, ``parameter``, ``t_s``, ``FEATURE_COLUMNS`` and ``target``. Rows
    are sorted by (simulation, parameter, time) so the CSV hash is reproducible.
    """
    frames: list[pd.DataFrame] = []
    for sim_id in sorted(series_by_sim):
        params = series_by_sim[sim_id]
        for p in parameters:
            if p not in params or len(params[p][0]) < 2:
                continue
            t, v = np.asarray(params[p][0], dtype=float), np.asarray(params[p][1], dtype=float)
            n = len(t)
            want = t + horizon_s
            j = np.searchsorted(t, want, side="left")
            jj = np.minimum(j, n - 1)
            # The reading used as the answer must exist and be no more than one extra horizon late.
            ok = (j < n) & ((t[jj] - want) <= max(horizon_s, 1.0))
            if not ok.any():
                continue
            feats = series_features(t, v, _context(params, t))
            df = pd.DataFrame(feats)
            df.insert(0, "t_s", t)
            df.insert(0, "parameter", p)
            df.insert(0, "simulation_id", sim_id)
            df[TARGET_COLUMN] = v[jj]
            df = df[ok]
            if len(df) > max_rows_per_series:
                step = int(np.ceil(len(df) / max_rows_per_series))
                df = df.iloc[::step]
            frames.append(df)
    if not frames:
        return pd.DataFrame(columns=["simulation_id", "parameter", "t_s", *FEATURE_COLUMNS, TARGET_COLUMN])
    return pd.concat(frames, ignore_index=True).sort_values(["simulation_id", "parameter", "t_s"],
                                                           kind="stable").reset_index(drop=True)


def dataset_csv(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False, float_format="%.10g").encode("utf-8")


def dataset_sha256(df: pd.DataFrame) -> str:
    return hashlib.sha256(dataset_csv(df)).hexdigest()


def baseline_predictions(X: pd.DataFrame) -> np.ndarray:
    """Last-value (persistence) forecast: the future value equals the current reading."""
    return X["value"].to_numpy(dtype=float)


# --------------------------------------------------------------------------- service
class ForecastService:
    def __init__(self, db: Database, config_provider: Callable[[], SystemConfig], events: EventRecorder,
                 registry: ModelRegistry, models_dir: Path, datasets_dir: Path,
                 active_simulation: Callable[[], dict | None], *, min_samples: int = 200,
                 min_simulations: int = 2, horizon_s: float = 30.0):
        self.db = db
        self._config = config_provider
        self.events = events
        self.registry = registry
        self.models_dir = Path(models_dir)
        self.datasets_dir = Path(datasets_dir)
        self._active_simulation = active_simulation
        self.min_samples = int(min_samples)
        self.min_simulations = int(min_simulations)
        self.horizon_s = float(horizon_s)
        self._artifacts: dict[str, dict] = {}

    # ---- configuration ----------------------------------------------------------------
    def measurement_keys(self) -> dict[str, str]:
        """parameter -> measurement key from the active configuration (parameter name if unset)."""
        sp = self._config().simulation_parameters
        keys: dict[str, str] = {}
        for p in PARAMETERS:
            d = getattr(sp, p, None) if sp is not None else None
            keys[p] = (d.measurement_key if d is not None and d.measurement_key else p)
        return keys

    # ---- data loading -----------------------------------------------------------------
    def load_series(self) -> tuple[dict[str, dict[str, Series]], dict[str, str]]:
        """Readings of ended simulations as ``{simulation_id: {parameter: (t, v)}}`` plus display ids."""
        keys = self.measurement_keys()
        by_key = {k: p for p, k in keys.items()}
        raw: dict[str, dict[str, list[tuple[datetime, float]]]] = {}
        with self.db.session() as s:
            ended = {sid: disp for sid, disp in s.execute(
                select(Simulation.id, Simulation.display_id).where(Simulation.status.notin_(ACTIVE_SIM_STATUSES)))}
            if not ended:
                return {}, {}
            stmt = (select(Telemetry.simulation_id, Telemetry.measurement_key, Telemetry.ts, Telemetry.value)
                    .where(Telemetry.simulation_id.in_(list(ended)), Telemetry.valid.is_(True),
                           Telemetry.value.is_not(None), Telemetry.measurement_key.in_(list(by_key)))
                    .order_by(Telemetry.simulation_id, Telemetry.ts, Telemetry.id))
            for sim_id, key, ts, value in s.execute(stmt):
                raw.setdefault(sim_id, {}).setdefault(by_key[key], []).append((ts, float(value)))
        out: dict[str, dict[str, Series]] = {}
        for sim_id, params in raw.items():
            t0 = min(pts[0][0] for pts in params.values())
            out[sim_id] = {p: (np.array([(ts - t0).total_seconds() for ts, _ in pts]),
                               np.array([v for _, v in pts])) for p, pts in params.items()}
        return out, {sid: ended[sid] for sid in out}

    # ---- training ---------------------------------------------------------------------
    def train(self, actor_name: str, *, user_id: str | None = None, horizon_s: float | None = None,
              parameters: Sequence[str] | None = None, algorithm: str = "ridge",
              val_fraction: float = DEFAULT_VAL_FRACTION, seed: int = 42) -> dict:
        """Build the dataset, split by simulation and train one model per parameter."""
        horizon = float(horizon_s if horizon_s is not None else self.horizon_s)
        wanted = [p for p in (parameters or PARAMETERS) if p in PARAMETERS]
        if not wanted:
            raise TrainingError("no valid forecast parameter requested")
        series, display = self.load_series()
        df = build_dataset(series, horizon, wanted)
        sims_with_rows = sorted(df["simulation_id"].unique().tolist()) if len(df) else []
        available = {"samples": int(len(df)), "simulations": len(sims_with_rows)}
        required = {"samples": self.min_samples, "simulations": self.min_simulations}
        if available["samples"] < required["samples"] or available["simulations"] < required["simulations"]:
            raise InsufficientDataError(available, required)

        train_ids, val_ids = split_by_simulation(sims_with_rows, val_fraction, seed)
        sha = dataset_sha256(df)
        dataset_id = self._store_dataset(df, sha, actor_name, display, horizon)
        results: list[dict] = []
        skipped: list[dict] = []
        for p in wanted:
            dp = df[df["parameter"] == p]
            tr, va = dp[dp["simulation_id"].isin(train_ids)], dp[dp["simulation_id"].isin(val_ids)]
            if len(tr) < MIN_TRAIN_ROWS or len(va) < 1:
                skipped.append({"parameter": p, "reason": "too_few_rows",
                                "train_rows": int(len(tr)), "validation_rows": int(len(va))})
                continue
            results.append(self._train_one(p, tr, va, horizon, algorithm, seed, dataset_id, sha, actor_name,
                                           user_id, [display[i] for i in train_ids], [display[i] for i in val_ids]))
        if not results:
            raise InsufficientDataError(
                {**available, "trainable_parameters": 0},
                {**required, "min_rows_per_parameter": MIN_TRAIN_ROWS})
        self.events.event_log.log(
            "ai_training", "events.forecast_trained",
            {"models": [f"{r['name']} v{r['version']}" for r in results], "samples": available["samples"],
             "simulations": available["simulations"], "dataset_sha256": sha[:12]},
            actor_type="user" if user_id else "system", user_id=user_id, result="trained")
        self.events.audit(actor_name, "forecast_train", f"dataset:{dataset_id}",
                          {"parameters": [r["parameter"] for r in results], "horizon_s": horizon}, mirror=False)
        return {"dataset": {"id": dataset_id, "sha256": sha, "rows": available["samples"],
                            "simulations": available["simulations"]},
                "horizon_s": horizon,
                "split": {"by": "simulation", "train_simulations": [display[i] for i in train_ids],
                          "validation_simulations": [display[i] for i in val_ids]},
                "models": results, "skipped": skipped}

    def _train_one(self, parameter: str, tr: pd.DataFrame, va: pd.DataFrame, horizon: float, algorithm: str,
                   seed: int, dataset_id: str, sha: str, actor_name: str, user_id: str | None,
                   train_sims: list[str], val_sims: list[str]) -> dict:
        X_tr, y_tr = tr[FEATURE_COLUMNS].reset_index(drop=True), tr[TARGET_COLUMN].to_numpy(dtype=float)
        X_va, y_va = va[FEATURE_COLUMNS].reset_index(drop=True), va[TARGET_COLUMN].to_numpy(dtype=float)
        roles = {c: "numeric" for c in FEATURE_COLUMNS}
        pre, has_text = _build_preprocessor(X_tr, roles)
        algo, est = _estimator("regression", algorithm, len(X_tr), has_text, False, seed)
        from sklearn.pipeline import Pipeline

        pipe = Pipeline([("prep", pre), ("model", est)])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            pipe.fit(X_tr, y_tr)
        model_metrics = regression_metrics(y_va, pipe.predict(X_va))
        base = regression_metrics(y_va, baseline_predictions(X_va))
        metrics = {**model_metrics, **{f"baseline_{k}": v for k, v in base.items()},
                   "beats_baseline": bool(model_metrics["rmse"] < base["rmse"])}

        out_dir = self.models_dir / f"forecast-{uuid.uuid4().hex[:12]}"
        out_dir.mkdir(parents=True, exist_ok=True)
        artifact = {"format_version": 1, "pipeline": pipe, "task": "regression", "kind": "tabular",
                    "feature_columns": list(FEATURE_COLUMNS), "column_roles": roles, "target": TARGET_COLUMN,
                    "classes": None, "image_size": 64}
        joblib.dump(artifact, out_dir / MODEL_FILE, compress=3)
        joblib.dump({"X": X_va, "y": y_va}, out_dir / HOLDOUT_FILE, compress=3)
        name = forecast_model_name(parameter)
        result = {"task": "regression", "kind": "tabular", "target": TARGET_COLUMN, "algorithm": algo,
                  "feature_columns": list(FEATURE_COLUMNS), "metrics": metrics, "n_samples": int(len(tr) + len(va)),
                  "n_train": int(len(tr)), "n_test": int(len(va)), "artifacts": [], "notes": [],
                  "forecast": {"parameter": parameter, "horizon_s": horizon, "split": "by_simulation",
                               "train_simulations": train_sims, "validation_simulations": val_sims,
                               "baseline": "last_value", "beats_baseline": metrics["beats_baseline"]},
                  "evaluation_note": EVALUATION_NOTE}
        (out_dir / "metadata.json").write_text(json.dumps(as_jsonable(result), indent=2))
        cfg = {"dataset_id": dataset_id, "model_name": name, "algorithm": algo, "horizon_s": horizon,
               "parameter": parameter, "seed": seed, "split": "by_simulation"}
        with self.db.session() as s:
            version = MLRepository(s).next_model_version(name)
            model = MLModel(name=name, version=version, task="regression", algorithm=algo, dataset_id=dataset_id,
                            dataset_sha256=sha, dataset_kind="tabular", input_features=list(FEATURE_COLUMNS),
                            output_json=as_jsonable(result), metrics_json=as_jsonable(metrics), training_config=cfg,
                            artifact_dir=str(out_dir), created_by=actor_name, created_at=utcnow())
            s.add(model)
            s.flush()
            mid = model.id
            s.add(TrainingJob(dataset_id=dataset_id, status="completed", progress=1.0, message="completed",
                              log=f"forecast model {name} v{version} saved", config_json=cfg, model_id=mid,
                              created_by=actor_name, created_at=utcnow(), started_at=utcnow(),
                              finished_at=utcnow(), simulation_dataset=True))
        self.registry.register_candidate(mid, actor_name)
        return {"parameter": parameter, "model_id": mid, "name": name, "version": version, "algorithm": algo,
                "deployment_status": "candidate", "metrics": as_jsonable(model_metrics),
                "baseline_metrics": as_jsonable(base), "beats_baseline": metrics["beats_baseline"],
                "n_train": int(len(tr)), "n_validation": int(len(va)), "horizon_s": horizon}

    def _store_dataset(self, df: pd.DataFrame, sha: str, actor_name: str, display: Mapping[str, str],
                       horizon: float) -> str:
        with self.db.session() as s:
            existing = s.execute(select(Dataset).where(Dataset.sha256 == sha)).scalars().first()
            if existing is not None:
                return existing.id
            ds = Dataset(name=f"Simulation telemetry {sha[:8]}", description=(
                f"Forecast training table built from stored simulation telemetry, horizon {horizon:g} s."),
                original_filename=f"simulation_telemetry_{sha[:8]}.csv", file_format=".csv", kind="tabular",
                size_bytes=0, sha256=sha, storage_dir="", status="ready", created_by=actor_name,
                created_at=utcnow())
            s.add(ds)
            s.flush()
            did = ds.id
            data = dataset_csv(df)
            ddir = self.datasets_dir / did
            (ddir / "original").mkdir(parents=True, exist_ok=True)
            (ddir / "original" / ds.original_filename).write_bytes(data)
            ds.size_bytes, ds.storage_dir = len(data), str(ddir)
            ds.profile_json = {"rows": int(len(df)), "columns": list(df.columns), "source": "simulation_telemetry",
                               "simulations": [display.get(i, i) for i in sorted(df["simulation_id"].unique())],
                               "horizon_s": horizon}
            return did

    # ---- live forecasts ---------------------------------------------------------------
    def _artifact(self, model_id: str, artifact_dir: str) -> dict:
        art = self._artifacts.get(model_id)
        if art is None:
            art = joblib.load(Path(artifact_dir) / MODEL_FILE)  # written by this service only
            self._artifacts[model_id] = art
        return art

    def run_once(self, now: datetime | None = None) -> list[dict]:
        """Store one ``predicted`` row per parameter that has an active forecast model.

        Only while a simulation is running. A new row is written only when a newer reading
        exists since the parameter's last stored forecast. Returns the rows stored.
        """
        sim = self._active_simulation()
        if sim is None or sim.get("status") != "running":
            return []
        keys = self.measurement_keys()
        stored: list[dict] = []
        with self.db.session() as s:
            recent: dict[str, list] = {}
            last_ts: dict[str, datetime] = {}
            for p, key in keys.items():
                rows = s.execute(select(Telemetry.ts, Telemetry.value).where(
                    Telemetry.simulation_id == sim["id"], Telemetry.measurement_key == key,
                    Telemetry.valid.is_(True), Telemetry.value.is_not(None))
                    .order_by(Telemetry.ts.desc(), Telemetry.id.desc()).limit(8)).all()[::-1]
                if rows:
                    recent[p] = rows
                    last_ts[p] = rows[-1][0]
            if not recent:
                return []
            # Put every series on one clock: seconds since the earliest reading in the window.
            t0 = min(rows[0][0] for rows in recent.values())
            shifted: dict[str, Series] = {
                p: (np.array([(ts - t0).total_seconds() for ts, _ in rows]),
                    np.array([float(v) for _, v in rows])) for p, rows in recent.items()}
            for p in PARAMETERS:
                if p not in shifted:
                    continue
                active = MLRepository(s).active_models(forecast_model_name(p))
                if not active:
                    continue
                model = max(active, key=lambda m: m.version)
                last = s.execute(select(Prediction.input_window_reference).where(
                    Prediction.simulation_id == sim["id"], Prediction.parameter == p,
                    Prediction.model_id == model.id).order_by(Prediction.id.desc()).limit(1)).scalar()
                if last and last.get("last_reading_ts") == last_ts[p].isoformat():
                    continue
                t, v = shifted[p]
                feats = series_features(t, v, _context(shifted, t))
                row = pd.DataFrame({c: [feats[c][-1]] for c in FEATURE_COLUMNS})
                art = self._artifact(model.id, model.artifact_dir)
                value = float(art["pipeline"].predict(row[art["feature_columns"]])[0])
                horizon = float(((model.output_json or {}).get("forecast") or {}).get("horizon_s", self.horizon_s))
                s.add(Prediction(
                    model_id=model.id, model_version=str(model.version), output_key=f"forecast_{p}",
                    input_window_reference={"last_reading_ts": last_ts[p].isoformat(), "points": int(len(v))},
                    output_json={"value": value, "horizon_s": horizon, "source": "predicted", "parameter": p,
                                 "model_id": model.id, "model_version": model.version},
                    confidence=None, validated_model=bool(model.validated), created_at=last_ts[p],
                    simulation_id=sim["id"], parameter=p, horizon_s=horizon, source="predicted"))
                stored.append({"parameter": p, "value": value, "horizon_s": horizon, "model_id": model.id,
                               "model_version": model.version})
        return stored

    def step(self) -> None:
        """Background-loop entry point."""
        self.run_once()

    def latest(self, simulation_id: str | None = None) -> dict:
        """Most recent stored forecast per parameter for a simulation (default: active, else latest)."""
        with self.db.session() as s:
            sim = None
            if simulation_id:
                sim = s.get(Simulation, simulation_id) or s.execute(
                    select(Simulation).where(Simulation.display_id == simulation_id.upper())).scalars().first()
            else:
                act = self._active_simulation()
                if act is not None:
                    sim = s.get(Simulation, act["id"])
                if sim is None:
                    last_pred = s.execute(select(Prediction.simulation_id).where(
                        Prediction.source == "predicted", Prediction.simulation_id.is_not(None))
                        .order_by(Prediction.id.desc()).limit(1)).scalar()
                    sim = s.get(Simulation, last_pred) if last_pred else None
            if sim is None:
                return {"simulation_id": None, "display_id": None, "forecasts": {}, "label": "AI-predicted",
                        "source": "predicted", "message": "no forecasts available"}
            forecasts: dict[str, dict] = {}
            for p in PARAMETERS:
                pr = s.execute(select(Prediction).where(
                    Prediction.simulation_id == sim.id, Prediction.parameter == p, Prediction.source == "predicted")
                    .order_by(Prediction.id.desc()).limit(1)).scalars().first()
                if pr is None:
                    continue
                horizon = pr.horizon_s or 0.0
                forecasts[p] = {"value": (pr.output_json or {}).get("value"), "horizon_s": horizon,
                                "model_id": pr.model_id, "model_version": pr.model_version,
                                "made_at": pr.created_at.isoformat() if pr.created_at else None,
                                "target_time": (pr.created_at + timedelta(seconds=horizon)).isoformat()
                                if pr.created_at else None,
                                "validated_model": pr.validated_model, "source": "predicted"}
            return {"simulation_id": sim.id, "display_id": sim.display_id, "forecasts": forecasts,
                    "label": "AI-predicted", "source": "predicted",
                    "note": "Display and recommendations only; forecasts never send actuator commands.",
                    **({} if forecasts else {"message": "no forecasts available"})}


__all__ = ["FEATURE_COLUMNS", "ForecastService", "InsufficientDataError", "PARAMETERS", "build_dataset",
           "dataset_sha256", "forecast_model_name", "series_features", "split_by_simulation"]
