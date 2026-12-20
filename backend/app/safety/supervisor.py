"""Safety_Supervisor: the single gate every actuator command passes (Requirement 22).

User adjustments, AI recommendations and the Feedback_Loop all call ``evaluate`` before a
command is dispatched; the Supervisor has final authority and no command can bypass it.
It wraps the deterministic interlocks (``check_command_detailed``) and adds the checks the
interlocks do not know about: minimum interval between commands (rate of change), sensor
data freshness and reliability, and the simulated-only rule for automatic feedback.

Outcomes
--------
``accepted``            no check failed; ``applied`` equals the request.
``modified_by_safety``  only the allowed range and/or the maximum change per command were
                        violated and the caller allowed clamping; ``applied`` is the nearest
                        value that is in range and within one step of the current setting.
``rejected``            any other violation; nothing is dispatched.

Safe state
----------
``safe_state_plan`` decides what to do with one actuator when the system goes safe, from its
configured ``safe_state_policy``: ``set_value`` commands the configured safe value (only when it
is configured, and for physical actuators verified), ``hold`` keeps the last applied value and
sends no command. A pump stopping is *not* assumed safe: with the default ``set_value`` policy
the safe value must be configured explicitly, otherwise the plan is ``blocked``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.config.schema import ActuatorDef, SystemConfig
from app.safety.interlocks import (
    MAX_CHANGE_EXCEEDED,
    OUT_OF_RANGE,
    Violation,
    check_command_detailed,
    check_safe_state_command_detailed,
)

ACCEPTED, REJECTED, MODIFIED = "accepted", "rejected", "modified_by_safety"
ORIGINS = ("user", "ai_recommended", "automatic", "safety")

# Violation codes added by the Supervisor.
RATE_LIMITED = "RATE_LIMITED"
STALE_DATA = "STALE_DATA"
MISSING_DATA = "MISSING_DATA"
SENSOR_DISAGREEMENT = "SENSOR_DISAGREEMENT"
SENSOR_UNRELIABLE = "SENSOR_UNRELIABLE"
AUTOMATIC_NOT_SIMULATED = "AUTOMATIC_NOT_SIMULATED"

CLAMPABLE = frozenset({OUT_OF_RANGE, MAX_CHANGE_EXCEEDED})


@dataclass
class SafetyContext:
    cfg: SystemConfig
    mode: str
    actuator: ActuatorDef | None
    current_value: float | None
    estop_active: bool = False
    fault_active: bool = False
    actuator_busy: bool = False
    automatic: bool = False                     # interlock semantics: not a manual command
    min_interval_s: float | None = None
    seconds_since_last_command: float | None = None
    data_violations: list[Violation] = field(default_factory=list)  # freshness / reliability
    feedback_automatic: bool = False            # automatic feedback: simulated actuators only


@dataclass
class SafetyOutcome:
    outcome: str                                 # accepted | rejected | modified_by_safety
    requested: float
    applied: float | None
    violations: list[Violation] = field(default_factory=list)

    @property
    def codes(self) -> list[str]:
        return [v.code for v in self.violations]

    @property
    def messages(self) -> list[str]:
        return [v.message for v in self.violations]

    @property
    def dispatch(self) -> bool:
        return self.outcome != REJECTED and self.applied is not None

    def to_dict(self) -> dict:
        return {"outcome": self.outcome, "requested": self.requested, "applied": self.applied,
                "codes": self.codes, "violations": [v.to_dict() for v in self.violations]}


@dataclass
class SafeStatePlan:
    actuator_id: str
    action: str                                  # command | hold | blocked
    value: float | None = None
    violations: list[Violation] = field(default_factory=list)

    @property
    def messages(self) -> list[str]:
        return [v.message for v in self.violations]


class SafetySupervisor:
    def violations(self, ctx: SafetyContext, value: float, origin: str) -> list[Violation]:
        found = check_command_detailed(ctx.cfg, ctx.mode, ctx.actuator, value, ctx.current_value,
                                       ctx.estop_active, ctx.fault_active, ctx.actuator_busy, ctx.automatic)
        if ctx.actuator is not None:
            if (ctx.min_interval_s and ctx.seconds_since_last_command is not None
                    and ctx.seconds_since_last_command < ctx.min_interval_s):
                found.append(Violation(
                    RATE_LIMITED,
                    f"last command {ctx.seconds_since_last_command:.0f}s ago (minimum {ctx.min_interval_s:.0f}s)",
                    {"actuator": ctx.actuator.actuator_id, "since_s": ctx.seconds_since_last_command,
                     "min_interval_s": ctx.min_interval_s}))
            if ctx.feedback_automatic and origin == "automatic":
                device = ctx.cfg.device(ctx.actuator.device_id)
                if not (device and device.simulated):
                    found.append(Violation(AUTOMATIC_NOT_SIMULATED,
                                           "automatic feedback is allowed only for simulated actuators",
                                           {"actuator": ctx.actuator.actuator_id}))
        found.extend(ctx.data_violations)
        return found

    def evaluate(self, ctx: SafetyContext, value: float, *, origin: str = "user",
                 allow_clamp: bool = False) -> SafetyOutcome:
        """Accept, clamp or reject one command (Requirement 22.1-22.4, Property 24)."""
        found = self.violations(ctx, value, origin)
        if not found:
            return SafetyOutcome(ACCEPTED, value, value)
        if allow_clamp and all(v.code in CLAMPABLE for v in found):
            clamped = self._clamp(ctx, value)
            if clamped is not None:
                again = self.violations(ctx, clamped, origin)
                if not again:
                    return SafetyOutcome(MODIFIED, value, clamped, found)
        return SafetyOutcome(REJECTED, value, None, found)

    @staticmethod
    def _clamp(ctx: SafetyContext, value: float) -> float | None:
        a = ctx.actuator
        if (a is None or not math.isfinite(value) or a.allowed_min is None or a.allowed_max is None
                or a.max_change_per_command is None or ctx.current_value is None):
            return None
        lo = max(a.allowed_min, ctx.current_value - a.max_change_per_command)
        hi = min(a.allowed_max, ctx.current_value + a.max_change_per_command)
        if lo > hi:
            return None
        return min(hi, max(lo, value))

    def safe_state_plan(self, cfg: SystemConfig, actuator: ActuatorDef) -> SafeStatePlan:
        """What to do with one actuator on entering a safe state (Requirements 22.5-22.7)."""
        if actuator.safe_state_policy == "hold":
            return SafeStatePlan(actuator.actuator_id, "hold")
        problems = check_safe_state_command_detailed(cfg, actuator)
        if problems:
            return SafeStatePlan(actuator.actuator_id, "blocked", violations=problems)
        return SafeStatePlan(actuator.actuator_id, "command", float(actuator.safe_state))
