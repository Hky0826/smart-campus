"""Chatbot audio worker for the native kiosk UI."""

from __future__ import annotations

import asyncio
import base64
import collections
import json
import logging
import math
import os
import queue
import subprocess
import threading
import time
import wave
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PySide6.QtCore import QObject, Property, QThread, Signal, Slot
import sounddevice as sd
import websockets

try:
    from scipy.signal import butter, sosfilt, sosfilt_zi
    _SCIPY_AVAILABLE = True
except ImportError:
    _SCIPY_AVAILABLE = False

from access_control.audio_io.audio_player import AudioPlayer
from access_control.audio_io.config import AudioIOConfig
from access_control.audio_io.echo_canceller import AcousticEchoCanceller

from .api_client import KioskApiClient

try:
    from access_control.timing_logger import edge_timing
except ImportError:
    from timing_logger import edge_timing


logger = logging.getLogger(__name__)
TTS_OUTPUT_SAMPLE_RATE = int(os.getenv("EDGE_GUI_TTS_OUTPUT_SAMPLE_RATE", "24000"))
MIN_AUDIO_RMS = float(os.getenv("EDGE_GUI_AUDIO_MIN_RMS", "50.0"))
MIN_AUDIO_PEAK = float(os.getenv("EDGE_GUI_AUDIO_MIN_PEAK", "100.0"))
MIN_VOICED_RATIO = float(os.getenv("EDGE_GUI_AUDIO_MIN_VOICED_RATIO", "0.001"))
VOICE_BLOCK_MS = int(os.getenv("EDGE_GUI_AUDIO_VOICE_BLOCK_MS", "100"))
def _load_speech_threshold() -> float:
    env_val = os.getenv("EDGE_LIVE_SPEECH_THRESHOLD")
    if env_val:
        try:
            return float(env_val)
        except ValueError:
            pass
    for candidate in (Path("shitz/vad_config.json"), Path("vad_config.json")):
        if candidate.exists():
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    val = float(cfg.get("speech_threshold_rms", 0.0))
                    if val > 0:
                        return val
            except Exception:
                pass
    return 450.0


