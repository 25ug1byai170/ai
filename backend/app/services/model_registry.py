"""Model registry over ``ml_models``: candidates, evaluation, deployment and rollback (Requirements 16-18).

Training, validation (evaluation + comparison) and deployment are three separate actions.

* ``register_candidate`` runs when training completes: the new model becomes ``candidate`` and
  records the model that is active for its name as ``previous_model_id``.
* ``evaluate`` compares the candidate with the active model on the candidate's stored validation
  split (``app.ml.comparison``) and stores one ``ai_evaluations`` row. Metrics come only from
  those computed evaluations.
* ``deploy`` is an explicit administrator action. It needs a stored evaluation, refuses a
  ``worse`` model unless an override flag and a reason of at least ``OVERRIDE_REASON_MIN``
  characters are supplied, and in one transaction retires the previously active model of that
  name. At most one model per name is ever ``active``.
* Automatic deployment (``Settings.model_auto_deploy``, off by default) deploys only a candidate
  whose latest verdict is ``improved``; a ``worse`` model can never be auto-deployed.
* ``rollback`` makes the most recent retired model with a stored evaluation active again (older
  than the current active one) and retires the current active model.

Every action is written to the Event_Log under category ``ai_training``.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.database.base import Database
from app.database.models import AIEvaluation, MLModel
from app.database.repositories import MLRepository, UserRepository
from app.ml.comparison import Evaluation, ModelInfo, as_jsonable, evaluate_pair
from app.services.events import EventRecorder

log = logging.getLogger("ooc.model_registry")

OVERRIDE_REASON_MIN = 10
STATUS_CANDIDATE, STATUS_ACTIVE, STATUS_RETIRED, STATUS_REJECTED = "candidate", "active", "retired", "rejected"
DEPLOYMENT_STATUSES = (STATUS_CANDIDATE, STATUS_ACTIVE, STATUS_RETIRED, STATUS_REJECTED)
CATEGORY = "ai_training"


class ModelRegistryError(Exception):
    """Domain error carrying the HTTP status the API layer should use."""

    def __init__(self, status: int, code: str, message: str, params: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.params = params or {}


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _status(m: MLModel) -> str:
    """Models trained before the registry existed have no status; they count as candidates."""
    return m.deployment_status or STATUS_CANDIDATE


def _label(m: MLModel | None) -> str | None:
    return f"{m.name} v{m.version}" if m is not None else None


class ModelRegistry:
    def __init__(self, db: Database, events: EventRecorder, *, tolerance_pct: float = 2.0,
                 auto_deploy: bool = False):
        self.db = db
        self.events = events
        self.tolerance_pct = float(tolerance_pct)
        self.auto_deploy = bool(auto_deploy)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _model(s: Session, model_id: str) -> MLModel:
        m = MLRepository(s).model(model_id)
        if m is None:
            raise ModelRegistryError(404, "model_not_found", "Model not found.", {"model_id": model_id})
        return m

    @staticmethod
    def _info(m: MLModel) -> ModelInfo:
        return ModelInfo(model_id=m.id, name=m.name, version=m.version, task=m.task,
                         target=(m.output_json or {}).get("target"), features=list(m.input_features or []),
                         artifact_dir=m.artifact_dir, dataset_id=m.dataset_id, dataset_sha256=m.dataset_sha256)

    @staticmethod
    def _active_for(s: Session, name: str, exclude_id: str | None = None) -> MLModel | None:
        rows = [m for m in MLRepository(s).active_models(name) if m.id != exclude_id]
        return max(rows, key=lambda m: m.version) if rows else None

    @staticmethod
    def _latest_evaluation(s: Session, model_id: str) -> AIEvaluation | None:
        return MLRepository(s).latest_evaluation(model_id)

    def _summary(self, s: Session, m: MLModel) -> dict:
        ev = self._latest_evaluation(s, m.id)
        return {"id": m.id, "name": m.name, "version": m.version, "task": m.task, "algorithm": m.algorithm,
                "deployment_status": _status(m), "previous_model_id": m.previous_model_id,
                "trained_by": m.trained_by, "created_by": m.created_by, "created_at": _iso(m.created_at),
                "dataset_id": m.dataset_id, "dataset_sha256": m.dataset_sha256, "metrics": m.metrics_json,
                "validated": m.validated, "evaluated": ev is not None,
                "latest_verdict": ev.verdict if ev else None, "latest_evaluation_id": ev.id if ev else None}

    def _record(self, user_id: str | None, actor: str, key: str, action: str, target: str, params: dict, *,
                result: str, prev: Any = None, new: Any = None, severity: str = "info") -> None:
        """Audit row (not mirrored) plus the ``ai_training`` Event_Log row, after the DB work."""
        try:
            self.events.audit(actor, action, target, params, mirror=False)
            self.events.event_log.log("ai_training", key, params,
                                      actor_type="user" if user_id else "system", user_id=user_id,
                                      severity=severity, prev=prev, new=new, result=result)
        except Exception:  # an event-log failure must never undo or block the action
            log.warning("could not record %s", action, exc_info=True)

    # ------------------------------------------------------------------ registration
    def register_candidate(self, model_id: str, actor_name: str | None) -> dict:
        """Make a freshly trained model a ``candidate`` that points at the model active for its name."""
        with self.db.session() as s:
            m = self._model(s, model_id)
            active = self._active_for(s, m.name, exclude_id=m.id)
            m.deployment_status = STATUS_CANDIDATE
            m.previous_model_id = active.id if active is not None else None
            if actor_name:
                u = UserRepository(s).by_username(actor_name)
                m.trained_by = u.id if u is not None else None
            return self._summary(s, m)

    def on_training_complete(self, model_id: str, actor_name: str | None) -> None:
        """Training hook: register the candidate; deploy automatically only when enabled and improved."""
        summary = self.register_candidate(model_id, actor_name)
        if not self.auto_deploy:
            return
        try:
            result = self.evaluate(model_id, None, "system")
            if result["verdict"] == "improved":
                self.deploy(model_id, user_id=None, actor_name="system", automatic=True)
            else:
                log.info("model %s v%s not auto-deployed (verdict %s)", summary["name"], summary["version"],
                         result["verdict"])
        except Exception:
            log.warning("automatic evaluation/deployment failed for %s", model_id, exc_info=True)

    # ------------------------------------------------------------------ read
    def list_models(self, name: str | None = None, status: str | None = None) -> list[dict]:
        with self.db.session() as s:
            rows = list(MLRepository(s).models())
            if name is not None:
                rows = [m for m in rows if m.name == name]
            if status is not None:
                rows = [m for m in rows if _status(m) == status]
            rows.sort(key=lambda m: (m.name, -m.version))
            return [self._summary(s, m) for m in rows]

    def get_model(self, model_id: str) -> dict:
        with self.db.session() as s:
            m = self._model(s, model_id)
            out = self._summary(s, m)
            out["output"] = m.output_json
            out["training_config"] = m.training_config
            out["input_features"] = m.input_features
            return out

    def active_models(self) -> list[dict]:
        with self.db.session() as s:
            rows = [m for m in MLRepository(s).models() if m.deployment_status == STATUS_ACTIVE]
            rows.sort(key=lambda m: m.name)
            return [self._summary(s, m) for m in rows]

    def active_for(self, name: str) -> dict | None:
        with self.db.session() as s:
            m = self._active_for(s, name)
            return self._summary(s, m) if m is not None else None

    # ------------------------------------------------------------------ evaluation
    def store_evaluation(self, model_id: str, ev: Evaluation, *, user_id: str | None,
                         active_model_id: str | None, candidate_version: int | None = None,
                         active_version: int | None = None) -> dict:
        """Persist an evaluation (also the entry point for callers that computed one elsewhere)."""
        with self.db.session() as s:
            m = self._model(s, model_id)
            row = AIEvaluation(
                candidate_model_id=m.id, active_model_id=active_model_id, split_hash=ev.split_hash or "",
                sample_count=int(ev.sample_count),
                metrics_json=as_jsonable({"candidate": ev.candidate_metrics, "active": ev.active_metrics,
                                          "direction": ev.direction, "warnings": ev.warnings,
                                          "candidate_version": candidate_version if candidate_version is not None
                                          else m.version, "active_version": active_version}),
                primary_metric=ev.primary_metric,
                percent_diff=None if ev.percent_diff is None else float(ev.percent_diff),
                tolerance=float(ev.tolerance_pct), verdict=ev.verdict, reason=ev.reason, created_by=user_id)
            MLRepository(s).add_evaluation(row)
            s.flush()
            return self._notification(s, m, row)

    def evaluate(self, model_id: str, user_id: str | None, actor_name: str,
                 tolerance_pct: float | None = None) -> dict:
        """Compare ``model_id`` with the active model of its name and store the result."""
        tol = self.tolerance_pct if tolerance_pct is None else float(tolerance_pct)
        if tol < 0:
            raise ModelRegistryError(422, "invalid_tolerance", "Tolerance must not be negative.")
        with self.db.session() as s:
            m = self._model(s, model_id)
            if _status(m) == STATUS_REJECTED:
                raise ModelRegistryError(409, "model_rejected", "A rejected model cannot be evaluated.")
            cand = self._info(m)
            active = self._active_for(s, m.name, exclude_id=m.id)
            active_info = self._info(active) if active is not None else None
            active_id = active.id if active is not None else None
            active_version = active.version if active is not None else None
        try:
            ev = evaluate_pair(cand, active_info, tol)
        except Exception as exc:
            log.warning("evaluation failed for %s", model_id, exc_info=True)
            raise ModelRegistryError(500, "evaluation_failed", f"Evaluation failed: {type(exc).__name__}") from exc
        result = self.store_evaluation(model_id, ev, user_id=user_id, active_model_id=active_id,
                                       candidate_version=cand.version, active_version=active_version)
        self._record(user_id, actor_name, "events.model_evaluated", "model_evaluate", f"model:{model_id}",
                     {"model": f"{cand.name} v{cand.version}", "verdict": ev.verdict,
                      "percent_diff": ev.percent_diff, "tolerance": tol, "reason": ev.reason},
                     result=ev.verdict, prev=_label_of(cand.name, active_version),
                     new=_label_of(cand.name, cand.version))
        return result

    def comparison(self, model_id: str) -> dict:
        """Latest stored evaluation as a notification payload, or ``available: false`` (Req 27.3)."""
        with self.db.session() as s:
            m = self._model(s, model_id)
            ev = self._latest_evaluation(s, m.id)
            if ev is None:
                return {"available": False, "model_id": m.id, "model_name": m.name, "new_version": m.version,
                        "reason": "not_evaluated", "message": "not available"}
            return self._notification(s, m, ev)

    def evaluations(self, model_id: str, limit: int = 50) -> list[dict]:
        with self.db.session() as s:
            m = self._model(s, model_id)
            return [self._notification(s, m, ev) for ev in MLRepository(s).evaluations(m.id, limit)]

    def _notification(self, s: Session, m: MLModel, ev: AIEvaluation) -> dict:
        """The payload the dashboard shows when an evaluation completes (Requirement 17.7)."""
        meta = ev.metrics_json or {}
        active = s.get(MLModel, ev.active_model_id) if ev.active_model_id else None

        def side(model: MLModel | None, metrics: dict | None) -> dict | None:
            if model is None:
                return None
            out = model.output_json or {}
            return {"model_id": model.id, "version": model.version, "algorithm": model.algorithm,
                    "dataset_id": model.dataset_id, "dataset_sha256": model.dataset_sha256,
                    "n_train": out.get("n_train"), "n_test": out.get("n_test"), "metrics": metrics}

        return {
            "available": True, "evaluation_id": ev.id, "created_at": _iso(ev.created_at),
            "created_by": ev.created_by, "model_name": m.name, "model_id": m.id,
            "previous_version": active.version if active is not None else meta.get("active_version"),
            "new_version": m.version,
            "candidate": side(m, meta.get("candidate")), "active": side(active, meta.get("active")),
            "metrics": {"candidate": meta.get("candidate"), "active": meta.get("active")},
            "sample_counts": {"validation": ev.sample_count,
                              "candidate_training": (m.output_json or {}).get("n_train"),
                              "active_training": (active.output_json or {}).get("n_train") if active else None},
            "primary_metric": ev.primary_metric, "direction": meta.get("direction"),
            "percent_diff": ev.percent_diff, "tolerance_pct": ev.tolerance, "verdict": ev.verdict,
            "reason": ev.reason, "split_hash": ev.split_hash or None, "warnings": list(meta.get("warnings") or []),
            "deployment_status": _status(m),
        }

    # ------------------------------------------------------------------ deployment
    def deploy(self, model_id: str, *, user_id: str | None, actor_name: str, override: bool = False,
               reason: str | None = None, automatic: bool = False) -> dict:
        """Make ``model_id`` the active model of its name (Requirements 18.1-18.5)."""
        reason_text = (reason or "").strip()
        with self.db.session() as s:
            m = self._model(s, model_id)
            if _status(m) == STATUS_REJECTED:
                raise ModelRegistryError(409, "model_rejected", "A rejected model cannot be deployed.")
            if _status(m) == STATUS_ACTIVE:
                raise ModelRegistryError(409, "already_active", "This model is already active.")
            ev = self._latest_evaluation(s, m.id)
            if ev is None:
                raise ModelRegistryError(409, "no_evaluation",
                                         "Evaluate this model before deploying it.", {"model_id": m.id})
            if automatic and ev.verdict != "improved":
                raise ModelRegistryError(409, "auto_deploy_not_allowed",
                                         "Only a model whose verdict is 'improved' is deployed automatically.",
                                         {"verdict": ev.verdict})
            used_override = False
            if ev.verdict == "worse":
                if not override or len(reason_text) < OVERRIDE_REASON_MIN:
                    raise ModelRegistryError(
                        409, "worse_model_requires_override",
                        f"This model measured worse than the active model. Deploying it needs an override "
                        f"flag and a reason of at least {OVERRIDE_REASON_MIN} characters.",
                        {"verdict": ev.verdict, "min_reason_length": OVERRIDE_REASON_MIN})
                used_override = True
            previous = self._active_for(s, m.name, exclude_id=m.id)
            prev_label = _label(previous)
            # One transaction: every other active model of this name is retired, then this one
            # becomes active, so at most one model per name is ever active.
            s.execute(update(MLModel).where(MLModel.name == m.name, MLModel.id != m.id,
                                            MLModel.deployment_status == STATUS_ACTIVE)
                      .values(deployment_status=STATUS_RETIRED))
            m.deployment_status = STATUS_ACTIVE
            if previous is not None:
                m.previous_model_id = previous.id
            s.flush()
            summary = self._summary(s, m)
            label, name, version = _label(m), m.name, m.version
            verdict_value = ev.verdict
        params = {"model": label, "name": name, "version": version, "previous": prev_label,
                  "verdict": verdict_value, "automatic": automatic}
        if used_override:
            params.update({"override": True, "reason": reason_text})
        self._record(user_id, actor_name, "events.model_deployed", "model_deploy", f"model:{model_id}", params,
                     result="deployed_override" if used_override else "deployed", prev=prev_label, new=label,
                     severity="warning" if used_override else "info")
        return summary

    def reject(self, model_id: str, *, user_id: str | None, actor_name: str, reason: str | None = None) -> dict:
        with self.db.session() as s:
            m = self._model(s, model_id)
            if _status(m) == STATUS_ACTIVE:
                raise ModelRegistryError(409, "model_active", "Roll back or replace the active model first.")
            m.deployment_status = STATUS_REJECTED
            s.flush()
            summary, label = self._summary(s, m), _label(m)
        self._record(user_id, actor_name, "events.model_rejected", "model_reject", f"model:{model_id}",
                     {"model": label, "reason": (reason or "")[:300]}, result="rejected", new=label)
        return summary

    def rollback(self, name: str, *, user_id: str | None, actor_name: str) -> dict:
        """Restore the most recent retired model that has a stored evaluation (Requirement 18.6)."""
        with self.db.session() as s:
            current = self._active_for(s, name)
            candidates = [m for m in MLRepository(s).models()
                          if m.name == name and m.deployment_status == STATUS_RETIRED
                          and (current is None or m.version < current.version)
                          and self._latest_evaluation(s, m.id) is not None]
            if not candidates:
                raise ModelRegistryError(409, "no_rollback_target",
                                         "No earlier retired model with a stored evaluation exists.",
                                         {"name": name})
            target = max(candidates, key=lambda m: m.version)
            s.execute(update(MLModel).where(MLModel.name == name, MLModel.id != target.id,
                                            MLModel.deployment_status == STATUS_ACTIVE)
                      .values(deployment_status=STATUS_RETIRED))
            target.deployment_status = STATUS_ACTIVE
            s.flush()
            summary, new_label, prev_label = self._summary(s, target), _label(target), _label(current)
        self._record(user_id, actor_name, "events.model_rolled_back", "model_rollback", f"model:{summary['id']}",
                     {"model": new_label, "name": name, "version": summary["version"], "from": prev_label},
                     result="rolled_back", prev=prev_label, new=new_label, severity="warning")
        return summary

    # ------------------------------------------------------------------ deletion
    def prepare_delete(self, s: Session, m: MLModel) -> None:
        """Detach a model from the registry before its row is deleted (inside the caller's session)."""
        if m.deployment_status == STATUS_ACTIVE:
            raise ModelRegistryError(409, "model_active", "The active model cannot be deleted; roll back first.")
        s.execute(update(MLModel).where(MLModel.previous_model_id == m.id).values(previous_model_id=None))
        s.execute(update(AIEvaluation).where(AIEvaluation.active_model_id == m.id).values(active_model_id=None))
        for ev in s.execute(select(AIEvaluation).where(AIEvaluation.candidate_model_id == m.id)).scalars():
            s.delete(ev)
        s.flush()


def _label_of(name: str, version: int | None) -> str | None:
    return f"{name} v{version}" if version is not None else None
