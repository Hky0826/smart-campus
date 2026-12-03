# Native Edge Access-Control GUI (`access_control/ui/access_control_gui/`)

PySide6 / QML touchscreen kiosk application (designed for 800×480+ wall-mounted displays on Raspberry Pi 5 / CM5). Acts as a pure presentation layer over the local FastAPI kiosk backend (`access_control/facial_recognition/src/api/main.py`).

## Key Views & Controllers

| QML View | Purpose |
| :--- | :--- |
| `qml/Main.qml` | Root shell and state router |
| `qml/SetupView.qml` | First-run guided setup with live QR camera scanner for dashboard device pairing |
| `qml/CameraView.qml` | Live camera preview, face bounding boxes, and face-aware auto-exposure |
| `qml/AccessOverlay.qml` / `AccessResultOverlay.qml` | Granted / Denied / Spoofing door feedback overlays |
| `qml/ChatbotView.qml` | Full-duplex Gemini Live voice assistant, STT/TTS chat bubbles, citations, and indoor floorplan wayfinding viewer |
| `qml/SessionLockedOverlay.qml` | Auto-locks chat when verified owner leaves the frame |
| `qml/DeviceStatusBar.qml` / `OfflineView.qml` | Live sync status and offline fallback UI |

---

## Installation & Running

### 1. Install Dependencies
```bash
pip install -r access_control/facial_recognition/requirements.txt
pip install -r access_control/audio_io/requirements.txt
pip install -r access_control/ui/access_control_gui/requirements.txt
sudo apt update && sudo apt install -y alsa-utils
```

### 2. Start Backend & GUI
- **Combined dev launcher**:
  ```bash
  python access_control/run.py
  ```
- **Production on Raspberry Pi / CM5**:
  Installed automatically via `sudo ./access_control/deploy/install_pi_appliance.sh --mode kiosk`, which configures `kiosk-face-api.service` (system unit) and `kiosk-gui.service` (user Wayland unit).
- **Manual GUI launch**:
  ```bash
  export EDGE_GUI_API_BASE_URL=http://127.0.0.1:8001
  python3 -m access_control.ui.access_control_gui.main
  ```

---

## Key Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `EDGE_GUI_API_BASE_URL` | `http://127.0.0.1:8080` | Local edge FastAPI base URL (`http://127.0.0.1:8001` under systemd) |
| `EDGE_GUI_CAMERA` | `auto` | `auto` (CSI IMX219 first, then V4L2), `csi`, `/dev/video*`, `0`, or RTSP URL |
| `EDGE_GUI_CAMERA_FRAME_INTERVAL_MS` | `500` | Frame submission cadence (ms) |
| `EDGE_GUI_LIVE_ENABLED` | `true` | Enable Gemini Live full-duplex voice mode in `ChatbotView.qml` |
| `EDGE_GUI_QPA_PLATFORM` | `wayland` | Qt platform plugin (`wayland` or `xcb`) |

### Camera Troubleshooting on Linux
- List devices: `ls -l /dev/video*` or `rpicam-hello --list-cameras`
- Check if another process holds the camera: `sudo fuser -v /dev/video0`
- If MJPG prints corrupt JPEG frames on USB webcams, try `export EDGE_GUI_CAMERA_FOURCC=YUYV` or `NONE`.
