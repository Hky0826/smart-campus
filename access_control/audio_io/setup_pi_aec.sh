#!/usr/bin/env bash
# Setup script for Raspberry Pi 5 (Bookworm / PipeWire) WebRTC Echo Cancellation
# and speaker/microphone gain hygiene.
#
# Usage:
#   bash access_control/audio_io/setup_pi_aec.sh              # Install & activate
#   bash access_control/audio_io/setup_pi_aec.sh --uninstall  # Remove & restore defaults

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF_SRC="${SCRIPT_DIR}/pipewire/99-kiosk-echo-cancel.conf"
CONF_DIR="${HOME}/.config/pipewire/pipewire.conf.d"
CONF_DST="${CONF_DIR}/99-kiosk-echo-cancel.conf"

SPEAKER_VOLUME="${KIOSK_SPEAKER_VOLUME:-0.60}"
MIC_VOLUME="${KIOSK_MIC_VOLUME:-0.75}"

if [[ "${1:-}" == "--uninstall" ]]; then
    echo "[kiosk-aec] Removing PipeWire echo-cancel config..."
    rm -f "${CONF_DST}"
    systemctl --user restart pipewire pipewire-pulse wireplumber || true
    echo "[kiosk-aec] Uninstalled. Default PipeWire devices restored."
    exit 0
fi

if [[ "$(uname -s)" != "Linux" ]]; then
    echo "[kiosk-aec] This script is intended for Raspberry Pi OS (Linux with PipeWire)."
    exit 1
fi

if ! command -v pipewire >/dev/null 2>&1; then
    echo "[kiosk-aec] PipeWire not found. Install it first: sudo apt update && sudo apt install -y pipewire pipewire-pulse wireplumber libspa-0.2-modules"
    exit 1
fi

# Verify WebRTC AEC SPA plugin is installed
if ! find /usr/lib* -name "libspa-aec-webrtc.so" 2>/dev/null | grep -q "libspa-aec-webrtc.so"; then
    echo "[kiosk-aec] libspa-aec-webrtc.so not found. Attempting to install libspa-0.2-modules..."
    sudo apt-get update && sudo apt-get install -y libspa-0.2-modules
fi

echo "[kiosk-aec] Installing PipeWire WebRTC AEC config to ${CONF_DST}..."
mkdir -p "${CONF_DIR}"
cp "${CONF_SRC}" "${CONF_DST}"

echo "[kiosk-aec] Restarting PipeWire & WirePlumber..."
systemctl --user restart pipewire pipewire-pulse wireplumber
sleep 2

# 1. Disable ALSA Auto Gain Control on USB mics if exposed (prevents AGC from boosting speaker echo)
if command -v amixer >/dev/null 2>&1; then
    for card in $(aplay -l 2>/dev/null | awk '/^card / {gsub(":", "", $2); print $2}' | sort -u; arecord -l 2>/dev/null | awk '/^card / {gsub(":", "", $2); print $2}' | sort -u); do
        if amixer -c "${card}" scontrols 2>/dev/null | grep -qi "Auto Gain Control"; then
            echo "[kiosk-aec] Disabling ALSA Auto Gain Control on card ${card}..."
            amixer -c "${card}" sset 'Auto Gain Control' off >/dev/null 2>&1 || true
        fi
    done
fi

# 2. Tune physical speaker/mic volume BEFORE switching default to virtual AEC nodes
#    (keeps cheap kiosk speakers out of nonlinear clipping distortion)
if command -v wpctl >/dev/null 2>&1; then
    echo "[kiosk-aec] Setting physical speaker volume to ${SPEAKER_VOLUME} and mic gain to ${MIC_VOLUME}..."
    wpctl set-volume @DEFAULT_AUDIO_SINK@ "${SPEAKER_VOLUME}" 2>/dev/null || true
    wpctl set-volume @DEFAULT_AUDIO_SOURCE@ "${MIC_VOLUME}" 2>/dev/null || true
fi

# 3. Set kiosk_aec_sink and kiosk_aec_source as default audio sink/source
if command -v pactl >/dev/null 2>&1; then
    echo "[kiosk-aec] Setting kiosk_aec_sink and kiosk_aec_source as default PipeWire devices..."
    pactl set-default-sink kiosk_aec_sink 2>/dev/null || echo "[kiosk-aec] Warning: could not set default sink via pactl"
    pactl set-default-source kiosk_aec_source 2>/dev/null || echo "[kiosk-aec] Warning: could not set default source via pactl"
    pactl set-sink-volume kiosk_aec_sink 100% 2>/dev/null || true
    pactl set-source-volume kiosk_aec_source 100% 2>/dev/null || true
elif command -v wpctl >/dev/null 2>&1; then
    SINK_ID="$(wpctl status | awk '/Kiosk Echo-Cancel Speaker/ {gsub("[^0-9]", "", $2); print $2; exit}')"
    SRC_ID="$(wpctl status | awk '/Kiosk Echo-Cancel Microphone/ {gsub("[^0-9]", "", $2); print $2; exit}')"
    [[ -n "${SINK_ID}" ]] && wpctl set-default "${SINK_ID}" || true
    [[ -n "${SRC_ID}" ]] && wpctl set-default "${SRC_ID}" || true
fi

echo ""
echo "[kiosk-aec] Setup complete! Active default audio devices:"
if command -v pactl >/dev/null 2>&1; then
    pactl info | grep -E "Default Sink|Default Source" || true
elif command -v wpctl >/dev/null 2>&1; then
    wpctl status | head -n 35 || true
fi
echo ""
echo "[kiosk-aec] Tip: Place your USB mic facing the user and keep the speaker slightly behind/below it."
echo "[kiosk-aec] The kiosk app automatically detects 'kiosk_aec_source' and lets PipeWire WebRTC AEC handle echo cancellation."
