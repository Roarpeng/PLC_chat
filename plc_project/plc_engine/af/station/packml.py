"""OMAC PackML / AF_UnitModeStateManager deterministic state machine for replay."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MODE_PRODUCTION = 1
MODE_MAINTENANCE = 2
MODE_MANUAL = 3

MODE_NAMES: dict[int, str] = {
    MODE_PRODUCTION: "Production",
    MODE_MAINTENANCE: "Maintenance",
    MODE_MANUAL: "Manual",
}

STATE_CLEARING = 1
STATE_STOPPED = 2
STATE_STARTING = 3
STATE_IDLE = 4
STATE_SUSPENDED = 5
STATE_EXECUTE = 6
STATE_STOPPING = 7
STATE_ABORTING = 8
STATE_ABORTED = 9
STATE_HOLDING = 10
STATE_HELD = 11
STATE_UNHOLDING = 12
STATE_SUSPENDING = 13
STATE_UNSUSPENDING = 14
STATE_RESETTING = 15
STATE_COMPLETING = 16
STATE_COMPLETE = 17

STATE_NAMES: dict[int, str] = {
    STATE_CLEARING: "Clearing",
    STATE_STOPPED: "Stopped",
    STATE_STARTING: "Starting",
    STATE_IDLE: "Idle",
    STATE_SUSPENDED: "Suspended",
    STATE_EXECUTE: "Execute",
    STATE_STOPPING: "Stopping",
    STATE_ABORTING: "Aborting",
    STATE_ABORTED: "Aborted",
    STATE_HOLDING: "Holding",
    STATE_HELD: "Held",
    STATE_UNHOLDING: "Unholding",
    STATE_SUSPENDING: "Suspending",
    STATE_UNSUSPENDING: "Unsuspending",
    STATE_RESETTING: "Resetting",
    STATE_COMPLETING: "Completing",
    STATE_COMPLETE: "Complete",
}


@dataclass
class PackMLStateManager:
    """1:1 behavioral port of AF_UnitModeStateManager.scl."""

    mode: int = MODE_PRODUCTION
    state: int = STATE_STOPPED
    prev_state: int = STATE_STOPPED
    changed: bool = False
    transition_count: int = 0
    state_scans: int = 0

    def step(
        self,
        *,
        mode_request: int = 0,
        enabled_modes: int = 0x000E,
        cmd_reset: bool = False,
        cmd_start: bool = False,
        cmd_stop: bool = False,
        cmd_hold: bool = False,
        cmd_unhold: bool = False,
        cmd_suspend: bool = False,
        cmd_unsuspend: bool = False,
        cmd_abort: bool = False,
        cmd_clear: bool = False,
        sc_clearing: bool = False,
        sc_stopping: bool = False,
        sc_aborting: bool = False,
        sc_resetting: bool = True,
        sc_starting: bool = True,
        sc_holding: bool = True,
        sc_unholding: bool = True,
        sc_suspending: bool = True,
        sc_unsuspending: bool = True,
        sc_execute: bool = False,
        sc_completing: bool = True,
    ) -> dict[str, Any]:
        at_call = self.state

        # Mode switches are only permitted in Stopped, Idle, or Aborted
        if 1 <= mode_request <= 15 and mode_request != self.mode:
            mask = 1 << mode_request
            if (enabled_modes & mask) != 0 and self.state in {
                STATE_STOPPED,
                STATE_IDLE,
                STATE_ABORTED,
            }:
                self.mode = mode_request

        b_reset = bool(cmd_reset)
        b_start = bool(cmd_start)
        b_stop = bool(cmd_stop)
        b_hold = bool(cmd_hold)
        b_unhold = bool(cmd_unhold)
        b_suspend = bool(cmd_suspend)
        b_unsuspend = bool(cmd_unsuspend)
        b_abort = bool(cmd_abort)
        b_clear = bool(cmd_clear)

        s_clearing = bool(sc_clearing)
        s_stopping = bool(sc_stopping)
        s_aborting = bool(sc_aborting)
        s_resetting = bool(sc_resetting)
        s_starting = bool(sc_starting)
        s_holding = bool(sc_holding)
        s_unholding = bool(sc_unholding)
        s_suspending = bool(sc_suspending)
        s_unsuspending = bool(sc_unsuspending)
        s_execute = bool(sc_execute)
        s_completing = bool(sc_completing)

        for _ in range(8):
            before = self.state
            if b_abort and self.state not in {STATE_ABORTING, STATE_ABORTED}:
                self.state = STATE_ABORTING
                b_abort = False
            elif b_stop and self.state not in {
                STATE_STOPPING,
                STATE_STOPPED,
                STATE_ABORTING,
                STATE_ABORTED,
                STATE_CLEARING,
            }:
                self.state = STATE_STOPPING
                b_stop = False
            else:
                if self.state == STATE_CLEARING and s_clearing:
                    self.state = STATE_STOPPED
                    s_clearing = False
                elif self.state == STATE_STOPPED and b_reset:
                    self.state = STATE_RESETTING
                    b_reset = False
                elif self.state == STATE_STARTING and s_starting:
                    self.state = STATE_EXECUTE
                    s_starting = False
                elif self.state == STATE_IDLE and b_start:
                    self.state = STATE_STARTING
                    b_start = False
                elif self.state == STATE_SUSPENDED and b_unsuspend:
                    self.state = STATE_UNSUSPENDING
                    b_unsuspend = False
                elif self.state == STATE_EXECUTE:
                    if b_hold:
                        self.state = STATE_HOLDING
                        b_hold = False
                    elif b_suspend:
                        self.state = STATE_SUSPENDING
                        b_suspend = False
                    elif s_execute:
                        self.state = STATE_COMPLETING
                        s_execute = False
                elif self.state == STATE_STOPPING and s_stopping:
                    self.state = STATE_STOPPED
                    s_stopping = False
                elif self.state == STATE_ABORTING and s_aborting:
                    self.state = STATE_ABORTED
                    s_aborting = False
                elif self.state == STATE_ABORTED and b_clear:
                    self.state = STATE_CLEARING
                    b_clear = False
                elif self.state == STATE_HOLDING and s_holding:
                    self.state = STATE_HELD
                    s_holding = False
                elif self.state == STATE_HELD and b_unhold:
                    self.state = STATE_UNHOLDING
                    b_unhold = False
                elif self.state == STATE_UNHOLDING and s_unholding:
                    self.state = STATE_EXECUTE
                    s_unholding = False
                elif self.state == STATE_SUSPENDING and s_suspending:
                    self.state = STATE_SUSPENDED
                    s_suspending = False
                elif self.state == STATE_UNSUSPENDING and s_unsuspending:
                    self.state = STATE_EXECUTE
                    s_unsuspending = False
                elif self.state == STATE_RESETTING and s_resetting:
                    self.state = STATE_IDLE
                    s_resetting = False
                elif self.state == STATE_COMPLETING and s_completing:
                    self.state = STATE_COMPLETE
                    s_completing = False
                elif self.state == STATE_COMPLETE and b_reset:
                    self.state = STATE_RESETTING
                    b_reset = False
                elif self.state not in STATE_NAMES:
                    self.state = STATE_STOPPED

            if self.state == before:
                break

        if self.state != at_call:
            self.prev_state = at_call
            self.changed = True
            self.transition_count += 1
            self.state_scans = 1
        else:
            self.changed = False
            self.state_scans += 1
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "mode_name": MODE_NAMES.get(self.mode, f"Mode_{self.mode}"),
            "state": self.state,
            "state_name": STATE_NAMES.get(self.state, f"State_{self.state}"),
            "prev_state": self.prev_state,
            "changed": self.changed,
            "transition_count": self.transition_count,
        }


@dataclass
class UnitController:
    """1:1 behavioral port of frame.call_unit_fb coordinating one or more EMs."""

    unit_id: str
    auto_run: bool = True
    stop_enabled: bool = False
    hold_enabled: bool = True
    clear_on_host_reset: bool = True
    enabled_modes: int = 0x000E
    run_inhibit: bool = False
    manager: PackMLStateManager = field(default_factory=PackMLStateManager)

    def tick(
        self,
        em_reports: list[dict[str, Any]],
        *,
        host_edges: dict[str, bool] | None = None,
        hmi: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        edges = host_edges or {}
        cmd = hmi or {}

        linked = [r for r in em_reports if r.get("is_linked", True)]
        all_at_initial = all(bool(r.get("at_initial", False)) for r in linked) if linked else True
        all_at_abort = all(bool(r.get("at_abort_step", False)) for r in linked) if linked else True

        alm_abort = any(bool(r.get("cmd_abort", False)) for r in linked)
        alm_stop = any(bool(r.get("cmd_stop", False)) for r in linked)
        alm_hold = any(bool(r.get("cmd_hold", False)) for r in linked)
        alm_suspend = any(bool(r.get("cmd_suspend", False)) for r in linked)
        em_clear = any(bool(r.get("cmd_clear", False)) for r in linked)

        host_reset = bool(edges.get("Reset", False))
        tmp_abort = bool(cmd.get("cmdAbort", False)) or alm_abort
        tmp_stop = (bool(cmd.get("cmdStop", False)) and (self.stop_enabled or all_at_initial)) or alm_stop
        tmp_hold = (bool(cmd.get("cmdHold", False)) and self.hold_enabled) or alm_hold
        tmp_unhold = bool(cmd.get("cmdUnhold", False)) or host_reset
        tmp_suspend = bool(cmd.get("cmdSuspend", False)) or alm_suspend
        tmp_unsuspend = bool(cmd.get("cmdUnsuspend", False))
        tmp_clear = bool(cmd.get("cmdClear", False)) or em_clear or (
            host_reset and self.clear_on_host_reset
        )

        if tmp_stop:
            self.run_inhibit = True
        if self.manager.state == STATE_STOPPED and (
            host_reset or bool(cmd.get("cmdReset", False)) or bool(cmd.get("cmdStart", False))
        ):
            self.run_inhibit = False

        mode_req = int(cmd.get("modeRequest") or 0)
        tmp_auto = (
            self.auto_run
            and (not self.run_inhibit)
            and self.manager.mode in {MODE_PRODUCTION, MODE_MAINTENANCE}
        )
        tmp_reset = bool(cmd.get("cmdReset", False)) or tmp_auto
        tmp_start = bool(cmd.get("cmdStart", False)) or tmp_auto

        snap = self.manager.step(
            mode_request=mode_req,
            enabled_modes=self.enabled_modes,
            cmd_reset=tmp_reset,
            cmd_start=tmp_start,
            cmd_stop=tmp_stop,
            cmd_hold=tmp_hold,
            cmd_unhold=tmp_unhold,
            cmd_suspend=tmp_suspend,
            cmd_unsuspend=tmp_unsuspend,
            cmd_abort=tmp_abort,
            cmd_clear=tmp_clear,
            sc_clearing=all_at_initial,
            sc_stopping=all_at_initial,
            sc_aborting=all_at_abort,
        )
        return {
            "unit": self.unit_id,
            "run_inhibit": self.run_inhibit,
            **snap,
        }
