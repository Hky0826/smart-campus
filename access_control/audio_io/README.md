# Edge Audio I/O & PipeWire WebRTC AEC (`access_control/audio_io/`)

Full-duplex audio capture, acoustic echo cancellation (AEC), barge-in gating, and speaker playback for the Smart Campus voice kiosk. Supports **Gemini Live WebSocket streaming** (16 kHz mono mic input, 24 kHz mono speaker output) with automatic fallback to HTTP audio RAG (`/api/chatbot/chat/audio`).

There is **no local STT or TTS**—all speech understanding, RAG retrieval, and speech synthesis run on the central server.

---

## Folder Contents

```text
access_control/audio_io/
├── config.py                     Environment-driven runtime settings (AudioIOConfig)
├── recorder.py                   16 kHz mono PCM/WAV capture with silence detection
├── audio_player.py               24 kHz PCM & WAV playback
├── echo_canceller.py             Software hybrid AEC & barge-in gating helper
├── pipewire/
│   └── 99-kiosk-echo-cancel.conf PipeWire WebRTC AEC3 virtual mic/speaker config
├── setup_pi_aec.sh               Installs & enables PipeWire WebRTC AEC on Raspberry Pi
├── cloud_audio_client.py         Authenticated HTTP/WS client for central server audio APIs
├── sounds/                       Prerecorded local feedback (access_granted.wav, access_denied.wav)
├── tests/                        Unit tests (test_echo_canceller.py)
└── requirements.txt              Python dependencies
```

---

## Raspberry Pi / Linux Setup (PipeWire WebRTC AEC)

For clean full-duplex Gemini Live barge-in (speaking while the kiosk is talking without echo self-triggering):

1. Install OS audio packages:
   ```bash
   sudo apt update && sudo apt install -y alsa-utils pipewire pipewire-audio wireplumber
   # Optional only if selecting the sounddevice backend:
   sudo apt install -y libportaudio2 portaudio19-dev
   ```
2. Install Python dependencies:
   ```bash
   pip install -r access_control/audio_io/requirements.txt
   ```
3. Configure PipeWire WebRTC AEC (also run automatically by `access_control/deploy/install_pi_appliance.sh`):
   ```bash
   bash access_control/audio_io/setup_pi_aec.sh
   ```
   This installs `~/.config/pipewire/pipewire.conf.d/99-kiosk-echo-cancel.conf`, restarts user PipeWire, and exposes the echo-cancelled `kiosk_aec_mic` source and `kiosk_aec_speaker` sink.

---

## Key Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `EDGE_AUDIO_MICROPHONE_DEVICE` | *(system default)* | ALSA/PipeWire or PortAudio input device |
| `EDGE_AUDIO_SPEAKER_DEVICE` | *(system default)* | ALSA/PipeWire or PortAudio output device |
| `EDGE_AUDIO_SAMPLE_RATE` | `16000` | Capture sample rate (Hz) |
| `EDGE_AUDIO_OUTPUT_SAMPLE_RATE` | `24000` | Playback sample rate from Gemini Live / TTS (Hz) |
| `EDGE_AUDIO_RECORDING_BACKEND` | `alsa` (Linux) / `sounddevice` | Capture backend |
| `EDGE_AUDIO_PLAYBACK_BACKEND` | `alsa` (Linux) / `sounddevice` | Playback backend |
| `EDGE_AUDIO_LIVE_ENABLED` | `true` | Enable Gemini Live full-duplex WebSocket transport |
| `EDGE_AUDIO_LIVE_FALLBACK_ENABLED` | `true` | Fall back to HTTP audio RAG if Live WS is unavailable |
| `EDGE_SYNC_CLOUD_URL` | `https://<server>` | Central server base URL |

---

## Testing

```bash
# Run echo canceller unit tests
pytest access_control/audio_io/tests -v

# Standalone single-turn audio terminal test
python access_control/audio_io/main.py --once --skip-activation
```
