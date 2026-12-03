# Access Control Edge Kiosk Module (`access_control/`)

Standalone offline-first edge software for Raspberry Pi 5 / CM5 door kiosks. Combines OpenCV **YuNet** (face detection), **SFace** (128D recognition), **MiniFASNet** (anti-spoofing PAD), **ByteTrack**, GPIO door relay & hardware sensor control, **SCQR1** offline QR pass verification, **PipeWire WebRTC AEC** full-duplex voice I/O for Gemini Live, and a native **PySide6 / QML** touchscreen UI.

```text
access_control/
├── .env.example                 Configuration template (optional override; QR pairing saves runtime config outside repo)
├── run.py                       Unified dev launcher (API + QML GUI)
├── deploy/                      Production Raspberry Pi / CM5 systemd appliance installer, units & storage pruner
│   ├── install_pi_appliance.sh  One-shot Pi provisioning (systemd, watchdog, volatile journald, PipeWire AEC, cron)
│   ├── prune_edge_storage.py    Daily synced SQLite log & expired snapshot pruner
│   └── systemd/                 kiosk-face-api.service, kiosk-gui.service, surveillance.service
├── audio_io/                    PipeWire WebRTC AEC (setup_pi_aec.sh), echo canceller, Gemini Live & HTTP audio I/O
├── facial_recognition/          YuNet/SFace/PAD pipeline, offline access policy/schedules, QR pass verifier, door GPIO, sync
│   ├── download_models.sh       Downloads YuNet & SFace ONNX models
│   ├── scripts/download_pad_model.py  Downloads MiniFASNetV2 PAD ONNX model
│   └── src/
│       ├── access_policy.py     Offline RBAC/ABAC, visitor window, grace period, and weekday/hour/holiday schedule engine
│       ├── qr_pass.py           HMAC-SHA256 SCQR1 offline QR access pass verifier
│       ├── hardware/door_controller.py  Relay control, DoorMode (NORMAL/HOLD_OPEN/LOCKDOWN/EVACUATION), DPS/REX/Tamper
│       ├── sync.py              Idle-write-free SQLite sync, WebSocket control channel, remote commands
│       └── api/                 FastAPI local kiosk backend (port 8080 / 8001)
└── ui/access_control_gui/       PySide6 / QML fullscreen kiosk interface (SetupView QR scanner, CameraView, ChatbotView)
```

---

## 1. Production Setup on Raspberry Pi 5 / CM5

### A. System Packages (Debian Bookworm / Raspberry Pi OS 64-bit)
```bash
sudo apt update && sudo apt install -y \
  python3-venv python3-picamera2 python3-gpiozero python3-lgpio \
  alsa-utils pipewire pipewire-audio wireplumber
```

### B. Python Dependencies & ONNX Models
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r access_control/facial_recognition/requirements.txt
pip install -r access_control/audio_io/requirements.txt
pip install -r access_control/ui/access_control_gui/requirements.txt

bash access_control/facial_recognition/download_models.sh
python access_control/facial_recognition/scripts/download_pad_model.py
```

### C. Install Unattended Appliance Services
```bash
sudo ./access_control/deploy/install_pi_appliance.sh --mode kiosk
```
This configures:
- `kiosk-face-api.service` and `kiosk-gui.service` (`Restart=always`)
- Volatile RAM-capped `journald` (`RuntimeMaxUse=64M`) to prevent eMMC/SD flash wear
- 15-second hardware watchdog for automatic recovery
- PipeWire WebRTC AEC (`access_control/audio_io/setup_pi_aec.sh`)
- Daily local SQLite synced-log & snapshot pruning (`prune_edge_storage.py`)

### D. Pair with the Central Server
1. In the Admin Dashboard, go to **Edge Devices → Add Device → Pair / QR**.
2. On first boot, the kiosk opens `SetupView.qml` with a live QR scanner—hold the dashboard QR code in front of the camera.
3. Runtime credentials are saved outside the repository at `~/.smart-campus-edge/device_runtime.env` and the device connects immediately over WebSocket.

---

## 2. Local Development Quick Start

```bash
# Run both local API and PySide6 QML GUI together
python access_control/run.py

# Or run individually:
python access_control/run.py api
python access_control/run.py gui
```

---

## 3. Hardware Wiring (Raspberry Pi 5 / CM5)

### CSI Camera (Sony IMX219)
1. Connect ribbon cable to `CAM0` or `CAM1` (contacts facing HDMI ports on Pi 5).
2. Verify detection: `rpicam-hello --list-cameras`.
3. Keep `EDGE_CAMERA=auto` (auto-detects CSI IMX219 first, falls back to USB/V4L2).

### Magnetic Door Lock Relay (Fail-Safe)
| Relay Pin | Pi 5 Header Pin | Function |
| :--- | :--- | :--- |
| **VCC** | Pin 2 or 4 | 5V power |
| **GND** | Pin 6 or 9 | Ground |
| **IN / Signal** | Pin 11 | BCM GPIO 17 (open-drain active-low by default) |

- Power Supply (+) → Relay **`COM`**; Relay **`NC`** → Maglock (+); Power Supply (-) → Maglock (-).
- Hardware alarms (`DOOR_FORCED_OPEN`, `DOOR_HELD_OPEN`, `ENCLOSURE_TAMPER`) and `REX` egress handlers are supported in `DoorController` (`src/hardware/door_controller.py`).

### Key Environment Overrides (`access_control/.env`)
| Variable | Default | Description |
| :--- | :--- | :--- |
| `EDGE_CAMERA` | `auto` | `auto`, `csi`, `/dev/video*`, `0`, or RTSP URL |
| `EDGE_DOOR_RELAY_ENABLED` | `true` | Enable GPIO relay output |
| `EDGE_DOOR_RELAY_PIN` | `17` | BCM GPIO pin for relay |
| `EDGE_DOOR_UNLOCK_DURATION_SECONDS` | `5.0` | Default momentary unlock hold duration |
| `EDGE_ACCESS_PAD_REQUIRED` | `true` (prod) | Require MiniFASNet anti-spoofing before unlock |
| `EDGE_ACCESS_MAX_POLICY_AGE_SECONDS` | `86400` (via cloud) | Per-door offline grace period (managed in Dashboard) |
| `EDGE_ALLOW_REMOTE_REBOOT` | `false` | Opt-in flag allowing dashboard `reboot` command over WS |

---

## 4. Automated Tests

```bash
pytest access_control/facial_recognition/tests -v
```
