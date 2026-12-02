"""Unit tests for DoorController override modes and remote WebSocket door commands."""

from __future__ import annotations

import json
import time

import pytest

from access_control.facial_recognition.src.hardware.door_controller import (
    DoorController,
    DoorMode,
    DoorState,
    get_door_controller,
    reset_door_controller,
)
from access_control.facial_recognition.src.sync import EdgeWebSocketClient


def test_door_controller_modes_lockdown_hold_open_and_evacuation() -> None:
    ctrl = DoorController(pin=17, unlock_duration=0.2, enabled=True)
    try:
        assert ctrl.mode == DoorMode.NORMAL
        assert not ctrl.is_unlocked

        # 1. Lockdown blocks normal biometric unlock
        state = ctrl.set_mode(DoorMode.LOCKDOWN, reason="security_incident")
        assert state["mode"] == "LOCKDOWN"
        assert state["state"] == DoorState.LOCKED.value
        assert ctrl.unlock(duration=0.2) is False
        assert not ctrl.is_unlocked

        # Force unlock can still override if explicitly requested
        assert ctrl.unlock(duration=0.2, force=True) is True
        assert ctrl.is_unlocked
        ctrl.lock()

        # 2. Evacuation unlock immediately unlocks and stays open beyond relock timer
        evac = ctrl.set_mode(DoorMode.EVACUATION_UNLOCK, reason="fire_alarm")
        assert evac["mode"] == "EVACUATION_UNLOCK"
        assert evac["state"] == DoorState.UNLOCKED.value
        assert ctrl.is_unlocked
        time.sleep(0.25)
        assert ctrl.is_unlocked

        # 3. Hold Open also keeps door continuously open
        hold = ctrl.set_mode(DoorMode.HOLD_OPEN, reason="open_house")
        assert hold["mode"] == "HOLD_OPEN"
        assert ctrl.is_unlocked

        # 4. Restoring NORMAL immediately relocks the door
        normal = ctrl.set_mode(DoorMode.NORMAL, reason="all_clear")
        assert normal["mode"] == "NORMAL"
        assert normal["state"] == DoorState.LOCKED.value
        assert not ctrl.is_unlocked
    finally:
        ctrl.cleanup()


def test_door_controller_rejects_invalid_mode() -> None:
    ctrl = DoorController(pin=17, unlock_duration=1.0, enabled=True)
    try:
        with pytest.raises(ValueError):
            ctrl.set_mode("INVALID_MODE")
    finally:
        ctrl.cleanup()


def test_edge_ws_handles_remote_unlock_and_set_door_mode() -> None:
    reset_door_controller()
    try:
        ctrl = get_door_controller(pin=17, unlock_duration=5.0, enabled=True)
        ws_client = EdgeWebSocketClient(
            cloud_url="https://campus.internal",
            device_id="gate-01",
            device_secret="a" * 32,
            on_deactivate=lambda _uid: None,
            on_trigger_sync=lambda: None,
        )

        # Remote unlock over WS
        ws_client._handle_message(
            json.dumps(
                {
                    "type": "remote_unlock",
                    "duration_seconds": 3.0,
                    "actor": "sec_admin",
                    "reason": "visitor_buzz_in",
                }
            )
        )
        assert ctrl.is_unlocked

        # Remote lockdown over WS
        ws_client._handle_message(
            json.dumps(
                {
                    "type": "set_door_mode",
                    "mode": "LOCKDOWN",
                    "actor": "sec_admin",
                    "reason": "campus_lockdown",
                }
            )
        )
        assert ctrl.mode == DoorMode.LOCKDOWN
        assert not ctrl.is_unlocked

        # Remote evacuation unlock over WS
        ws_client._handle_message(
            json.dumps(
                {
                    "type": "set_door_mode",
                    "mode": "EVACUATION_UNLOCK",
                    "actor": "sec_admin",
                    "reason": "fire_evac",
                }
            )
        )
        assert ctrl.mode == DoorMode.EVACUATION_UNLOCK
        assert ctrl.is_unlocked
    finally:
        reset_door_controller()
