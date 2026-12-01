"""Unit tests for the in-app Partitioned Block FDAF Acoustic Echo Canceller."""

from __future__ import annotations

import time
import numpy as np

from access_control.audio_io.echo_canceller import AcousticEchoCanceller, resample_pcm_to_16k


def _make_speech_like_signal(num_samples: int, seed: int = 42) -> np.ndarray:
    """Generate a broadband, speech-band colored signal (300 Hz - 4 kHz) in [-0.6, 0.6]."""
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(num_samples).astype(np.float32)
    # Simple moving-average coloring + amplitude modulation like speech syllables
    kernel = np.array([0.2, 0.3, 0.3, 0.2], dtype=np.float32)
    colored = np.convolve(white, kernel, mode="same")
    t = np.arange(num_samples, dtype=np.float32) / 16000.0
    envelope = 0.55 + 0.45 * np.sin(2.0 * np.pi * 3.5 * t)
    sig = colored * envelope
    sig /= max(float(np.max(np.abs(sig))), 1e-6)
    return (sig * 0.55).astype(np.float32)


def test_cancels_delayed_room_echo_from_24khz_speaker_reference():
    block = 640  # 40 ms @ 16 kHz
    aec = AcousticEchoCanceller(mic_sample_rate=16000, block_size=block, num_partitions=8)

    # 3.2 seconds of speaker audio @ 24 kHz
    n_blocks = 80
    n_16k = n_blocks * block
    n_24k = int(round(n_16k * 1.5))
    spk_24k = _make_speech_like_signal(n_24k, seed=7)
    spk_16k = resample_pcm_to_16k(spk_24k, src_rate=24000, dst_rate=16000)[:n_16k]

    # Simulated room impulse response: 80 ms direct delay (1280 samples) + two reflections
    rir = np.zeros(2600, dtype=np.float32)
    rir[1280] = 0.55
    rir[1760] = 0.22
    rir[2240] = 0.10
    mic_echo = np.convolve(spk_16k, rir, mode="full")[:n_16k].astype(np.float32)

    tail_in_energy = 0.0
    tail_out_energy = 0.0
    for i in range(n_blocks):
        s24_start = int(i * block * 1.5)
        s24_end = int((i + 1) * block * 1.5)
        spk_pcm = np.clip(np.round(spk_24k[s24_start:s24_end] * 32768.0), -32768, 32767).astype(np.int16).tobytes()
        aec.feed_speaker_pcm(spk_pcm, sample_rate=24000)

        m_start = i * block
        m_end = (i + 1) * block
        mic_pcm = np.clip(np.round(mic_echo[m_start:m_end] * 32768.0), -32768, 32767).astype(np.int16).tobytes()
        out_pcm = aec.process_mic_pcm(mic_pcm)
        out_f = np.frombuffer(out_pcm, dtype=np.int16).astype(np.float32) / 32768.0

        # Measure converged performance over the second half of the stream
        if i >= n_blocks // 2:
            tail_in_energy += float(np.dot(mic_echo[m_start:m_end], mic_echo[m_start:m_end]))
            tail_out_energy += float(np.dot(out_f, out_f))

    erle_db = 10.0 * np.log10(tail_in_energy / max(tail_out_energy, 1e-12))
    assert erle_db >= 12.0, f"Expected >= 12 dB echo cancellation, got {erle_db:.2f} dB"


def test_passes_near_end_speech_untouched_when_speaker_silent():
    block = 640
    aec = AcousticEchoCanceller(mic_sample_rate=16000, block_size=block)
    user_sig = _make_speech_like_signal(block, seed=99)
    user_pcm = np.clip(np.round(user_sig * 32768.0), -32768, 32767).astype(np.int16).tobytes()

    out_pcm = aec.process_mic_pcm(user_pcm)
    assert out_pcm == user_pcm


def test_double_talk_preserves_user_voice_while_cancelling_echo():
    block = 640
    aec = AcousticEchoCanceller(mic_sample_rate=16000, block_size=block, num_partitions=8)

    n_blocks = 70
    n_16k = n_blocks * block
    spk_16k = _make_speech_like_signal(n_16k, seed=11)
    user_16k = _make_speech_like_signal(n_16k, seed=29) * 0.45

    # 60 ms delay (960 samples)
    rir = np.zeros(1400, dtype=np.float32)
    rir[960] = 0.50
    rir[1120] = 0.18
    echo = np.convolve(spk_16k, rir, mode="full")[:n_16k].astype(np.float32)

    # First 50 blocks: echo only so filter converges; last 20 blocks: user speaks over echo
    out_double_talk = []
    user_double_talk = []
    for i in range(n_blocks):
        s0, s1 = i * block, (i + 1) * block
        spk_pcm = np.clip(np.round(spk_16k[s0:s1] * 32768.0), -32768, 32767).astype(np.int16).tobytes()
        aec.feed_speaker_pcm(spk_pcm, sample_rate=16000)

        mic_blk = echo[s0:s1] if i < 50 else (echo[s0:s1] + user_16k[s0:s1])
        out_blk = aec.process_mic_block(mic_blk)
        if i >= 50:
            out_double_talk.append(out_blk)
            user_double_talk.append(user_16k[s0:s1])

    cleaned = np.concatenate(out_double_talk)
    target = np.concatenate(user_double_talk)
    corr = float(np.corrcoef(cleaned, target)[0, 1])
    assert corr >= 0.85, f"Expected strong user speech preservation during double-talk (corr={corr:.3f})"


