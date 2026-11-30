"""In-app Hybrid Acoustic Echo Canceller (PBFDAF + Phase-Invariant Spectral Suppressor).

Combines two complementary stages using the known PCM playback reference
(24 kHz -> 16 kHz resampled) before microphone audio is evaluated for barge-in
or streamed to Gemini Live:

1. **Stage 1 (Linear PBFDAF / Multi-Delay NLMS)**: Cancels phase-coherent
   acoustic echo across a 320 ms tail when speaker and mic clocks are aligned.
2. **Stage 2 (AEC3-Style Phase-Invariant Sub-band Spectral Echo Suppressor)**:
   Maintains a wall-clock 500 ms speaker sub-band power envelope across 16
   frequency bands and scales its residual echo estimate by Stage 1's actual
   linear cancellation ratio. When OS audio buffer jitter (50-350 ms) breaks
   Stage 1's linear phase lock, Stage 2 suppresses speaker echo by ~18-26 dB
   regardless of delay jitter while preserving user voice during double-talk.
"""

from __future__ import annotations

import collections
import threading
import time
from typing import Deque, Tuple

import numpy as np

try:
    from scipy.signal import resample_poly
    _SCIPY_RESAMPLE = True
except ImportError:
    _SCIPY_RESAMPLE = False


def resample_pcm_to_16k(samples_f32: np.ndarray, src_rate: int, dst_rate: int = 16000) -> np.ndarray:
    """Resample float32 mono audio from `src_rate` to `dst_rate` (default 24 kHz -> 16 kHz)."""
    if samples_f32.size == 0 or src_rate == dst_rate:
        return samples_f32.astype(np.float32, copy=False)
    if _SCIPY_RESAMPLE:
        from math import gcd
        g = gcd(int(dst_rate), int(src_rate))
        up = int(dst_rate) // g
        down = int(src_rate) // g
        return resample_poly(samples_f32, up, down, padtype="line").astype(np.float32, copy=False)
    out_len = max(1, int(round(samples_f32.size * (dst_rate / float(src_rate)))))
    x_old = np.linspace(0.0, 1.0, samples_f32.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, out_len, endpoint=False)
    return np.interp(x_new, x_old, samples_f32).astype(np.float32, copy=False)


