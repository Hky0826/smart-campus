"""Unit tests for DoorController DPS (Forced/Held Open), REX, and Tamper sensors."""

from __future__ import annotations

import time

from access_control.facial_recognition.src.hardware.door_controller import (
    DoorAlarmType,
    DoorController,
    DoorMode,
)


def test_dps_forced_open_and_held_open_alarms() -> None:
    events: list[tuple[str, dict]] = []
    ctrl = DoorController(
        pin=17,
        unlock_duration=0.3,
        enabled=True,
        held_open_seconds=0.15,
        alarm_callback=lambda name, details: events.append((name, details)),
    )
    try:
        # 1. Opening door while LOCKED triggers DOOR_FORCED_OPEN immediately
        triggered = ctrl.handle_dps_change(True)
        assert DoorAlarmType.DOOR_FORCED_OPEN.value in triggered
        assert any(e[0] == DoorAlarmType.DOOR_FORCED_OPEN.value for e in events)
        assert "DOOR_FORCED_OPEN" in ctrl.get_state()["active_alarms"]

        # Closing clears active alarms
        ctrl.handle_dps_change(False)
        assert ctrl.get_state()["active_alarms"] == []

        # 2. Authorized unlock -> open -> held open > 0.15s triggers DOOR_HELD_OPEN
        events.clear()
        assert ctrl.unlock(duration=0.5) is True
        assert ctrl.handle_dps_change(True) == []
        time.sleep(0.22)
        assert any(e[0] == DoorAlarmType.DOOR_HELD_OPEN.value for e in events)
        assert "DOOR_HELD_OPEN" in ctrl.get_state()["active_alarms"]

        ctrl.handle_dps_change(False)
        assert ctrl.get_state()["active_alarms"] == []
    finally:
        ctrl.cleanup()


def test_rex_button_egress_and_enclosure_tamper_alarm() -> None:
    events: list[tuple[str, dict]] = []
    ctrl = DoorController(
        pin=17,
        unlock_duration=0.3,
        enabled=True,
        alarm_callback=lambda name, details: events.append((name, details)),
    )
    try:
        # REX button unlocks even if door is in LOCKDOWN (life-safety egress)
        ctrl.set_mode(DoorMode.LOCKDOWN, reason="test")
        assert ctrl.unlock() is False
        assert ctrl.handle_rex_press(duration=0.2) is True
        assert ctrl.is_unlocked

        # Enclosure tamper switch fires ENCLOSURE_TAMPER alarm
        assert ctrl.handle_tamper_trigger(True) is True
        assert any(e[0] == DoorAlarmType.ENCLOSURE_TAMPER.value for e in events)
        assert ctrl.get_state()["tamper_active"] is True

        ctrl.handle_tamper_trigger(False)
        assert ctrl.get_state()["tamper_active"] is False
    finally:
        ctrl.cleanup()