SPEECH_THRESHOLD_RMS = _load_speech_threshold()
DEFAULT_OUTPUT_GAIN = float(os.getenv("EDGE_LIVE_OUTPUT_GAIN", "0.60"))
DEFAULT_MIC_GAIN = float(os.getenv("EDGE_LIVE_MIC_GAIN", "0.80"))
DEFAULT_BARGE_IN_THRESHOLD = float(os.getenv("EDGE_LIVE_BARGE_IN_THRESHOLD", "350.0"))
DEFAULT_COOLING_OFF_MS = float(os.getenv("EDGE_LIVE_COOLING_OFF_MS", "100.0"))
DEFAULT_SILENCE_HOLD_SEC = float(os.getenv("EDGE_LIVE_SILENCE_HOLD_SEC", "0.45"))
DEFAULT_BARGE_RATIO = float(os.getenv("EDGE_LIVE_BARGE_RATIO", "0.60"))
DEFAULT_PRE_ROLL_CHUNKS = int(os.getenv("EDGE_LIVE_PRE_ROLL_CHUNKS", "3"))
DEFAULT_MIC_BLOCKSIZE = int(os.getenv("EDGE_LIVE_MIC_BLOCKSIZE", "640"))  # 40ms @ 16kHz
DEFAULT_OUTPUT_BLOCKSIZE = int(os.getenv("EDGE_LIVE_OUTPUT_BLOCKSIZE", "960"))  # 40ms @ 24kHz
DEFAULT_AEC_ENABLED = os.getenv("EDGE_LIVE_AEC_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
DEFAULT_AEC_MODE = os.getenv("EDGE_LIVE_AEC_MODE", "auto").strip().lower()  # auto | python | pipewire | off
DEFAULT_VOICE_BARGE_IN = os.getenv("EDGE_LIVE_VOICE_BARGE_IN", "true").strip().lower() in {"1", "true", "yes", "on"}
DEFAULT_BARGE_CONFIRM_FRAMES = max(1, int(os.getenv("EDGE_LIVE_BARGE_CONFIRM_FRAMES", "2")))
DEFAULT_ECHO_WINDOW_SEC = float(os.getenv("EDGE_LIVE_ECHO_WINDOW_SEC", "0.35"))
DEFAULT_AEC_BARGE_RATIO = float(os.getenv("EDGE_LIVE_AEC_BARGE_RATIO", "0.14"))


def detect_pipewire_aec_active() -> bool:
    """Return True on Linux when PipeWire/PulseAudio default source is an echo-cancel virtual mic."""
    if os.name != "posix":
        return False
    aec_markers = ("kiosk_aec", "echo_cancel", "echo-cancel", "aec_source")
    for cmd in (["pactl", "info"], ["wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"]):
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=0.5,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout:
                continue
            out_lower = proc.stdout.lower()
            if cmd[0] == "pactl":
                for line in out_lower.splitlines():
                    if "default source:" in line and any(m in line for m in aec_markers):
                        return True
            else:
                if any(m in out_lower for m in aec_markers):
                    return True
        except Exception:
            continue
    return False


def _filter_and_calculate_rms(
    pcm_bytes: bytes,
    sos: np.ndarray | None = None,
    zi: np.ndarray | None = None,
) -> tuple[float, np.ndarray | None]:
    """Apply 2nd-order Butterworth high-pass filter (150Hz) and calculate RMS."""
    if not pcm_bytes:
        return 0.0, zi
    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return 0.0, zi
    if _SCIPY_AVAILABLE and sos is not None and zi is not None:
        try:
            filtered, zi_new = sosfilt(sos, samples, zi=zi)
            rms = float(np.sqrt(np.mean(filtered * filtered)))
            return rms, zi_new
        except Exception:
            pass
    rms = float(np.sqrt(np.mean(samples * samples)))
    return rms, zi


class _LiveDuplexWorker(QThread):
    """Continuous bi-directional streaming worker for Gemini Live duplex WebSocket."""

    listeningChanged = Signal(bool)
    busyChanged = Signal(bool)
    speechStateChanged = Signal(bool)
    userAudioLevelChanged = Signal(float)
    assistantAudioLevelChanged = Signal(float)
    userTranscriptReceived = Signal(str)
    textChunkReceived = Signal(str)
    ragStatusChanged = Signal(str, str)
    navigationReceived = Signal(dict)
    navigationCleared = Signal()
    citationsReceived = Signal(list)
    optionsReceived = Signal(list)
    turnCompleted = Signal()
    responseReceived = Signal(dict)
    errorOccurred = Signal(str)
    exitRequested = Signal()

    def __init__(
        self,
        api: KioskApiClient,
        speech_threshold: float = SPEECH_THRESHOLD_RMS,
        output_gain: float = DEFAULT_OUTPUT_GAIN,
        mic_gain: float = DEFAULT_MIC_GAIN,
        barge_threshold: float = DEFAULT_BARGE_IN_THRESHOLD,
        barge_ratio: float = DEFAULT_BARGE_RATIO,
        cooling_off_ms: float = DEFAULT_COOLING_OFF_MS,
        silence_hold_sec: float = DEFAULT_SILENCE_HOLD_SEC,
        pre_roll_chunks: int = DEFAULT_PRE_ROLL_CHUNKS,
    ) -> None:
        super().__init__()
        self._api = api
        self._speech_threshold = speech_threshold
        self._output_gain = output_gain
        self._mic_gain = mic_gain
        self._barge_threshold = barge_threshold
        self._barge_ratio = barge_ratio
        self._cooling_off_ms = cooling_off_ms
        self._silence_hold_sec = silence_hold_sec
        self._pre_roll_chunks = pre_roll_chunks
        self._stop_requested = threading.Event()
        self._audio_play_queue: asyncio.Queue[bytes | None] | None = None
        self._ws: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._session_ready = False
        self._pending_greeting_requested = False
        self._pending_greeting_user: str | None = None

    def run(self) -> None:
        self._stop_requested.clear()
        max_reconnect_attempts = 6
        backoff_seconds = 1.0
        attempt = 0
        try:
            while not self._stop_requested.is_set():
                try:
                    if attempt == 0:
                        self.ragStatusChanged.emit("connecting", "Connecting to voice assistant...")
                    live_config = self._api.get_live_config()
                    ws_url = live_config.get("ws_url")
                    if not ws_url:
                        raise RuntimeError("No Live Voice WebSocket URL provided by edge API.")
                    disconnect_reason = asyncio.run(self._duplex_session(ws_url))
                    if self._stop_requested.is_set() or disconnect_reason == "stopped":
                        break
                    # Reset retry budget if the session had successfully connected before dropping
                    if disconnect_reason == "closed_after_ready":
                        attempt = 0
                        backoff_seconds = 1.0
                    attempt += 1
                    if attempt > max_reconnect_attempts:
                        self.ragStatusChanged.emit("", "")
                        self.errorOccurred.emit("Unable to reach the AI voice service. Tap Reconnect to try again.")
                        break
                    self.listeningChanged.emit(False)
                    self.busyChanged.emit(False)
                    self.ragStatusChanged.emit(
                        "reconnecting",
                        f"Connection lost — reconnecting ({attempt}/{max_reconnect_attempts})...",
                    )
                    self.errorOccurred.emit("Voice connection interrupted. Reconnecting...")
                    if self._stop_requested.wait(backoff_seconds):
                        break
                    backoff_seconds = min(5.0, backoff_seconds * 1.5)
                except Exception as exc:
                    if self._stop_requested.is_set():
                        break
                    logger.error("LiveDuplexWorker error (attempt %d): %s", attempt + 1, exc)
                    attempt += 1
                    if attempt > max_reconnect_attempts:
                        self.ragStatusChanged.emit("", "")
                        self.errorOccurred.emit("Unable to reach the AI voice service. Tap Reconnect to try again.")
                        break
                    self.listeningChanged.emit(False)
                    self.busyChanged.emit(False)
                    self.ragStatusChanged.emit(
                        "reconnecting",
                        f"Connection issue — retrying ({attempt}/{max_reconnect_attempts})...",
                    )
                    self.errorOccurred.emit("Voice connection interrupted. Reconnecting...")
                    if self._stop_requested.wait(backoff_seconds):
                        break
                    backoff_seconds = min(5.0, backoff_seconds * 1.5)
        finally:
            self.listeningChanged.emit(False)
            self.busyChanged.emit(False)
            self.speechStateChanged.emit(False)
            self.ragStatusChanged.emit("", "")
            self.userAudioLevelChanged.emit(0.0)
            self.assistantAudioLevelChanged.emit(0.0)

    async def _duplex_session(self, ws_url: str) -> str:
        logger.info("Connecting to Gemini Live duplex at %s", ws_url)
        loop = asyncio.get_running_loop()
        self._loop = loop
        mic_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._audio_play_queue = asyncio.Queue()

        playback_busy_until = 0.0
        last_speaker_rms = 0.0
        pipewire_aec_active = (
            DEFAULT_AEC_MODE == "pipewire"
            or (DEFAULT_AEC_MODE == "auto" and detect_pipewire_aec_active())
        )
        run_python_aec = (
            DEFAULT_AEC_ENABLED
            and DEFAULT_AEC_MODE != "off"
            and (DEFAULT_AEC_MODE == "python" or (DEFAULT_AEC_MODE == "auto" and not pipewire_aec_active))
        )
        if pipewire_aec_active:
            logger.info("OS-level PipeWire WebRTC AEC detected; skipping redundant Python waveform AEC.")
        aec = (
            AcousticEchoCanceller(
                mic_sample_rate=16000,
                block_size=DEFAULT_MIC_BLOCKSIZE,
            )
            if (run_python_aec or pipewire_aec_active)
            else None
        )
        last_user_query = [""]
        last_assistant_text = [""]
        last_citations: list[list[Any]] = [[]]
        last_options: list[list[Any]] = [[]]
        session_ready = [False]

        turn_id = [""]
        turn_speech_onset_mono = [0.0]
        turn_speech_end_mono = [0.0]
        turn_audio_bytes_sent = [0]
        first_audio_chunk_received = [False]
        first_audio_playback_started = [False]
        awaiting_response_since = [0.0]
        rag_in_progress = [False]
        slow_notice_sent = [False]
        session_disconnect_reason = ["stopped"]

        def commit_in_flight() -> None:
            user_q = last_user_query[0]
            bot_a = last_assistant_text[0]
            cites = last_citations[0]
            opts = last_options[0]
            last_user_query[0] = ""
            last_assistant_text[0] = ""
            last_citations[0] = []
            last_options[0] = []
            if user_q or bot_a:
                self.responseReceived.emit({
                    "transcribed_input": user_q,
                    "text_response": bot_a,
                    "citations": cites,
                    "options": opts,
                })
                self.turnCompleted.emit()

        self._commit_in_flight_fn = commit_in_flight

        def mic_callback(indata: bytes, frames: int, time_info: Any, status: Any) -> None:
            if self._stop_requested.is_set():
                return
            pcm_bytes = bytes(indata)
            if abs(self._mic_gain - 1.0) > 1e-3:
                samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
                pcm_bytes = (samples * self._mic_gain).clip(-32768, 32767).astype(np.int16).tobytes()
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(mic_queue.put_nowait, pcm_bytes)
            except RuntimeError:
                pass

        mic_stream = None
        output_stream = None
        output_stream_lock = threading.Lock()
        output_stream_closed = threading.Event()
        in_flight_write: list[Any] = [None]
        try:
            mic_stream = sd.RawInputStream(
                samplerate=16000,
                channels=1,
                dtype="int16",
                blocksize=DEFAULT_MIC_BLOCKSIZE,
                callback=mic_callback,
            )
            output_stream = sd.RawOutputStream(
                samplerate=24000,
                channels=1,
                dtype="int16",
                blocksize=DEFAULT_OUTPUT_BLOCKSIZE,
            )
        except Exception as exc:
            for stream in (mic_stream, output_stream):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            logger.error("Failed to initialize audio devices: %s", exc)
            self.errorOccurred.emit(f"Audio device error: {exc}")
            self._loop = None
            self._audio_play_queue = None
            return "stopped"

        try:
            async with websockets.connect(
                ws_url,
                ping_interval=25,
                ping_timeout=45,
                open_timeout=15,
                close_timeout=1.5,
            ) as ws:
                self._ws = ws
                self.listeningChanged.emit(True)

                is_busy_playing = False

                def set_busy(val: bool) -> None:
                    nonlocal is_busy_playing
                    if is_busy_playing != val:
                        is_busy_playing = val
                        self.busyChanged.emit(val)

                def _safe_output_write(data: bytes) -> None:
                    with output_stream_lock:
                        if output_stream_closed.is_set() or self._stop_requested.is_set():
                            return
                        output_stream.write(data)

                async def player_loop() -> None:
                    nonlocal playback_busy_until, last_speaker_rms
                    with output_stream_lock:
                        if output_stream_closed.is_set():
                            return
                        output_stream.start()
                    while not self._stop_requested.is_set():
                        if self._audio_play_queue is None:
                            break
                        try:
                            pcm_bytes = await asyncio.wait_for(self._audio_play_queue.get(), timeout=0.1)
                        except asyncio.TimeoutError:
                            if time.monotonic() >= playback_busy_until:
                                set_busy(False)
                                self.assistantAudioLevelChanged.emit(0.0)
                                last_speaker_rms = 0.0
                            continue

                        if pcm_bytes is None or self._stop_requested.is_set():
                            break

                        set_busy(True)
                        if not first_audio_playback_started[0]:
                            first_audio_playback_started[0] = True
                            time_since_speech_end = (
                                (time.monotonic() - turn_speech_end_mono[0]) * 1000.0
                                if turn_speech_end_mono[0] > 0
                                else None
                            )
                            edge_timing.log_internal(
                                "AUDIO_PLAYBACK_START",
                                turn_id=turn_id[0],
                                time_since_speech_end_ms=time_since_speech_end,
                                pcm_bytes=len(pcm_bytes),
                            )
                        if abs(self._output_gain - 1.0) > 1e-3:
                            samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
                            pcm_bytes = (samples * self._output_gain).clip(-32768, 32767).astype(np.int16).tobytes()

                        # Compute outgoing speaker RMS and feed AEC reference buffer (24 kHz -> 16 kHz)
                        if aec is not None:
                            spk_rms = aec.feed_speaker_pcm(pcm_bytes, sample_rate=24000)
                        else:
                            spk_samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
                            spk_rms = float(np.sqrt(np.mean(spk_samples * spk_samples))) if spk_samples.size > 0 else 0.0
                        last_speaker_rms = spk_rms
                        self.assistantAudioLevelChanged.emit(min(1.0, max(0.0, spk_rms / 2500.0)))

                        duration = len(pcm_bytes) / 48000.0
                        min_hangover = 0.20 if pipewire_aec_active else (0.40 if run_python_aec else 0.35)
                        hangover_sec = max(min_hangover, self._cooling_off_ms / 1000.0)
                        playback_busy_until = max(playback_busy_until, time.monotonic()) + duration + hangover_sec
                        try:
                            fut = loop.run_in_executor(None, _safe_output_write, pcm_bytes)
                            in_flight_write[0] = fut
                            await asyncio.shield(fut)
                        except asyncio.CancelledError:
                            break
                        except Exception as exc:
                            logger.warning("Audio playback chunk write error: %s", exc)
                        finally:
                            if in_flight_write[0] is not None and in_flight_write[0].done():
                                in_flight_write[0] = None

                async def receiver_loop() -> None:
                    nonlocal playback_busy_until, last_speaker_rms
                    try:
                        async for raw_message in ws:
                            if self._stop_requested.is_set():
                                break
                            if isinstance(raw_message, bytes):
                                awaiting_response_since[0] = 0.0
                                rag_in_progress[0] = False
                                slow_notice_sent[0] = False
                                if not first_audio_chunk_received[0]:
                                    first_audio_chunk_received[0] = True
                                    time_since_speech_end = (
                                        (time.monotonic() - turn_speech_end_mono[0]) * 1000.0
                                        if turn_speech_end_mono[0] > 0
                                        else None
                                    )
                                    edge_timing.log_receive(
                                        "FIRST_AUDIO_CHUNK",
                                        turn_id=turn_id[0],
                                        time_since_speech_end_ms=time_since_speech_end,
                                        chunk_bytes=len(raw_message),
                                    )
                                if self._audio_play_queue:
                                    await self._audio_play_queue.put(raw_message)
                                continue

                            try:
                                msg = json.loads(raw_message)
                            except Exception:
                                continue

                            event = msg.get("event")
                            data = msg.get("data") or {}
                            msg_turn_id = data.get("turn_id") or msg.get("turn_id") or turn_id[0]
                            server_sent_at = data.get("server_sent_at") or msg.get("server_sent_at")
                            time_since_speech_end = (
                                (time.monotonic() - turn_speech_end_mono[0]) * 1000.0
                                if turn_speech_end_mono[0] > 0
                                else None
                            )

                            if event in ("session_ready", "ready"):
                                session_ready[0] = True
                                self._session_ready = True
                                self.listeningChanged.emit(True)
                                self.ragStatusChanged.emit("", "")
                                self.errorOccurred.emit("")
                                edge_timing.log_receive("WS_READY", turn_id=msg_turn_id, server_sent_at=server_sent_at)
                                if self._pending_greeting_requested:
                                    greet_user = self._pending_greeting_user
                                    self._pending_greeting_requested = False
                                    self._pending_greeting_user = None
                                    try:
                                        await ws.send(json.dumps({"event": "greet", "data": {"user_name": greet_user}}))
                                    except Exception as exc:
                                        logger.debug("Failed to send deferred greet event: %s", exc)
                            elif event in ("user_transcript", "transcript"):
                                text = data.get("text", "")
                                if text:
                                    # Only commit a previous turn if the assistant had already responded;
                                    # incremental ASR updates for the current user turn should refine in-place
                                    # instead of prematurely clearing the in-flight STT bubble.
                                    if last_user_query[0] and last_assistant_text[0] and last_user_query[0] != text:
                                        commit_in_flight()
                                    last_user_query[0] = text
                                    self.userTranscriptReceived.emit(text)
                                    edge_timing.log_receive(
                                        "TRANSCRIPT",
                                        turn_id=msg_turn_id,
                                        server_sent_at=server_sent_at,
                                        time_since_speech_end_ms=time_since_speech_end,
                                        text=text[:60],
                                    )
                            elif event == "rag_status":
                                st = data.get("status", "")
                                msg_text = data.get("message") or ""
                                q = data.get("query", "")
                                rag_in_progress[0] = bool(st and st not in ("complete", "done", "timeout"))
                                if st == "timeout":
                                    awaiting_response_since[0] = 0.0
                                    slow_notice_sent[0] = False
                                    self.ragStatusChanged.emit("", "")
                                    self.errorOccurred.emit(msg_text or "AI service took too long to respond. Please try again.")
                                else:
                                    self.ragStatusChanged.emit(st, msg_text or q)
                                edge_timing.log_receive(
                                    "RAG_STATUS",
                                    turn_id=msg_turn_id,
                                    server_sent_at=server_sent_at,
                                    time_since_speech_end_ms=time_since_speech_end,
                                    status=st,
                                )
                            elif event == "acoustic_bridge":
                                phrase = str(data.get("phrase") or "").strip()
                                rag_in_progress[0] = True
                                if phrase:
                                    self.ragStatusChanged.emit("searching", phrase)
                                edge_timing.log_receive(
                                    "ACOUSTIC_BRIDGE",
                                    turn_id=msg_turn_id,
                                    server_sent_at=server_sent_at,
                                    time_since_speech_end_ms=time_since_speech_end,
                                )
                            elif event == "navigation":
                                self.navigationReceived.emit(data)
                                edge_timing.log_receive("NAVIGATION", turn_id=msg_turn_id, server_sent_at=server_sent_at)
                            elif event == "navigation_clear":
                                self.navigationCleared.emit()
                                edge_timing.log_receive("NAVIGATION_CLEAR", turn_id=msg_turn_id, server_sent_at=server_sent_at)
                            elif event == "exit_session":
                                edge_timing.log_receive("EXIT_SESSION", turn_id=msg_turn_id, server_sent_at=server_sent_at)
                                self.exitRequested.emit()
                            elif event == "rag_complete":
                                cites = data.get("citations") or data.get("sources") or []
                                opts = data.get("options") or []
                                intent = data.get("intent") or ""
                                last_citations[0] = cites
                                last_options[0] = opts
                                self.citationsReceived.emit(cites)
                                self.optionsReceived.emit(opts)
                                nav_in_complete = data.get("navigation")
                                if data.get("clear_navigation") or not nav_in_complete:
                                    self.navigationCleared.emit()
                                if intent == "EXIT":
                                    self.exitRequested.emit()
                                edge_timing.log_receive(
                                    "RAG_COMPLETE",
                                    turn_id=msg_turn_id,
                                    server_sent_at=server_sent_at,
                                    time_since_speech_end_ms=time_since_speech_end,
                                    citations_count=len(cites),
                                )
                            elif event == "output_transcript":
                                awaiting_response_since[0] = 0.0
                                rag_in_progress[0] = False
                                slow_notice_sent[0] = False
                                tok = data.get("text", "")
                                if tok:
                                    last_assistant_text[0] += tok
                                    self.textChunkReceived.emit(tok)
                            elif event == "audio":
                                awaiting_response_since[0] = 0.0
                                rag_in_progress[0] = False
                                slow_notice_sent[0] = False
                                b64_chunk = data.get("chunk", "")
                                if b64_chunk:
                                    pcm = base64.b64decode(b64_chunk)
                                    if not first_audio_chunk_received[0]:
                                        first_audio_chunk_received[0] = True
                                        edge_timing.log_receive(
                                            "FIRST_AUDIO_CHUNK",
                                            turn_id=msg_turn_id,
                                            server_sent_at=server_sent_at,
                                            time_since_speech_end_ms=time_since_speech_end,
                                            chunk_bytes=len(pcm),
                                        )
                                    if self._audio_play_queue:
                                        await self._audio_play_queue.put(pcm)
                            elif event == "turn_complete":
                                awaiting_response_since[0] = 0.0
                                rag_in_progress[0] = False
                                slow_notice_sent[0] = False
                                total_round_trip = (
                                    (time.monotonic() - turn_speech_end_mono[0]) * 1000.0
                                    if turn_speech_end_mono[0] > 0
                                    else None
                                )
                                edge_timing.log_receive(
                                    "TURN_COMPLETE",
                                    turn_id=msg_turn_id,
                                    server_sent_at=server_sent_at,
                                    duration_ms=total_round_trip,
                                    time_since_speech_end_ms=total_round_trip,
                                )
                                commit_in_flight()
                            elif event == "interrupted":
                                awaiting_response_since[0] = 0.0
                                rag_in_progress[0] = False
                                slow_notice_sent[0] = False
                                edge_timing.log_receive("INTERRUPTED", turn_id=msg_turn_id)
                                playback_busy_until = 0.0
                                last_speaker_rms = 0.0
                                if aec is not None:
                                    aec.clear_reference_queue()
                                if self._audio_play_queue:
                                    while not self._audio_play_queue.empty():
                                        try:
                                            self._audio_play_queue.get_nowait()
                                        except Exception:
                                            break
                                set_busy(False)
                                self.assistantAudioLevelChanged.emit(0.0)
                                commit_in_flight()
                            elif event == "error":
                                awaiting_response_since[0] = 0.0
                                rag_in_progress[0] = False
                                slow_notice_sent[0] = False
                                err_msg = str(data.get("message") or "Unknown error")
                                recoverable = bool(data.get("recoverable", False))
                                edge_timing.log_receive("ERROR", turn_id=msg_turn_id, error=err_msg)
                                self.errorOccurred.emit(err_msg)
                                if recoverable:
                                    session_disconnect_reason[0] = (
                                        "closed_after_ready" if session_ready[0] else "closed_before_ready"
                                    )
                                    break
                    except websockets.ConnectionClosed:
                        if not self._stop_requested.is_set():
                            session_disconnect_reason[0] = (
                                "closed_after_ready" if session_ready[0] else "closed_before_ready"
                            )
                    except asyncio.CancelledError:
                        pass

                async def sender_loop() -> None:
                    nonlocal playback_busy_until, last_speaker_rms
                    is_speaking = False
                    silence_started = 0.0
                    consecutive_barge_count = 0
                    barge_pre_roll: collections.deque[bytes] = collections.deque(maxlen=DEFAULT_BARGE_CONFIRM_FRAMES)

                    sos = None
                    zi = None
                    if _SCIPY_AVAILABLE:
                        try:
                            sos = butter(2, 150.0, btype="highpass", fs=16000, output="sos")
                            zi = sosfilt_zi(sos)
                        except Exception as exc:
                            logger.warning("Could not initialize high-pass filter: %s", exc)
                            sos = None
                            zi = None

                    with mic_stream:
                        while not self._stop_requested.is_set():
                            pcm_chunk = await mic_queue.get()
                            if pcm_chunk is None or self._stop_requested.is_set():
                                break

                            if not session_ready[0]:
                                # Drop microphone chunks until backend emits ready event
                                continue

                            # Adaptive Acoustic Echo Cancellation (skipped when OS PipeWire WebRTC AEC is active)
                            if run_python_aec and aec is not None:
                                pcm_chunk = aec.process_mic_pcm(pcm_chunk)

                            # High-pass filter (150 Hz) and calculate RMS on echo-cancelled audio
                            rms, zi = _filter_and_calculate_rms(pcm_chunk, sos, zi)
                            now = time.monotonic()
                            is_playing = (now < playback_busy_until) or (
                                self._audio_play_queue is not None and not self._audio_play_queue.empty()
                            )
                            if not is_playing:
                                self.userAudioLevelChanged.emit(min(1.0, max(0.0, rms / 1500.0)))
                            else:
                                self.userAudioLevelChanged.emit(0.0)

                            # Echo suppression & multi-frame adaptive barge-in
                            if is_playing:
                                if not DEFAULT_VOICE_BARGE_IN:
                                    consecutive_barge_count = 0
                                    barge_pre_roll.clear()
                                    continue
                                ref_rms = max(
                                    last_speaker_rms,
                                    aec.recent_speaker_rms(DEFAULT_ECHO_WINDOW_SEC, now=now) if aec is not None else 0.0,
                                )
                                aec_active = pipewire_aec_active or run_python_aec
                                effective_barge_ratio = (
                                    min(self._barge_ratio, 0.12 if pipewire_aec_active else DEFAULT_AEC_BARGE_RATIO)
                                    if aec_active
                                    else self._barge_ratio
                                )
                                barge_margin = 50.0 if pipewire_aec_active else (60.0 if run_python_aec else 120.0)
                                dynamic_barge_thresh = max(
                                    self._barge_threshold,
                                    effective_barge_ratio * ref_rms + barge_margin,
                                )
                                if rms >= dynamic_barge_thresh:
                                    consecutive_barge_count += 1
                                    barge_pre_roll.append(pcm_chunk)
                                    if consecutive_barge_count < DEFAULT_BARGE_CONFIRM_FRAMES:
                                        continue
                                    consecutive_barge_count = 0
                                    playback_busy_until = 0.0
                                    last_speaker_rms = 0.0
                                    if aec is not None:
                                        aec.clear_reference_queue()
                                    commit_in_flight()
                                    if self._audio_play_queue:
                                        while not self._audio_play_queue.empty():
                                            try:
                                                self._audio_play_queue.get_nowait()
                                            except Exception:
                                                break
                                    set_busy(False)
                                    self.assistantAudioLevelChanged.emit(0.0)
                                    edge_timing.log_send("CLIENT_BARGE_IN", turn_id=turn_id[0], rms=round(rms, 1))
                                    try:
                                        await ws.send(json.dumps({"event": "client_barge_in"}))
                                    except Exception:
                                        pass
                                    if not is_speaking:
                                        is_speaking = True
                                        self.speechStateChanged.emit(True)
                                    silence_started = 0.0
                                    try:
                                        while barge_pre_roll:
                                            buffered = barge_pre_roll.popleft()
                                            turn_audio_bytes_sent[0] += len(buffered)
                                            await ws.send(buffered)
                                    except Exception:
                                        break
                                else:
                                    # Drop residual speaker echo locally: never send to Gemini Live
                                    consecutive_barge_count = 0
                                    barge_pre_roll.clear()
                                    continue
                            else:
                                consecutive_barge_count = 0
                                barge_pre_roll.clear()
                                # Continuous streaming: send microphone audio continuously while assistant is not playing.
                                # This ensures Gemini Live's ASR pipeline receives unbroken audio frames (mirroring
                                # test_chatbot_rbac.py) and completely eliminates the ~17.5s inactivity timeout freeze.
                                try:
                                    turn_audio_bytes_sent[0] += len(pcm_chunk)
                                    await ws.send(pcm_chunk)
                                except Exception:
                                    break

                                # Client VAD turn-end detection for instant response
                                if rms >= self._speech_threshold:
                                    if not is_speaking:
                                        is_speaking = True
                                        if last_assistant_text[0]:
                                            commit_in_flight()
                                        turn_speech_onset_mono[0] = time.monotonic()
                                        turn_id[0] = f"turn_{int(time.time() * 1000)}"
                                        turn_audio_bytes_sent[0] = len(pcm_chunk)
                                        first_audio_chunk_received[0] = False
                                        first_audio_playback_started[0] = False
                                        edge_timing.log_internal(
                                            "SPEECH_ONSET",
                                            turn_id=turn_id[0],
                                            rms=round(rms, 1),
                                            threshold=self._speech_threshold,
                                        )
                                        self.speechStateChanged.emit(True)
                                    silence_started = 0.0
                                elif is_speaking:
                                    if silence_started == 0.0:
                                        silence_started = now
                                    elif (now - silence_started) >= self._silence_hold_sec:
                                        is_speaking = False
                                        silence_started = 0.0
                                        turn_speech_end_mono[0] = time.monotonic()
                                        speech_duration_ms = (turn_speech_end_mono[0] - turn_speech_onset_mono[0]) * 1000.0
                                        client_sent_at = edge_timing.log_send(
                                            "ACTIVITY_END",
                                            turn_id=turn_id[0],
                                            duration_ms=speech_duration_ms,
                                            audio_bytes=turn_audio_bytes_sent[0],
                                        )
                                        self.speechStateChanged.emit(False)
                                        self.userAudioLevelChanged.emit(0.0)
                                        awaiting_response_since[0] = turn_speech_end_mono[0]
                                        rag_in_progress[0] = False
                                        slow_notice_sent[0] = False
                                        try:
                                            await ws.send(json.dumps({
                                                "event": "activity_end",
                                                "data": {
                                                    "turn_id": turn_id[0],
                                                    "client_sent_at": client_sent_at,
                                                    "speech_duration_ms": round(speech_duration_ms, 2),
                                                    "total_audio_bytes": turn_audio_bytes_sent[0],
                                                },
                                            }))
                                        except Exception:
                                            pass

                async def turn_watchdog_loop() -> None:
                    while not self._stop_requested.is_set():
                        await asyncio.sleep(0.5)
                        started_at = awaiting_response_since[0]
                        if started_at <= 0.0:
                            continue
                        elapsed = time.monotonic() - started_at
                        if elapsed >= 4.0 and not slow_notice_sent[0] and not rag_in_progress[0]:
                            slow_notice_sent[0] = True
                            self.ragStatusChanged.emit("slow", "Waiting for AI response...")
                        hard_timeout = 18.0 if rag_in_progress[0] else 14.0
                        if elapsed >= hard_timeout:
                            awaiting_response_since[0] = 0.0
                            rag_in_progress[0] = False
                            slow_notice_sent[0] = False
                            self.ragStatusChanged.emit("", "")
                            set_busy(False)
                            self.errorOccurred.emit(
                                "The AI service is taking longer than expected. Please try speaking again."
                            )

                player_task = asyncio.create_task(player_loop())
                receiver_task = asyncio.create_task(receiver_loop())
                sender_task = asyncio.create_task(sender_loop())
                watchdog_task = asyncio.create_task(turn_watchdog_loop())

                while not self._stop_requested.is_set():
                    if receiver_task.done() or sender_task.done():
                        if session_disconnect_reason[0] == "stopped" and not self._stop_requested.is_set():
                            session_disconnect_reason[0] = (
                                "closed_after_ready" if session_ready[0] else "closed_before_ready"
                            )
                        break
                    await asyncio.sleep(0.1)

                await mic_queue.put(None)
                if self._audio_play_queue:
                    await self._audio_play_queue.put(None)
                player_task.cancel()
                receiver_task.cancel()
                sender_task.cancel()
                watchdog_task.cancel()
                await asyncio.gather(player_task, receiver_task, sender_task, watchdog_task, return_exceptions=True)
        except Exception as exc:
            if not self._stop_requested.is_set():
                logger.error("Duplex session error: %s", exc)
                session_disconnect_reason[0] = (
                    "closed_after_ready" if session_ready[0] else "closed_before_ready"
                )
        finally:
            self._session_ready = False
            self._ws = None
            self._loop = None
            self._audio_play_queue = None
            # Wait for any in-flight PortAudio write in the executor thread before
            # stopping/closing output_stream to prevent C-level use-after-free SIGSEGV.
            pending_write = in_flight_write[0]
            if pending_write is not None and not pending_write.done():
                try:
                    await asyncio.wait_for(asyncio.shield(pending_write), timeout=1.0)
                except Exception:
                    pass
            output_stream_closed.set()
            if mic_stream is not None:
                try:
                    if not getattr(mic_stream, "closed", False):
                        mic_stream.abort()
                        mic_stream.close()
                except Exception:
                    pass
            if output_stream is not None:
                with output_stream_lock:
                    try:
                        if not getattr(output_stream, "closed", False):
                            output_stream.abort()
                            output_stream.close()
                    except Exception:
                        pass
        return session_disconnect_reason[0]

    def stop(self) -> None:
        self._stop_requested.set()
        loop = self._loop
        play_queue = self._audio_play_queue
        ws = self._ws
        if loop is not None and not loop.is_closed():
            def _wake_and_close() -> None:
                if play_queue is not None:
                    while not play_queue.empty():
                        try:
                            play_queue.get_nowait()
                        except Exception:
                            break
                    try:
                        play_queue.put_nowait(None)
                    except Exception:
                        pass
                if ws is not None:
                    try:
                        asyncio.create_task(ws.close())
                    except Exception:
                        pass
            try:
                loop.call_soon_threadsafe(_wake_and_close)
            except Exception:
                pass

    def stop_audio_playback(self) -> None:
        play_queue = self._audio_play_queue
        loop = self._loop

        def _drain_queue() -> None:
            if play_queue is None:
                return
            while not play_queue.empty():
                try:
                    play_queue.get_nowait()
                except Exception:
                    break

        if play_queue is not None:
            if loop is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(_drain_queue)
                except Exception:
                    pass
            else:
                _drain_queue()
        self.busyChanged.emit(False)
        commit_fn = getattr(self, "_commit_in_flight_fn", None)
        if callable(commit_fn):
            if self._loop:
                self._loop.call_soon_threadsafe(commit_fn)
            else:
                try:
                    commit_fn()
                except Exception:
                    pass
        if self._ws and self._loop:
            try:
                self._loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(self._ws.send(json.dumps({"event": "client_barge_in"})))
                )
            except Exception:
                pass

    def send_greeting(self, user_name: str | None = None) -> None:
        if self._ws and self._loop and self._session_ready and not self._loop.is_closed():
            try:
                payload = json.dumps({"event": "greet", "data": {"user_name": user_name}})
                self._loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(self._ws.send(payload))
                )
                return
            except Exception as exc:
                logger.debug("Failed to send greet event over WebSocket: %s", exc)
        self._pending_greeting_user = user_name
        self._pending_greeting_requested = True