class AcousticEchoCanceller:
    """Thread-safe Hybrid Linear PBFDAF + Phase-Invariant Sub-band Spectral Suppressor."""

    def __init__(
        self,
        mic_sample_rate: int = 16000,
        block_size: int = 640,
        num_partitions: int = 8,
        step_size: float = 0.55,
        regularization: float = 1e-3,
        leakage: float = 0.9995,
        max_ref_queue_seconds: float = 0.6,
        spectral_suppression: bool = True,
        spectral_window_sec: float = 0.50,
        spectral_oversubtract: float = 1.8,
        spectral_floor: float = 0.04,
        num_subbands: int = 16,
    ) -> None:
        self.mic_sample_rate = int(mic_sample_rate)
        self.block_size = int(block_size)
        self.num_partitions = max(1, int(num_partitions))
        self.fft_size = 2 * self.block_size
        self.num_bins = self.fft_size // 2 + 1
        self.step_size = float(step_size)
        self.regularization = float(regularization)
        self.leakage = float(leakage)
        self.spectral_suppression = bool(spectral_suppression)
        self.spectral_window_sec = max(0.1, float(spectral_window_sec))
        self.spectral_oversubtract = float(spectral_oversubtract)
        self.spectral_floor = float(spectral_floor)
        self._max_ref_samples = max(
            self.block_size * 4,
            int(self.mic_sample_rate * max_ref_queue_seconds),
        )

        self._lock = threading.Lock()
        self._ref_chunks: Deque[np.ndarray] = collections.deque()
        self._ref_total_samples = 0
        self._rms_history: Deque[Tuple[float, float]] = collections.deque(maxlen=64)
        self._resample_tail = np.zeros(0, dtype=np.float32)
        self._resample_src_rate = 0

        # Stage 1: Linear PBFDAF state
        self._prev_ref = np.zeros(self.block_size, dtype=np.float32)
        self._x_fd = np.zeros((self.num_partitions, self.num_bins), dtype=np.complex64)
        self._weights = np.zeros((self.num_partitions, self.num_bins), dtype=np.complex64)
        self._ref_power_ema = np.full(self.num_bins, self.regularization, dtype=np.float32)
        self._stage1_residual_ratio_ema = 1.0
        self._last_erle_db = 0.0

        # Stage 2: Phase-invariant wall-clock sub-band spectral echo suppressor
        self._spec_bins = self.block_size // 2 + 1
        self._num_subbands = max(4, int(num_subbands))
        self._band_edges = np.linspace(0, self._spec_bins, self._num_subbands + 1, dtype=np.int32)
        self._spec_history: Deque[Tuple[float, np.ndarray]] = collections.deque(maxlen=40)
        self._band_coupling = np.full(self._num_subbands, 0.45, dtype=np.float32)
        self._prev_band_ref = np.zeros(self._num_subbands, dtype=np.float32)
        self._prev_bin_gains = np.ones(self._spec_bins, dtype=np.float32)
        self._coupling_updates = 0

    def reset(self) -> None:
        """Reset all filter weights and reference buffers."""
        with self._lock:
            self._ref_chunks.clear()
            self._ref_total_samples = 0
            self._rms_history.clear()
            self._spec_history.clear()
            self._prev_ref.fill(0.0)
            self._x_fd.fill(0.0)
            self._weights.fill(0.0)
            self._ref_power_ema.fill(self.regularization)
            self._stage1_residual_ratio_ema = 1.0
            self._band_coupling.fill(0.45)
            self._prev_band_ref.fill(0.0)
            self._prev_bin_gains.fill(1.0)
            self._coupling_updates = 0
            self._last_erle_db = 0.0

    def clear_reference_queue(self) -> None:
        """Flush queued future speaker reference (e.g. on barge-in) while keeping learned acoustics."""
        with self._lock:
            self._ref_chunks.clear()
            self._ref_total_samples = 0

    def _power_to_subbands(self, bin_power: np.ndarray) -> np.ndarray:
        bands = np.empty(self._num_subbands, dtype=np.float32)
        edges = self._band_edges
        for b in range(self._num_subbands):
            lo, hi = int(edges[b]), int(edges[b + 1])
            bands[b] = float(np.mean(bin_power[lo:hi])) if hi > lo else 0.0
        return bands

    def _subbands_to_bins(self, band_vals: np.ndarray) -> np.ndarray:
        bins = np.empty(self._spec_bins, dtype=np.float32)
        edges = self._band_edges
        for b in range(self._num_subbands):
            lo, hi = int(edges[b]), int(edges[b + 1])
            if hi > lo:
                bins[lo:hi] = band_vals[b]
        return bins

    def _record_speaker_spectra_locked(self, samples_16k: np.ndarray, ts: float) -> None:
        if samples_16k.size == 0:
            return
        n = samples_16k.size
        blk = self.block_size
        if n < blk:
            padded = np.zeros(blk, dtype=np.float32)
            padded[:n] = samples_16k
            spec = np.abs(np.fft.rfft(padded)) ** 2
            self._spec_history.append((ts, self._power_to_subbands(spec)))
            return
        hop = blk // 2
        for start in range(0, n - blk + 1, hop):
            seg = samples_16k[start : start + blk]
            spec = np.abs(np.fft.rfft(seg)) ** 2
            seg_ts = ts + (start / float(self.mic_sample_rate))
            self._spec_history.append((seg_ts, self._power_to_subbands(spec)))

    def feed_speaker_pcm(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 24000,
        now: float | None = None,
    ) -> float:
        """Push played int16 speaker PCM into the reference buffer.

        Returns the int16-scale RMS of the chunk.
        """
        if not pcm_bytes:
            return 0.0
        raw = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
        if raw.size == 0:
            return 0.0
        rms_int16 = float(np.sqrt(np.mean(raw * raw)))
        samples_norm = raw / 32768.0
        ts = time.monotonic() if now is None else float(now)

        with self._lock:
            if sample_rate != self.mic_sample_rate:
                overlap_src = 24
                if self._resample_src_rate != sample_rate or self._resample_tail.size != overlap_src:
                    self._resample_tail = np.zeros(overlap_src, dtype=np.float32)
                    self._resample_src_rate = sample_rate
                combined = np.concatenate((self._resample_tail, samples_norm))
                resampled_all = resample_pcm_to_16k(combined, src_rate=sample_rate, dst_rate=self.mic_sample_rate)
                overlap_dst = int(round(overlap_src * (self.mic_sample_rate / float(sample_rate))))
                resampled = resampled_all[overlap_dst:]
                self._resample_tail = combined[-overlap_src:].copy()
            else:
                resampled = samples_norm

            self._ref_chunks.append(resampled)
            self._ref_total_samples += resampled.size
            while self._ref_total_samples > self._max_ref_samples and len(self._ref_chunks) > 1:
                dropped = self._ref_chunks.popleft()
                self._ref_total_samples -= dropped.size
            self._rms_history.append((ts, rms_int16))
            self._record_speaker_spectra_locked(resampled, ts)
        return rms_int16

    def recent_speaker_rms(self, window_sec: float = 0.35, now: float | None = None) -> float:
        """Return peak speaker RMS (int16 scale) observed within the last `window_sec`."""
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - max(0.0, float(window_sec))
        with self._lock:
            while self._rms_history and self._rms_history[0][0] < cutoff:
                self._rms_history.popleft()
            if not self._rms_history:
                return 0.0
            return max(val for _, val in self._rms_history)

    @property
    def last_erle_db(self) -> float:
        """Most recent Echo Return Loss Enhancement in dB (diagnostic metric)."""
        return self._last_erle_db

    def _pull_ref_block_locked(self, length: int) -> np.ndarray:
        if self._ref_total_samples <= 0:
            return np.zeros(length, dtype=np.float32)

        out = np.zeros(length, dtype=np.float32)
        filled = 0
        while filled < length and self._ref_chunks:
            head = self._ref_chunks[0]
            need = length - filled
            if head.size <= need:
                out[filled : filled + head.size] = head
                filled += head.size
                self._ref_chunks.popleft()
                self._ref_total_samples -= head.size
            else:
                out[filled:length] = head[:need]
                self._ref_chunks[0] = head[need:]
                self._ref_total_samples -= need
                filled = length
        return out

    def _recent_ref_subband_envelope_locked(self, ts: float) -> np.ndarray | None:
        cutoff = ts - self.spectral_window_sec
        while self._spec_history and self._spec_history[0][0] < cutoff:
            self._spec_history.popleft()
        if not self._spec_history:
            return None
        stacked = np.stack([spec for _, spec in self._spec_history], axis=0)
        return np.max(stacked, axis=0)

    def _apply_spectral_suppressor_locked(
        self,
        block: np.ndarray,
        ts: float,
        stage1_residual_ratio: float,
    ) -> np.ndarray:
        """Zero-delay sub-band Wiener echo suppressor scaled by Stage 1's residual ratio."""
        ref_bands = self._recent_ref_subband_envelope_locked(ts)
        if ref_bands is None or float(np.sum(ref_bands)) < 1e-6:
            self._prev_band_ref.fill(0.0)
            self._prev_bin_gains = 0.5 * self._prev_bin_gains + 0.5
            return block

        # If Stage 1 linear PBFDAF already cancelled > 85% of echo energy, skip heavy
        # spectral suppression so near-end double-talk voice stays completely uncolored.
        if stage1_residual_ratio < 0.15:
            self._prev_bin_gains = 0.5 * self._prev_bin_gains + 0.5
            return block

        self._prev_band_ref = 0.35 * self._prev_band_ref + 0.65 * ref_bands
        smooth_ref = self._prev_band_ref

        spec_mic = np.fft.rfft(block, n=self.block_size)
        mic_bin_pow = (spec_mic.real ** 2 + spec_mic.imag ** 2).astype(np.float32)
        mic_bands = self._power_to_subbands(mic_bin_pow)

        total_mic = float(np.sum(mic_bands)) + 1e-12
        total_ref = float(np.sum(smooth_ref)) + 1e-12

        # Only adapt acoustic coupling when mic actually has audible signal (not initial buffer silence)
        pred_echo_bands = self._band_coupling * smooth_ref * stage1_residual_ratio
        total_pred_echo = float(np.sum(pred_echo_bands)) + 1e-12
        is_double_talk = (self._coupling_updates >= 5) and (total_mic > 2.6 * total_pred_echo)

        if total_mic > 1e-4 and total_ref > 1e-4 and not is_double_talk:
            active = smooth_ref > (float(np.max(smooth_ref)) * 0.03)
            if np.any(active):
                inst_coupling = np.clip(
                    mic_bands[active] / (smooth_ref[active] * max(stage1_residual_ratio, 0.15) + 1e-8),
                    0.05,
                    2.0,
                )
                alpha = 0.25 if self._coupling_updates < 5 else 0.10
                self._band_coupling[active] = (1.0 - alpha) * self._band_coupling[active] + alpha * inst_coupling
                self._coupling_updates += 1
                pred_echo_bands = self._band_coupling * smooth_ref * stage1_residual_ratio

        oversub = 0.85 if is_double_talk else self.spectral_oversubtract
        floor = 0.25 if is_double_talk else self.spectral_floor

        band_gains = np.clip(
            1.0 - oversub * (pred_echo_bands / (mic_bands + 1e-9)),
            floor,
            1.0,
        ).astype(np.float32)
        target_bin_gains = self._subbands_to_bins(band_gains)
        # Smooth gains slightly over time to prevent musical-noise artifacts
        smooth_gains = 0.30 * self._prev_bin_gains + 0.70 * target_bin_gains
        self._prev_bin_gains = smooth_gains

        return np.fft.irfft(spec_mic * smooth_gains, n=self.block_size).astype(np.float32)

    def process_mic_pcm(self, mic_pcm_bytes: bytes, now: float | None = None) -> bytes:
        """Cancel speaker echo from one int16 mono mic PCM frame and return cleaned PCM bytes."""
        if not mic_pcm_bytes:
            return mic_pcm_bytes

        mic_i16 = np.frombuffer(mic_pcm_bytes, dtype=np.int16)
        if mic_i16.size != self.block_size:
            return mic_pcm_bytes

        d = mic_i16.astype(np.float32) / 32768.0
        cleaned = self.process_mic_block(d, now=now)
        return np.clip(np.round(cleaned * 32768.0), -32768, 32767).astype(np.int16).tobytes()

    def process_mic_block(self, mic_block: np.ndarray, now: float | None = None) -> np.ndarray:
        """Cancel speaker echo from one float32 mic block of length `self.block_size`."""
        d = np.asarray(mic_block, dtype=np.float32)
        if d.size != self.block_size:
            return d

        ts = time.monotonic() if now is None else float(now)

        with self._lock:
            ref = self._pull_ref_block_locked(self.block_size)

            # Stage 1: Linear PBFDAF (overlap-save)
            x_time = np.concatenate((self._prev_ref, ref))
            self._prev_ref = ref
            x_new = np.fft.rfft(x_time, n=self.fft_size).astype(np.complex64)

            if self.num_partitions > 1:
                self._x_fd[1:] = self._x_fd[:-1]
            self._x_fd[0] = x_new

            ref_bin_power = np.sum(np.abs(self._x_fd) ** 2, axis=0)
            total_ref_energy = float(np.sum(ref_bin_power))

            d_energy = float(np.dot(d, d)) + 1e-12
            if total_ref_energy >= 1e-6:
                y_fd = np.sum(self._weights * self._x_fd, axis=0)
                y_hat = np.fft.irfft(y_fd, n=self.fft_size)[self.block_size :].astype(np.float32)
                e = d - y_hat

                e_energy = float(np.dot(e, e)) + 1e-12
                if e_energy > 1.6 * d_energy:
                    self._weights *= 0.5
                    e = d
                    e_energy = d_energy
                else:
                    ref_rms = float(np.sqrt(np.mean(ref * ref)))
                    d_rms = float(np.sqrt(d_energy / self.block_size))
                    e_rms = float(np.sqrt(e_energy / self.block_size))

                    effective_mu = self.step_size
                    is_dt_stage1 = d_rms > 2.5 * max(ref_rms, 1e-4) and e_rms > 0.7 * d_rms
                    if is_dt_stage1:
                        effective_mu *= 0.08
                    elif d_energy > 1e-4:
                        inst_res = min(1.0, e_energy / d_energy)
                        # Track Stage 1 lock fast downward, very slowly upward so sudden
                        # near-end user speech doesn't falsely re-engage heavy Stage 2 suppression.
                        res_alpha = 0.22 if inst_res < self._stage1_residual_ratio_ema else 0.02
                        self._stage1_residual_ratio_ema = (1.0 - res_alpha) * self._stage1_residual_ratio_ema + res_alpha * inst_res

                    self._ref_power_ema = 0.7 * self._ref_power_ema + 0.3 * ref_bin_power
                    norm = self._ref_power_ema + self.regularization

                    e_padded = np.concatenate((np.zeros(self.block_size, dtype=np.float32), e))
                    e_fd = np.fft.rfft(e_padded, n=self.fft_size).astype(np.complex64)

                    grad_fd = (np.conj(self._x_fd) * e_fd[np.newaxis, :]) / norm[np.newaxis, :]
                    grad_time = np.fft.irfft(grad_fd, n=self.fft_size, axis=1)
                    grad_time[:, self.block_size :] = 0.0
                    grad_constrained = np.fft.rfft(grad_time, n=self.fft_size, axis=1).astype(np.complex64)

                    self._weights = self.leakage * self._weights + (effective_mu * grad_constrained)
            else:
                e = d

            # Stage 2: Phase-invariant wall-clock sub-band spectral echo suppression
            if self.spectral_suppression:
                out = self._apply_spectral_suppressor_locked(e, ts, self._stage1_residual_ratio_ema)
            else:
                out = e

            out_energy = float(np.dot(out, out)) + 1e-12
            self._last_erle_db = float(10.0 * np.log10(d_energy / out_energy)) if total_ref_energy >= 1e-6 else 0.0
            return out
