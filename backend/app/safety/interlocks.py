"""Command interlocks.

`check_command` returns a list of violations; an empty list means the command may
be dispatched. Manual override goes through the same checks, so it cannot bypass
hard limits. Emergency-stop safe-state commands use `check_safe_state_command`.

Every check has a machine-readable ``code`` and parameters in addition to the English
message (Requirement 22.8). ``check_command_detailed`` returns `Violation` objects;
``check_command`` keeps returning the English messages for existing callers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.config.schema import ActuatorDef, SystemConfig, physical_actuator_blockers

# Machine-readable violation codes.
ESTOP_ACTIVE = "ESTOP_ACTIVE"
FAULT_ACTIVE = "FAULT_ACTIVE"
MONITORING_MODE = "MONITORING_MODE"
MANUAL_MODE_AUTOMATIC = "MANUAL_MODE_AUTOMATIC"
UNKNOWN_ACTUATOR = "UNKNOWN_ACTUATOR"
PHYSICAL_IN_SIMULATION = "PHYSICAL_IN_SIMULATION"
ACTUATOR_DISABLED = "ACTUATOR_DISABLED"
PHYSICAL_BLOCKER = "PHYSICAL_ACTUATOR_BLOCKER"
AUTOMATIC_PHYSICAL_DISABLED = "AUTOMATIC_PHYSICAL_DISABLED"
DEMO_ONLY_PHYSICAL = "DEMO_ONLY_PHYSICAL"
NOT_FINITE = "VALUE_NOT_FINITE"
RANGE_NOT_CONFIGURED = "RANGE_NOT_CONFIGURED"
OUT_OF_RANGE = "OUT_OF_RANGE"
MAX_CHANGE_NOT_CONFIGURED = "MAX_CHANGE_NOT_CONFIGURED"
CURRENT_UNKNOWN = "CURRENT_VALUE_UNKNOWN"
MAX_CHANGE_EXCEEDED = "MAX_CHANGE_EXCEEDED"
ACTUATOR_BUSY = "ACTUATOR_BUSY"
SAFE_STATE_NOT_CONFIGURED = "SAFE_STATE_NOT_CONFIGURED"
SAFE_STATE_NOT_VERIFIED = "SAFE_STATE_NOT_VERIFIED"


@dataclass(frozen=True)
class Violation:
    code: str
    message: str
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "params": dict(self.params)}


def check_command_detailed(
    cfg: SystemConfig,
    mode: str,
    actuator: ActuatorDef | None,
    value: float,
    current_value: float | None,
    estop_active: bool,
    fault_active: bool,
    actuator_busy: bool,
    automatic: bool,
) -> list[Violation]:
    v: list[Violation] = []

    def add(code: str, message: str, **params) -> None:
        v.append(Violation(code, message, params))

    if estop_active:
        add(ESTOP_ACTIVE, "emergency stop is active")
    if fault_active:
        add(FAULT_ACTIVE, "control is in FAULT; reset the fault first")
    if mode == "monitoring":
        add(MONITORING_MODE, "monitoring-only mode does not send actuator commands")
    if automatic and mode == "manual":
        add(MANUAL_MODE_AUTOMATIC, "manual mode does not allow automatic commands")
    if actuator is None:
        add(UNKNOWN_ACTUATOR, "unknown actuator")
        return v
    aid = actuator.actuator_id
    device = cfg.device(actuator.device_id)
    simulated = bool(device and device.simulated)
    if mode == "simulation" and not simulated:
        add(PHYSICAL_IN_SIMULATION, f"{aid} is a physical actuator; blocked in simulation mode", actuator=aid)
    if not actuator.enabled:
        add(ACTUATOR_DISABLED, f"{aid} is disabled in configuration", actuator=aid)
    if not simulated:
        for b in physical_actuator_blockers(actuator):
            if "disabled" not in b:
                add(PHYSICAL_BLOCKER, b, actuator=aid)
        if automatic and not cfg.control.automatic_control_enabled:
            add(AUTOMATIC_PHYSICAL_DISABLED, "automatic control of physical actuators is disabled")
        if automatic and cfg.experiment_profile.demo_only:
            add(DEMO_ONLY_PHYSICAL, "demo-only profile cannot drive physical actuators")
    if not math.isfinite(value):
        add(NOT_FINITE, "command value is not a finite number")
        return v
    if actuator.allowed_min is None or actuator.allowed_max is None:
        add(RANGE_NOT_CONFIGURED, f"{aid} allowed range is NOT CONFIGURED", actuator=aid)
    elif not (actuator.allowed_min <= value <= actuator.allowed_max):
        add(OUT_OF_RANGE, f"value {value:g} outside allowed range [{actuator.allowed_min:g}, {actuator.allowed_max:g}]",
            actuator=aid, value=value, allowed_min=actuator.allowed_min, allowed_max=actuator.allowed_max)
    if actuator.max_change_per_command is None:
        add(MAX_CHANGE_NOT_CONFIGURED, f"{aid} max_change_per_command is NOT CONFIGURED", actuator=aid)
    elif current_value is None:
        add(CURRENT_UNKNOWN, f"{aid} current setting unknown; cannot verify max change", actuator=aid)
    elif abs(value - current_value) > actuator.max_change_per_command + 1e-9:
        add(MAX_CHANGE_EXCEEDED,
            f"change {value - current_value:+g} exceeds max {actuator.max_change_per_command:g} per command",
            actuator=aid, change=value - current_value, max_change=actuator.max_change_per_command)
    if actuator_busy:
        add(ACTUATOR_BUSY, f"{aid} already has a command in flight", actuator=aid)
    return v


def check_command(
    cfg: SystemConfig,
    mode: str,
    actuator: ActuatorDef | None,
    value: float,
    current_value: float | None,
    estop_active: bool,
    fault_active: bool,
    actuator_busy: bool,
    automatic: bool,
) -> list[str]:
    return [x.message for x in check_command_detailed(cfg, mode, actuator, value, current_value, estop_active,
                                                      fault_active, actuator_busy, automatic)]


def check_safe_state_command_detailed(cfg: SystemConfig, actuator: ActuatorDef) -> list[Violation]:
    v: list[Violation] = []
    if actuator.safe_state is None:
        v.append(Violation(SAFE_STATE_NOT_CONFIGURED, f"{actuator.actuator_id} safe state is NOT CONFIGURED",
                           {"actuator": actuator.actuator_id}))
    device = cfg.device(actuator.device_id)
    if not (device and device.simulated) and not actuator.safe_state_verified:
        v.append(Violation(SAFE_STATE_NOT_VERIFIED, f"{actuator.actuator_id} safe state is not physically verified",
                           {"actuator": actuator.actuator_id}))
    return v


def check_safe_state_command(cfg: SystemConfig, actuator: ActuatorDef) -> list[str]:
    return [x.message for x in check_safe_state_command_detailed(cfg, actuator)]