class ChatbotController(QObject):
    listeningChanged = Signal()
    busyChanged = Signal()
    speechStateChanged = Signal()
    assistantSpeakingChanged = Signal()
    userAudioLevelChanged = Signal()
    assistantAudioLevelChanged = Signal()
    errorChanged = Signal()
    mutedChanged = Signal()
    partialTextChanged = Signal()
    transcribedTextChanged = Signal()
    ragStatusChanged = Signal()
    currentNavigationChanged = Signal()
    citationsChanged = Signal()
    currentOptionsChanged = Signal()
    outputGainChanged = Signal()
    micGainChanged = Signal()
    bargeThresholdChanged = Signal()
    speechThresholdChanged = Signal()
    coolingOffMsChanged = Signal()
    silenceHoldSecChanged = Signal()
    bargeRatioChanged = Signal()
    responseReceived = Signal(dict)
    exitRequested = Signal()

    def __init__(self, api: KioskApiClient) -> None:
        super().__init__()
        self._api = api
        self._worker: _LiveDuplexWorker | None = None
        self._retiring_workers: list[_LiveDuplexWorker] = []
        self._listening = False
        self._busy = False
        self._speaking = False
        self._last_assistant_speaking = False
        self._user_audio_level = 0.0
        self._assistant_audio_level = 0.0
        self._error = ""
        self._muted = False
        self._partial_text = ""
        self._transcribed_text = ""
        self._rag_status = ""
        self._current_navigation: dict[str, Any] = {}
        self._citations: list[Any] = []
        self._current_options: list[str] = []
        self._output_gain = DEFAULT_OUTPUT_GAIN
        self._mic_gain = DEFAULT_MIC_GAIN
        self._barge_threshold = DEFAULT_BARGE_IN_THRESHOLD
        self._speech_threshold = SPEECH_THRESHOLD_RMS
        self._cooling_off_ms = DEFAULT_COOLING_OFF_MS
        self._silence_hold_sec = DEFAULT_SILENCE_HOLD_SEC
        self._barge_ratio = DEFAULT_BARGE_RATIO

    @Slot()
    def startVoiceLoop(self) -> None:
        if self._muted:
            return
        if self._worker is not None and (self._worker.isRunning() or not self._worker.isFinished()):
            return
        self._error = ""
        self._partial_text = ""
        self._transcribed_text = ""
        self._rag_status = ""
        self.errorChanged.emit()
        self.partialTextChanged.emit()
        self.transcribedTextChanged.emit()
        self.ragStatusChanged.emit()

        worker = _LiveDuplexWorker(
            self._api,
            speech_threshold=self._speech_threshold,
            output_gain=self._output_gain,
            mic_gain=self._mic_gain,
            barge_threshold=self._barge_threshold,
            barge_ratio=self._barge_ratio,
            cooling_off_ms=self._cooling_off_ms,
            silence_hold_sec=self._silence_hold_sec,
        )
        worker.listeningChanged.connect(self._set_listening)
        worker.busyChanged.connect(self._set_busy)
        worker.speechStateChanged.connect(self._set_speaking)
        worker.userAudioLevelChanged.connect(self._set_user_audio_level)
        worker.assistantAudioLevelChanged.connect(self._set_assistant_audio_level)
        worker.userTranscriptReceived.connect(self._on_transcribed_text)
        worker.textChunkReceived.connect(self._on_text_chunk)
        worker.ragStatusChanged.connect(self._on_rag_status)
        worker.navigationReceived.connect(self._on_navigation)
        worker.navigationCleared.connect(self.clearNavigation)
        worker.citationsReceived.connect(self._on_citations)
        worker.optionsReceived.connect(self._on_options)
        worker.turnCompleted.connect(self._on_turn_completed)
        worker.responseReceived.connect(self._on_worker_response)
        worker.exitRequested.connect(self.exitRequested.emit)
        worker.errorOccurred.connect(self._set_error)
        worker.finished.connect(lambda: self._cleanup_worker(worker))
        self._worker = worker
        worker.start()

    @Slot()
    def clearNavigation(self) -> None:
        """Clear current navigation directions."""
        self._current_navigation = {}
        self.currentNavigationChanged.emit()

    @Slot()
    def resetSessionState(self) -> None:
        """Reset all ephemeral session state (navigation, citations, transcripts)."""
        self._current_navigation = {}
        self._citations = []
        self._current_options = []
        self._partial_text = ""
        self._transcribed_text = ""
        self._rag_status = ""
        self.currentNavigationChanged.emit()
        self.citationsChanged.emit()
        self.currentOptionsChanged.emit()
        self.partialTextChanged.emit()
        self.transcribedTextChanged.emit()
        self.ragStatusChanged.emit()

    def _disconnect_worker_ui_signals(self, worker: _LiveDuplexWorker) -> None:
        """Detach UI signals from a retiring worker so late events cannot leak into a new session."""
        for sig, slot in (
            (worker.listeningChanged, self._set_listening),
            (worker.busyChanged, self._set_busy),
            (worker.speechStateChanged, self._set_speaking),
            (worker.userAudioLevelChanged, self._set_user_audio_level),
            (worker.assistantAudioLevelChanged, self._set_assistant_audio_level),
            (worker.userTranscriptReceived, self._on_transcribed_text),
            (worker.textChunkReceived, self._on_text_chunk),
            (worker.ragStatusChanged, self._on_rag_status),
            (worker.navigationReceived, self._on_navigation),
            (worker.navigationCleared, self.clearNavigation),
            (worker.citationsReceived, self._on_citations),
            (worker.optionsReceived, self._on_options),
            (worker.turnCompleted, self._on_turn_completed),
            (worker.responseReceived, self._on_worker_response),
            (worker.exitRequested, self.exitRequested.emit),
            (worker.errorOccurred, self._set_error),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass

    @Slot()
    def stopVoiceLoop(self, wait_ms: int = 0) -> None:
        worker = self._worker
        if worker is not None:
            self._worker = None
            self._disconnect_worker_ui_signals(worker)
            if worker.isRunning() or not worker.isFinished():
                if worker not in self._retiring_workers:
                    self._retiring_workers.append(worker)
                worker.stop()
                if wait_ms > 0:
                    worker.wait(wait_ms)
            else:
                worker.stop()
                worker.deleteLater()
        self._set_listening(False)
        self._set_busy(False)
        self._set_speaking(False)
        self._set_user_audio_level(0.0)
        self._set_assistant_audio_level(0.0)
        self._partial_text = ""
        self._transcribed_text = ""
        self._rag_status = ""
        self._current_navigation = {}
        self._citations = []
        self._current_options = []
        self.partialTextChanged.emit()
        self.transcribedTextChanged.emit()
        self.busyChanged.emit()
        self.ragStatusChanged.emit()
        self.currentNavigationChanged.emit()
        self.citationsChanged.emit()
        self.currentOptionsChanged.emit()

    def _get_assistant_speaking(self) -> bool:
        return bool(self._busy or self._partial_text)

    def _update_assistant_speaking(self) -> None:
        curr = self._get_assistant_speaking()
        if getattr(self, "_last_assistant_speaking", None) != curr:
            self._last_assistant_speaking = curr
            self.assistantSpeakingChanged.emit()

    def _commit_partial_response(self) -> None:
        user_q = self._transcribed_text
        bot_a = self._partial_text
        cites = list(self._citations)
        if user_q or bot_a:
            self._partial_text = ""
            self._transcribed_text = ""
            self._set_busy(False)
            self.partialTextChanged.emit()
            self.transcribedTextChanged.emit()
            self._update_assistant_speaking()
            self.responseReceived.emit({
                "transcribed_input": user_q,
                "text_response": bot_a,
                "citations": cites,
            })

    @Slot()
    def stopAudioPlayback(self) -> None:
        if self._worker:
            self._worker.stop_audio_playback()
        self._set_busy(False)
        self._commit_partial_response()

    @Slot()
    def interruptPlayback(self) -> None:
        """Explicitly interrupt current audio playback and signal barge-in."""
        self.stopAudioPlayback()

    @Slot()
    def startPushToTalk(self) -> None:
        """Compatibility alias for hands-free voice loop."""
        self.startVoiceLoop()

    @Slot()
    def stopPushToTalk(self) -> None:
        """Compatibility alias for stopping audio playback."""
        self.stopAudioPlayback()

    @Slot()
    def togglePushToTalk(self) -> None:
        """Compatibility alias."""
        if self._listening:
            self.stopVoiceLoop()
        else:
            self.startVoiceLoop()

    @Slot(str)
    def _on_text_chunk(self, chunk: str) -> None:
        self._partial_text += chunk
        self.partialTextChanged.emit()
        self._update_assistant_speaking()

    @Slot(str)
    def _on_transcribed_text(self, text: str) -> None:
        if self._partial_text:
            self._commit_partial_response()
        self._partial_text = ""
        self._transcribed_text = text
        self._set_busy(True)
        self.partialTextChanged.emit()
        self.transcribedTextChanged.emit()
        self._update_assistant_speaking()

    @Slot()
    def reconnectVoiceLoop(self) -> None:
        """Manually restart the live voice WebSocket session after an error/disconnect."""
        self.stopVoiceLoop()
        self._set_error("")
        self.startVoiceLoop()

    @Slot(str, str)
    def _on_rag_status(self, status: str, query: str) -> None:
        clean_status = (status or "").strip().lower()
        clean_detail = (query or "").strip()
        if clean_status or clean_detail:
            self._partial_text = ""
            self.partialTextChanged.emit()
            self._update_assistant_speaking()
        if not clean_status and not clean_detail:
            self._rag_status = ""
        elif clean_status in ("connecting", "reconnecting", "slow", "timeout") and clean_detail:
            self._rag_status = clean_detail
        elif clean_status == "searching" and clean_detail.lower().startswith("checking"):
            self._rag_status = clean_detail
        else:
            self._rag_status = "Searching campus records..."
        self.ragStatusChanged.emit()

    @Slot(dict)
    def _on_navigation(self, payload: dict[str, Any]) -> None:
        self._current_navigation = payload
        self.currentNavigationChanged.emit()

    @Slot(list)
    def _on_citations(self, citations: list[Any]) -> None:
        self._citations = citations
        self.citationsChanged.emit()

    @Slot(list)
    def _on_options(self, options: list[Any]) -> None:
        self._current_options = [str(opt) for opt in options] if options else []
        self.currentOptionsChanged.emit()

    @Slot()
    def _on_turn_completed(self) -> None:
        self._rag_status = ""
        self._partial_text = ""
        self._transcribed_text = ""
        self.ragStatusChanged.emit()
        self.partialTextChanged.emit()
        self.transcribedTextChanged.emit()
        self._update_assistant_speaking()

    @Slot(dict)
    def _on_worker_response(self, payload: dict) -> None:
        self._set_busy(self._speaking)
        if not payload.get("transcribed_input") and self._transcribed_text:
            payload["transcribed_input"] = self._transcribed_text
        self._partial_text = ""
        self._transcribed_text = ""
        self._rag_status = ""
        if "options" in payload:
            self._current_options = [str(opt) for opt in payload.get("options", [])]
            self.currentOptionsChanged.emit()
        self.partialTextChanged.emit()
        self.transcribedTextChanged.emit()
        self.ragStatusChanged.emit()
        self.busyChanged.emit()
        self._update_assistant_speaking()
        self.responseReceived.emit(payload)

    @Slot()
    def toggleMute(self) -> None:
        self.setMuted(not self._muted)

    @Slot(bool)
    def setMuted(self, muted: bool) -> None:
        muted = bool(muted)
        if muted == self._muted:
            return
        self._muted = muted
        self.mutedChanged.emit()
        if self._muted:
            self.stopVoiceLoop()
        else:
            self.startVoiceLoop()

    @Slot(str)
    @Slot()
    def triggerLiveGreeting(self, user_name: str | None = None) -> None:
        """Trigger Gemini Live to speak the welcome greeting over the live duplex session."""
        if not self._worker or not self._worker.isRunning():
            self.startVoiceLoop()
        if self._worker:
            self._worker.send_greeting(user_name)

    @Slot()
    def playGreeting(self) -> None:
        """Deprecated alias; triggers Gemini Live spoken greeting."""
        self.triggerLiveGreeting()

    def shutdown(self) -> None:
        self.stopVoiceLoop(wait_ms=2000)
        for worker in list(self._retiring_workers):
            if worker.isRunning():
                worker.stop()
                worker.wait(2000)
            if not worker.isRunning():
                if worker in self._retiring_workers:
                    self._retiring_workers.remove(worker)
                worker.deleteLater()

    def _cleanup_worker(self, worker: _LiveDuplexWorker) -> None:
        if self._worker is worker:
            self._worker = None
        if worker in self._retiring_workers:
            self._retiring_workers.remove(worker)
        worker.deleteLater()

    @Slot(bool)
    def _set_listening(self, value: bool) -> None:
        if value == self._listening:
            return
        self._listening = value
        self.listeningChanged.emit()

    @Slot(bool)
    def _set_busy(self, value: bool) -> None:
        if value == self._busy:
            return
        self._busy = value
        self.busyChanged.emit()
        self._update_assistant_speaking()

    @Slot(bool)
    def _set_speaking(self, value: bool) -> None:
        if value == self._speaking:
            return
        self._speaking = value
        self.speechStateChanged.emit()

    @Slot(float)
    def _set_user_audio_level(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if abs(val - self._user_audio_level) > 0.02:
            self._user_audio_level = val
            self.userAudioLevelChanged.emit()

    @Slot(float)
    def _set_assistant_audio_level(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if abs(val - self._assistant_audio_level) > 0.02:
            self._assistant_audio_level = val
            self.assistantAudioLevelChanged.emit()

    def _get_user_audio_level(self) -> float:
        return self._user_audio_level

    def _get_assistant_audio_level(self) -> float:
        return self._assistant_audio_level

    @Slot(str)
    def _set_error(self, message: str) -> None:
        self._error = message
        self.errorChanged.emit()

    def _get_listening(self) -> bool:
        return self._listening

    def _get_busy(self) -> bool:
        return self._busy or bool(self._transcribed_text)

    def _get_speaking(self) -> bool:
        return self._speaking

    def _get_error(self) -> str:
        return self._error

    def _get_muted(self) -> bool:
        return self._muted

    def _get_partial_text(self) -> str:
        return self._partial_text

    def _get_transcribed_text(self) -> str:
        return self._transcribed_text

    def _get_rag_status(self) -> str:
        return self._rag_status

    def _get_current_navigation(self) -> dict[str, Any]:
        return self._current_navigation

    def _get_citations(self) -> list[Any]:
        return self._citations

    def _get_current_options(self) -> list[str]:
        return self._current_options

    @Slot(float)
    def setOutputGain(self, gain: float) -> None:
        val = max(0.1, min(1.0, float(gain)))
        if abs(val - self._output_gain) > 1e-4:
            self._output_gain = val
            if self._worker:
                self._worker._output_gain = val
            self.outputGainChanged.emit()

    @Slot(float)
    def setMicGain(self, gain: float) -> None:
        val = max(0.1, min(2.0, float(gain)))
        if abs(val - self._mic_gain) > 1e-4:
            self._mic_gain = val
            if self._worker:
                self._worker._mic_gain = val
            self.micGainChanged.emit()

    @Slot(float)
    def setBargeThreshold(self, threshold: float) -> None:
        val = max(300.0, float(threshold))
        if abs(val - self._barge_threshold) > 1e-4:
            self._barge_threshold = val
            if self._worker:
                self._worker._barge_threshold = val
            self.bargeThresholdChanged.emit()

    @Slot(float)
    def setSpeechThreshold(self, threshold: float) -> None:
        val = max(50.0, float(threshold))
        if abs(val - self._speech_threshold) > 1e-4:
            self._speech_threshold = val
            if self._worker:
                self._worker._speech_threshold = val
            self.speechThresholdChanged.emit()

    @Slot(float)
    def setCoolingOffMs(self, ms: float) -> None:
        val = max(50.0, float(ms))
        if abs(val - self._cooling_off_ms) > 1e-4:
            self._cooling_off_ms = val
            if self._worker:
                self._worker._cooling_off_ms = val
            self.coolingOffMsChanged.emit()

    @Slot(float)
    def setSilenceHoldSec(self, sec: float) -> None:
        val = max(0.1, float(sec))
        if abs(val - self._silence_hold_sec) > 1e-4:
            self._silence_hold_sec = val
            if self._worker:
                self._worker._silence_hold_sec = val
            self.silenceHoldSecChanged.emit()

    @Slot(float)
    def setBargeRatio(self, ratio: float) -> None:
        val = max(1.0, float(ratio))
        if abs(val - self._barge_ratio) > 1e-4:
            self._barge_ratio = val
            if self._worker:
                self._worker._barge_ratio = val
            self.bargeRatioChanged.emit()

    def _get_output_gain(self) -> float:
        return self._output_gain

    def _get_mic_gain(self) -> float:
        return self._mic_gain

    def _get_barge_threshold(self) -> float:
        return self._barge_threshold

    def _get_speech_threshold(self) -> float:
        return self._speech_threshold

    def _get_cooling_off_ms(self) -> float:
        return self._cooling_off_ms

    def _get_silence_hold_sec(self) -> float:
        return self._silence_hold_sec

    def _get_barge_ratio(self) -> float:
        return self._barge_ratio

    listening = Property(bool, _get_listening, notify=listeningChanged)
    busy = Property(bool, _get_busy, notify=busyChanged)
    speaking = Property(bool, _get_speaking, notify=speechStateChanged)
    assistantSpeaking = Property(bool, _get_assistant_speaking, notify=assistantSpeakingChanged)
    userAudioLevel = Property(float, _get_user_audio_level, notify=userAudioLevelChanged)
    assistantAudioLevel = Property(float, _get_assistant_audio_level, notify=assistantAudioLevelChanged)
    error = Property(str, _get_error, notify=errorChanged)
    muted = Property(bool, _get_muted, notify=mutedChanged)
    partialText = Property(str, _get_partial_text, notify=partialTextChanged)
    transcribedText = Property(str, _get_transcribed_text, notify=transcribedTextChanged)
    ragStatus = Property(str, _get_rag_status, notify=ragStatusChanged)
    currentNavigation = Property("QVariantMap", _get_current_navigation, notify=currentNavigationChanged)
    citations = Property("QVariantList", _get_citations, notify=citationsChanged)
    currentOptions = Property("QVariantList", _get_current_options, notify=currentOptionsChanged)
    outputGain = Property(float, _get_output_gain, setOutputGain, notify=outputGainChanged)
    micGain = Property(float, _get_mic_gain, setMicGain, notify=micGainChanged)
    bargeThreshold = Property(float, _get_barge_threshold, setBargeThreshold, notify=bargeThresholdChanged)
    speechThreshold = Property(float, _get_speech_threshold, setSpeechThreshold, notify=speechThresholdChanged)
    coolingOffMs = Property(float, _get_cooling_off_ms, setCoolingOffMs, notify=coolingOffMsChanged)
    silenceHoldSec = Property(float, _get_silence_hold_sec, setSilenceHoldSec, notify=silenceHoldSecChanged)
    bargeRatio = Property(float, _get_barge_ratio, setBargeRatio, notify=bargeRatioChanged)


def _remove_recording_file(path: Path) -> None:
    """Remove a completed recording, tolerating Windows handle release lag."""
    for attempt in range(5):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == 4:
                logger.warning("Could not remove temporary recording: %s", path)
                return
            time.sleep(0.1 * (attempt + 1))


def _has_voice(stats: dict[str, float]) -> bool:
    return (
        stats["rms"] >= MIN_AUDIO_RMS
        and stats["peak"] >= MIN_AUDIO_PEAK
        and stats["voiced_ratio"] >= MIN_VOICED_RATIO
    )


def _wav_voice_stats(path: Path) -> dict[str, float]:
    try:
        with wave.open(str(path), "rb") as wav_file:
            frame_rate = max(1, wav_file.getframerate())
            channels = max(1, wav_file.getnchannels())
            frames = wav_file.readframes(wav_file.getnframes())
            if not frames:
                return {"rms": 0.0, "peak": 0.0, "voiced_ratio": 0.0}
            samples = np.frombuffer(frames, dtype="<i2").astype(np.float32)
    except Exception:
        return {"rms": math.inf, "peak": math.inf, "voiced_ratio": 1.0}

    if samples.size == 0:
        return {"rms": 0.0, "peak": 0.0, "voiced_ratio": 0.0}

    if channels > 1 and samples.size >= channels:
        usable = samples[: samples.size - (samples.size % channels)]
        samples = usable.reshape(-1, channels).mean(axis=1)

    rms = float(np.sqrt(np.mean(samples * samples)))
    peak = float(np.max(np.abs(samples)))
    block_size = max(1, int(frame_rate * max(10, VOICE_BLOCK_MS) / 1000))
    block_count = samples.size // block_size
    if block_count <= 0:
        voiced_ratio = 1.0 if rms >= MIN_AUDIO_RMS else 0.0
    else:
        blocks = samples[: block_count * block_size].reshape(block_count, block_size)
        block_rms = np.sqrt(np.mean(blocks * blocks, axis=1))
        voiced_ratio = float(np.mean(block_rms >= MIN_AUDIO_RMS))

    return {"rms": rms, "peak": peak, "voiced_ratio": voiced_ratio}
