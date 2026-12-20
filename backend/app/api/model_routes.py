"""AI model lifecycle and forecasting routes (Requirements 16-19), prefix ``/api/v1/ai``.

Any signed-in user may read and evaluate. Deploy, reject and rollback need the administrator
role. Training, evaluation and deployment are separate endpoints.

Errors share one shape: ``{"detail": message, "code": machine_code, "params": {...}}``.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.deps import get_container, require_admin, require_user
from app.container import Container
from app.ml.forecasting import FORECAST_ALGORITHMS, InsufficientDataError, forecast_model_name
from app.ml.training import TrainingError
from app.services.auth_service import Principal
from app.services.model_registry import ModelRegistry, ModelRegistryError

model_api = APIRouter(prefix="/api/v1/ai", tags=["ai-models"])


def _registry(c: Container = Depends(get_container)) -> ModelRegistry:
    return c.ml.registry


def _error(exc: ModelRegistryError) -> JSONResponse:
    return JSONResponse({"detail": exc.message, "code": exc.code, "params": exc.params}, status_code=exc.status)


class EvaluateIn(BaseModel):
    tolerance_pct: float | None = Field(None, ge=0, le=100)


class DeployIn(BaseModel):
    override: bool = False
    reason: str | None = Field(None, max_length=500)


class RejectIn(BaseModel):
    reason: str | None = Field(None, max_length=500)


class RollbackIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ForecastTrainIn(BaseModel):
    horizon_s: float | None = Field(None, gt=0, le=3600)
    parameters: list[str] | None = None
    algorithm: str = "ridge"


# ------------------------------------------------------------------ registry
@model_api.get("/models")
def list_models(name: str | None = None, status: str | None = None, _: Principal = Depends(require_user),
                reg: ModelRegistry = Depends(_registry)):
    """Every model with its deployment status and latest verdict (all versions, newest first per name)."""
    return {"models": reg.list_models(name, status), "tolerance_pct": reg.tolerance_pct,
            "auto_deploy": reg.auto_deploy}


@model_api.get("/models/active")
def active_models(_: Principal = Depends(require_user), reg: ModelRegistry = Depends(_registry)):
    return {"models": reg.active_models()}


@model_api.get("/models/{model_id}")
def get_model(model_id: str, _: Principal = Depends(require_user), reg: ModelRegistry = Depends(_registry)):
    try:
        return reg.get_model(model_id)
    except ModelRegistryError as exc:
        return _error(exc)


@model_api.post("/models/{model_id}/evaluate")
async def evaluate(model_id: str, body: EvaluateIn | None = None, who: Principal = Depends(require_user),
                   reg: ModelRegistry = Depends(_registry)):
    """Compare the model with the active model of its name; returns the notification payload."""
    try:
        return await run_in_threadpool(reg.evaluate, model_id, who.user_id, who.username,
                                       body.tolerance_pct if body else None)
    except ModelRegistryError as exc:
        return _error(exc)


@model_api.get("/models/{model_id}/comparison")
def comparison(model_id: str, _: Principal = Depends(require_user), reg: ModelRegistry = Depends(_registry)):
    """Latest stored evaluation as the notification payload, or ``{"available": false}``."""
    try:
        return reg.comparison(model_id)
    except ModelRegistryError as exc:
        return _error(exc)


@model_api.get("/models/{model_id}/evaluations")
def evaluations(model_id: str, _: Principal = Depends(require_user), reg: ModelRegistry = Depends(_registry)):
    try:
        return {"evaluations": reg.evaluations(model_id)}
    except ModelRegistryError as exc:
        return _error(exc)


@model_api.post("/models/{model_id}/deploy")
def deploy(model_id: str, body: DeployIn | None = None, who: Principal = Depends(require_admin),
           reg: ModelRegistry = Depends(_registry)):
    body = body or DeployIn()
    try:
        return reg.deploy(model_id, user_id=who.user_id, actor_name=who.username, override=body.override,
                          reason=body.reason)
    except ModelRegistryError as exc:
        return _error(exc)


@model_api.post("/models/{model_id}/reject")
def reject(model_id: str, body: RejectIn | None = None, who: Principal = Depends(require_admin),
           reg: ModelRegistry = Depends(_registry)):
    try:
        return reg.reject(model_id, user_id=who.user_id, actor_name=who.username,
                          reason=body.reason if body else None)
    except ModelRegistryError as exc:
        return _error(exc)


@model_api.post("/rollback")
def rollback(body: RollbackIn, who: Principal = Depends(require_admin), reg: ModelRegistry = Depends(_registry)):
    try:
        return reg.rollback(body.name, user_id=who.user_id, actor_name=who.username)
    except ModelRegistryError as exc:
        return _error(exc)


# ------------------------------------------------------------------ forecasting
@model_api.post("/forecast/train", status_code=201)
async def train_forecast(body: ForecastTrainIn | None = None, who: Principal = Depends(require_user),
                         c: Container = Depends(get_container)):
    """Build a dataset from stored simulation telemetry and train one forecast model per parameter."""
    body = body or ForecastTrainIn()
    if body.algorithm not in FORECAST_ALGORITHMS:
        return JSONResponse({"detail": f"algorithm must be one of {', '.join(FORECAST_ALGORITHMS)}",
                             "code": "invalid_algorithm", "params": {"allowed": list(FORECAST_ALGORITHMS)}},
                            status_code=422)
    try:
        return await run_in_threadpool(
            lambda: c.forecast.train(who.username, user_id=who.user_id, horizon_s=body.horizon_s,
                                     parameters=body.parameters, algorithm=body.algorithm))
    except InsufficientDataError as exc:
        return JSONResponse({"detail": str(exc), "code": "insufficient_data",
                             "params": {"available": exc.available, "required": exc.required}}, status_code=422)
    except TrainingError as exc:
        return JSONResponse({"detail": str(exc), "code": "training_error", "params": {}}, status_code=422)


@model_api.get("/forecast/latest")
def latest_forecast(simulation_id: str | None = None, _: Principal = Depends(require_user),
                    c: Container = Depends(get_container)):
    """Latest stored forecast per parameter (active simulation by default), labelled AI-predicted."""
    return c.forecast.latest(simulation_id)


@model_api.post("/forecast/run")
async def run_forecast(_: Principal = Depends(require_user), c: Container = Depends(get_container)):
    """Store forecasts now for the running simulation (the background loop does this periodically)."""
    return {"stored": await run_in_threadpool(c.forecast.run_once)}


@model_api.get("/forecast/models")
def forecast_models(_: Principal = Depends(require_user), reg: ModelRegistry = Depends(_registry)):
    """Forecast models per parameter with validation metrics and baseline comparison."""
    out = []
    for p in ("ph", "temperature", "oxygen", "flow"):
        out.extend(reg.list_models(name=forecast_model_name(p)))
    return {"models": out}
