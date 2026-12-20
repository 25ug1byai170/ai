"""Rule-based decision engine.

Turns validated measurements (and, optionally, the forecast) into a *proposed*
actuator setting with a recorded reason, evidence, expected effect and
uncertainty. It never actuates; proposals still pass the safety interlocks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.config.schema import ActuatorDef, ControlRule, MeasurementDef, MeasurementTarget


@dataclass
class Decision:
    action: str                      # "propose" | "none"
    reason: str
    rule_id: str
    proposed_value: float | None = None
    current_value: float | None = None
    expected_effect: str = ""
    uncertainty: str = ""
    evidence: dict = field(default_factory=dict)
    alert: tuple[str, str, str] | None = None   # (code, severity, message)
    code: str = "NO_ACTION"                     # machine-readable outcome, e.g. WITHIN_TOLERANCE, PROPOSE


def evaluate_rule(
    rule: ControlRule,
    measurement: MeasurementDef,
    target: MeasurementTarget | None,
    actuator: ActuatorDef,
    current_value: float | None,
    stats: dict,
    prediction: dict | None,
    seconds_since_last_action: float | None,
) -> Decision:
    unit = measurement.unit
    p = measurement.precision

    def none(reason: str, alert: tuple[str, str, str] | None = None, code: str | None = None, **evidence) -> Decision:
        return Decision("none", reason, rule.rule_id, current_value=current_value, evidence=evidence, alert=alert,
                        code=code or (alert[0] if alert else "NO_ACTION"))

    if not rule.enabled:
        return none("rule disabled", code="RULE_DISABLED")
    if target is None:
        return none(f"no approved target configured for {measurement.measurement_key}", code="NO_TARGET")
    if current_value is None or not math.isfinite(current_value):
        return none(f"current setting of {actuator.actuator_id} is unknown",
                    ("ACTUATOR_STATE_UNKNOWN", "warning",
                     f"{actuator.display_name}: current setting unknown; no automatic action"))
    if actuator.allowed_min is None or actuator.allowed_max is None or actuator.max_change_per_command is None:
        return none(f"{actuator.actuator_id} limits are NOT CONFIGURED", code="LIMITS_NOT_CONFIGURED")

    count = stats.get("count", 0)
    age = stats.get("latest_age_s")
    if age is None or age > measurement.stale_after_seconds:
        return none("input data are stale or missing" + (f" (last reading {age:.0f}s ago)" if age else ""),
                    ("STALE_DATA_BLOCKED_CONTROL", "warning",
                     f"{measurement.display_name}: stale data, automatic control paused"))
    if count < rule.min_points:
        return none(f"insufficient fresh data ({count} of {rule.min_points} readings)",
                    ("INSUFFICIENT_DATA", "warning",
                     f"{measurement.display_name}: not enough fresh readings for a control decision"))
    quality = float(stats.get("completeness", 0.0))
    if quality < rule.min_data_quality:
        return none(f"data quality {quality:.2f} below {rule.min_data_quality}",
                    ("LOW_DATA_QUALITY", "warning",
                     f"{measurement.display_name}: data quality {quality:.0%}, no automatic action"))
    if stats.get("disagreement"):
        return none("sensors disagree",
                    ("SENSOR_DISAGREEMENT_BLOCKED_CONTROL", "warning",
                     f"{measurement.display_name}: sensors disagree, no automatic action"))

    observed = stats.get("mean")
    basis_value = observed
    basis_label = f"mean over {rule.observation_window_s:.0f}s"
    if rule.use_prediction:
        if not prediction or prediction.get("value") is None:
            return none("forecast unavailable", ("PREDICTION_UNAVAILABLE", "warning",
                                                 f"{measurement.display_name}: forecast unavailable"))
        if float(prediction.get("quality", 0.0)) < rule.min_data_quality:
            return none("forecast quality too low", ("LOW_PREDICTION_QUALITY", "warning",
                                                     f"{measurement.display_name}: forecast quality too low"))
        basis_value = float(prediction["value"])
        basis_label = f"forecast +{prediction.get('horizon_s', 0):.0f}s ({prediction.get('model_id')})"

    error = float(basis_value) - target.target
    evidence = {
        "target": target.target, "tolerance": target.tolerance, "target_basis": target.basis,
        "observed_mean": observed, "latest": stats.get("latest"), "points": count,
        "window_s": rule.observation_window_s, "data_quality": quality, "decision_basis": basis_label,
        "decision_value": basis_value, "error": error, "prediction": prediction,
        "rule_basis": rule.basis, "gain": rule.actuator_change_per_unit_error,
        "limits": {"min": actuator.allowed_min, "max": actuator.allowed_max,
                   "max_step": actuator.max_change_per_command, "basis": actuator.limits_basis},
    }
    if abs(error) <= target.tolerance:
        return none(f"{measurement.display_name} within tolerance ({error:+.{p}f} {unit})", code="WITHIN_TOLERANCE",
                    **evidence)
    if seconds_since_last_action is not None and seconds_since_last_action < rule.min_interval_s:
        return none(f"rate limited: last adjustment {seconds_since_last_action:.0f}s ago "
                    f"(minimum {rule.min_interval_s:.0f}s)", code="RATE_LIMITED", **evidence)

    # Direction that moves the measurement toward the target.
    direction = -math.copysign(1.0, error)
    if rule.response == "increase_lowers":
        direction = -direction
    step = min(abs(error) * rule.actuator_change_per_unit_error, actuator.max_change_per_command)
    proposed = min(actuator.allowed_max, max(actuator.allowed_min, current_value + direction * step))
    if abs(proposed - current_value) < 1e-9:
        return none(f"{actuator.actuator_id} already at its limit",
                    ("ACTUATOR_AT_LIMIT", "warning",
                     f"{actuator.display_name} at configured limit; {measurement.display_name} still "
                     f"{'above' if error > 0 else 'below'} target"), **evidence)

    evidence["step"] = proposed - current_value
    side = "above" if error > 0 else "below"
    reason = (
        f"{measurement.display_name} {basis_label} is {basis_value:.{p}f} {unit}, "
        f"{abs(error):.{p}f} {unit} {side} target {target.target:.{p}f} ± {target.tolerance} {unit}. "
        f"Proposing {actuator.display_name} {current_value:g} → {proposed:g} {actuator.command_units} "
        f"(max step {actuator.max_change_per_command:g})."
    )
    expected = (f"{measurement.display_name} should move toward {target.target:.{p}f} {unit} "
                f"within {rule.verify_window_s:.0f}s (≥{rule.min_improvement_fraction:.0%} error reduction).")
    uncertainty = (f"Rule '{rule.rule_id}' ({rule.basis}); data quality {quality:.0%}; "
                   f"{count} readings; target basis: {target.basis}.")
    return Decision("propose", reason, rule.rule_id, proposed_value=proposed, current_value=current_value,
                    expected_effect=expected, uncertainty=uncertainty, evidence=evidence, code="PROPOSE")


# ---------------------------------------------------------------------------------------------
# Graded closed-loop decisions (Requirements 20 and 21). Pure functions, no I/O: the control
# service feeds them readings and applies the result; the Safety_Supervisor still has the
# final say over every command.
# ---------------------------------------------------------------------------------------------
NORMAL, WARNING, CRITICAL = "NORMAL", "WARNING", "CRITICAL"
STATUS_RANK = {NORMAL: 0, WARNING: 1, CRITICAL: 2}
LEVELS = ("none", "minor", "corrective", "warning", "critical", "pause", "stop")


@dataclass(frozen=True)
class Thresholds:
    warning_low: float
    warning_high: float
    critical_low: float
    critical_high: float


def _thresholds(t) -> Thresholds:
    if isinstance(t, Thresholds):
        return t
    return Thresholds(float(t["warning_low"]), float(t["warning_high"]),
                      float(t["critical_low"]), float(t["critical_high"]))


def classify(value: float, thresholds) -> str:
    """Parameter_Status of one reading (Requirement 20.1, Property 25).

    ``CRITICAL`` at or beyond a critical threshold, ``WARNING`` strictly beyond a warning
    threshold but short of the critical one, otherwise ``NORMAL`` (the warning limits
    themselves are still inside the normal zone).
    """
    if not math.isfinite(value):
        raise ValueError("value must be a finite number")
    t = _thresholds(thresholds)
    if value <= t.critical_low or value >= t.critical_high:
        return CRITICAL
    if value < t.warning_low or value > t.warning_high:
        return WARNING
    return NORMAL


def relative_deviation(value: float, target: float, thresholds) -> float:
    """|value - target| as a fraction of the distance from the target to the warning limit on
    the same side, so deviations of different parameters are comparable (Requirement 21.1)."""
    t = _thresholds(thresholds)
    side = (t.warning_high - target) if value >= target else (target - t.warning_low)
    return abs(value - target) / max(side, 1e-12)


@dataclass(frozen=True)
class LevelDecision:
    level: str            # one of LEVELS
    status: str           # NORMAL | WARNING | CRITICAL
    deviation: float      # value - target
    step: float           # bound on the actuator change this decision allows (actuator units, >= 0)
    code: str             # machine-readable reason


def decide_level(
    value: float,
    target: float,
    thresholds,
    *,
    deadband: float,
    minor_step: float,
    max_step: float,
    gain_per_unit: float = 1.0,
    has_actuator: bool = True,
    retries_exhausted: bool = False,
    critical_elapsed_s: float | None = None,
    critical_hold_s: float = 0.0,
) -> LevelDecision:
    """Graded Decision_Level for one parameter (Requirements 20.2-20.8, 21.5, Property 26).

    * CRITICAL: ``stop`` when retries are exhausted, ``pause`` after the hold time, else ``critical``.
    * within the deadband: ``none``;
    * WARNING: ``corrective`` (step <= ``max_step``), or ``warning`` (no command) when there is no
      actuator or the retries are exhausted;
    * NORMAL outside the deadband: ``minor`` (step <= ``minor_step``), ``none`` without an actuator,
      ``warning`` once the retries are exhausted.
    """
    status = classify(value, thresholds)
    deviation = value - target
    magnitude = abs(deviation) * max(gain_per_unit, 0.0)

    def step_for(cap: float) -> float:
        return max(0.0, min(magnitude, cap))

    if status == CRITICAL:
        if retries_exhausted:
            return LevelDecision("stop", status, deviation, 0.0, "RETRIES_EXHAUSTED_CRITICAL")
        if critical_elapsed_s is not None and critical_elapsed_s > critical_hold_s:
            return LevelDecision("pause", status, deviation, 0.0, "CRITICAL_HOLD_EXCEEDED")
        return LevelDecision("critical", status, deviation, step_for(max_step) if has_actuator else 0.0,
                             "CRITICAL" if has_actuator else "CRITICAL_NO_ACTUATOR")
    if abs(deviation) <= deadband:
        return LevelDecision("none", status, deviation, 0.0, "WITHIN_DEADBAND")
    if status == WARNING:
        if not has_actuator:
            return LevelDecision("warning", status, deviation, 0.0, "NO_ACTUATOR")
        if retries_exhausted:
            return LevelDecision("warning", status, deviation, 0.0, "RETRIES_EXHAUSTED")
        return LevelDecision("corrective", status, deviation, step_for(max_step), "CORRECTIVE")
    if not has_actuator:
        return LevelDecision("none", status, deviation, 0.0, "NO_ACTUATOR")
    if retries_exhausted:
        return LevelDecision("warning", status, deviation, 0.0, "RETRIES_EXHAUSTED")
    return LevelDecision("minor", status, deviation, step_for(minor_step), "MINOR")


@dataclass(frozen=True)
class Candidate:
    key: str
    status: str
    relative_deviation: float


def select_next(candidates: list[Candidate]) -> Candidate | None:
    """Parameter to correct next: most severe status, then largest relative deviation; ties keep
    the earlier candidate so the choice is deterministic (Requirement 21.1, Property 27)."""
    best: Candidate | None = None
    for c in candidates:
        if best is None or (STATUS_RANK[c.status], c.relative_deviation) > \
                (STATUS_RANK[best.status], best.relative_deviation):
            best = c
    return best


@dataclass(frozen=True)
class RetryOutcome:
    retries: int
    exhausted: bool
    action: str           # reset | retry | warning | stop


def advance_retry(retries: int, max_retries: int, verified: bool, critical: bool) -> RetryOutcome:
    """Retry bookkeeping after one verification (Requirements 21.4-21.6, Property 28).

    Success resets the count. A failure adds one, capped at ``max_retries``; reaching the cap
    means ``stop`` while the parameter is CRITICAL and ``warning`` otherwise.
    """
    if verified:
        return RetryOutcome(0, False, "reset")
    n = min(max(0, retries) + 1, max_retries)
    if n < max_retries:
        return RetryOutcome(n, False, "retry")
    return RetryOutcome(n, True, "stop" if critical else "warning")


def needs_confirmation(previous: float, requested: float, significant_change: float | None) -> bool:
    """True when an unconfirmed adjustment must be answered with 428 (Requirement 14.2, Property 23)."""
    if significant_change is None:
        return False
    return abs(requested - previous) > significant_change


def verify_response(error_before: float, error_after: float | None, tolerance: float,
                    min_improvement_fraction: float) -> tuple[bool, str]:
    if error_after is None:
        return False, "no fresh readings after the command"
    if abs(error_after) <= tolerance:
        return True, f"within tolerance after command (error {error_after:+.3f})"
    if abs(error_before) <= 1e-12:
        return False, "error before command was zero"
    improvement = (abs(error_before) - abs(error_after)) / abs(error_before)
    if improvement >= min_improvement_fraction:
        return True, f"error reduced by {improvement:.0%}"
    return False, (f"unexpected response: error {error_before:+.3f} → {error_after:+.3f} "
                   f"({improvement:.0%} improvement, required {min_improvement_fraction:.0%})")