def test_recent_speaker_rms_rolling_window_and_latency():
    aec = AcousticEchoCanceller(mic_sample_rate=16000, block_size=640)
    loud = np.full(960, 4000, dtype=np.int16).tobytes()
    quiet = np.full(960, 100, dtype=np.int16).tobytes()

    aec.feed_speaker_pcm(loud, sample_rate=24000, now=1.0)
    aec.feed_speaker_pcm(quiet, sample_rate=24000, now=1.1)

    # Within 350 ms window, peak RMS from the loud chunk is still retained (prevents pause false barge-in)
    assert aec.recent_speaker_rms(window_sec=0.35, now=1.30) >= 3900.0
    # After 350 ms past the loud chunk, only quiet chunk remains
    assert aec.recent_speaker_rms(window_sec=0.35, now=1.40) <= 150.0
    # After window expires completely -> 0.0
    assert aec.recent_speaker_rms(window_sec=0.35, now=1.60) == 0.0

    # Performance sanity check: 25 blocks (1 second of audio) should take << 100 ms
    mic_blk = np.zeros(640, dtype=np.float32)
    t0 = time.monotonic()
    for _ in range(25):
        aec.process_mic_block(mic_blk)
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert elapsed_ms < 150.0


def test_spectral_suppressor_crushes_echo_under_variable_os_buffer_jitter():
    """Verify Stage 2 suppresses speaker echo even when OS buffer jitter breaks linear phase lock."""
    block = 640  # 40 ms @ 16 kHz
    aec = AcousticEchoCanceller(mic_sample_rate=16000, block_size=block, num_partitions=8)

    rng = np.random.default_rng(123)
    n_blocks = 60
    n_16k = n_blocks * block
    spk_16k = _make_speech_like_signal(n_16k, seed=55)

    # Simulate unclocked OS audio buffer jitter: every block has a different random delay (120..260 ms)
    # and nonlinear harmonic distortion so linear NLMS alone cannot phase-lock.
    in_energy = 0.0
    out_energy = 0.0
    for i in range(n_blocks):
        ts = 10.0 + i * 0.04
        s0, s1 = i * block, (i + 1) * block
        spk_pcm = np.clip(np.round(spk_16k[s0:s1] * 32768.0), -32768, 32767).astype(np.int16).tobytes()
        aec.feed_speaker_pcm(spk_pcm, sample_rate=16000, now=ts)

        delay_samples = int(rng.integers(1920, 4160))  # 120 ms - 260 ms random jitter per frame!
        if s0 >= delay_samples:
            src = spk_16k[s0 - delay_samples : s1 - delay_samples]
            # Mild nonlinear clipping + acoustic coupling gain 0.45
            mic_echo = np.tanh(src * 1.4) * 0.40
        else:
            mic_echo = np.zeros(block, dtype=np.float32)

        cleaned = aec.process_mic_block(mic_echo, now=ts)
        if i >= 20:
            in_energy += float(np.dot(mic_echo, mic_echo))
            out_energy += float(np.dot(cleaned, cleaned))

    suppression_db = 10.0 * np.log10(in_energy / max(out_energy, 1e-12))
    assert suppression_db >= 15.0, f"Expected >= 15 dB echo suppression under OS jitter, got {suppression_db:.2f} dB"


def test_detect_pipewire_aec_active():
    from types import SimpleNamespace
    from unittest.mock import patch
    from access_control.ui.access_control_gui.controllers.chatbot_controller import detect_pipewire_aec_active

    # Windows always returns False
    with patch("access_control.ui.access_control_gui.controllers.chatbot_controller.os.name", "nt"):
        assert detect_pipewire_aec_active() is False

    # Linux with kiosk_aec_source active returns True
    fake_ok = SimpleNamespace(returncode=0, stdout="Server Name: PipeWire\nDefault Source: kiosk_aec_source\n")
    with patch("access_control.ui.access_control_gui.controllers.chatbot_controller.os.name", "posix"):
        with patch("access_control.ui.access_control_gui.controllers.chatbot_controller.subprocess.run", return_value=fake_ok):
            assert detect_pipewire_aec_active() is True

    # Linux with raw USB mic default returns False
    fake_raw = SimpleNamespace(returncode=0, stdout="Server Name: PipeWire\nDefault Source: alsa_input.usb-generic\n")
    with patch("access_control.ui.access_control_gui.controllers.chatbot_controller.os.name", "posix"):
        with patch("access_control.ui.access_control_gui.controllers.chatbot_controller.subprocess.run", return_value=fake_raw):
            assert detect_pipewire_aec_active() is False
