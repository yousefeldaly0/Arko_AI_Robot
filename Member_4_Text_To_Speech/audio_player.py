"""Member 4 - audio_player.py
Plays a WAV file on the default speaker and blocks until it ends (no overlapping speech).
"""
import threading
from typing import Optional

from shared.log import log


class AudioPlayer:
    def __init__(self):
        self._lock = threading.Lock()
        self._ready = False
        try:
            import sounddevice as sd  # noqa: F401
            import soundfile as sf    # noqa: F401
            self._ready = True
        except Exception as e:  # missing package or no PortAudio device
            log("TTS", f"ERROR: audio output not available ({e})")

    def is_ready(self) -> bool:
        return self._ready

    def stop(self) -> None:
        if self._ready:
            import sounddevice as sd
            sd.stop()

    def play_wav_blocking(self, path: str) -> Optional[str]:
        """Returns None on success, or an error string."""
        if not self._ready:
            return "audio output not available"
        import numpy as np
        import sounddevice as sd
        import soundfile as sf
        with self._lock:
            try:
                data, sr = sf.read(path, dtype="float32")
            except Exception as e:
                return f"cannot open WAV file {path}: {e}"
            # Pad 300 ms of silence so Windows audio drivers don't clip the last syllable when the stream closes.
            pad_len = int(sr * 0.30)
            pad = np.zeros((pad_len, data.shape[1]), dtype=np.float32) if data.ndim > 1 else np.zeros(pad_len, dtype=np.float32)
            data = np.concatenate([data, pad], axis=0)
            try:
                sd.play(data, sr)
                sd.wait()
            except Exception as e:
                return f"playback failed: {e}"
        return None


class EspSerialAudioPlayer:
    """Streams Kokoro/Piper/Edge audio to the ESP32-2432S028 built-in speaker (GPIO 26 DAC)
    over its USB serial connection (COM12), while animating Arko's talking mouth on screen.
    Falls back to the laptop speaker if the ESP face board is not connected."""

    def __init__(self, face_serial, volume: float = 0.085, fallback_laptop: bool = True):
        self.face_serial = face_serial
        self.volume = max(0.02, min(1.0, float(volume)))
        self.fallback = AudioPlayer() if fallback_laptop else None
        self._lock = threading.Lock()

    def is_ready(self) -> bool:
        return True  # checked dynamically when speaking (connect_boards runs after TTS init)

    def stop(self) -> None:
        if self.fallback:
            self.fallback.stop()

    def play_wav_blocking(self, path: str) -> Optional[str]:
        if not self.face_serial or not self.face_serial.connected() or self.face_serial.port.name().startswith("MOCK"):
            if self.fallback and self.fallback.is_ready():
                return self.fallback.play_wav_blocking(path)
            return "ESP speaker board not connected"

        import numpy as np
        import soundfile as sf
        with self._lock:
            try:
                data, sr = sf.read(path, dtype="float32")
            except Exception as e:
                return f"cannot open audio file {path}: {e}"
            if data.ndim > 1:
                data = data.mean(axis=1)
            # Sweet-spot vocal EQ (balanced right between muffled 1.45x and crispy 1.95x):
            # - Clears boxy mud (<260 Hz cut, 260-750 Hz eased 0.28 -> 0.95)
            # - Smooth vocal clarity lift 1.4-4.2 kHz (peaks at 1.55x around 2.6-3.8 kHz)
            # - Gently tames harsh sibilance (>4.4 kHz rolls off smoothly to 0 by 6.4 kHz)
            target_sr = 16000
            if len(data) > 64:
                freqs = np.fft.rfftfreq(len(data), d=1.0 / sr)
                spec = np.fft.rfft(data)
                eq = np.ones_like(freqs, dtype=np.float32)
                eq[freqs < 260.0] = 0.0
                lo = (freqs >= 260.0) & (freqs < 750.0)
                if lo.any():
                    eq[lo] = np.linspace(0.28, 0.95, int(lo.sum()), dtype=np.float32)
                mid = (freqs >= 750.0) & (freqs < 1800.0)
                if mid.any():
                    eq[mid] = np.linspace(0.95, 1.30, int(mid.sum()), dtype=np.float32)
                pres = (freqs >= 1800.0) & (freqs < 2800.0)
                if pres.any():
                    eq[pres] = np.linspace(1.30, 1.55, int(pres.sum()), dtype=np.float32)
                top = (freqs >= 2800.0) & (freqs <= 4000.0)
                eq[top] = 1.55
                de_ess = (freqs > 4000.0) & (freqs <= 5200.0)
                if de_ess.any():
                    eq[de_ess] = np.linspace(1.55, 1.0, int(de_ess.sum()), dtype=np.float32)
                hi = (freqs > 5200.0) & (freqs <= 6500.0)
                if hi.any():
                    eq[hi] = np.linspace(1.0, 0.0, int(hi.sum()), dtype=np.float32)
                eq[freqs > 6500.0] = 0.0
                spec = spec * eq
                # Ideal frequency-domain sinc resample straight to 16000 Hz (eliminates np.interp grit!)
                if sr != target_sr:
                    n_out = max(1, int(round(len(data) * target_sr / sr)))
                    n_bins = n_out // 2 + 1
                    new_spec = np.zeros(n_bins, dtype=spec.dtype)
                    copy_bins = min(len(spec), n_bins)
                    new_spec[:copy_bins] = spec[:copy_bins]
                    data = (np.fft.irfft(new_spec, n=n_out) * (n_out / float(len(data)))).astype(np.float32)
                else:
                    data = np.fft.irfft(spec, n=len(data)).astype(np.float32)
            # Peak-normalize + gentle leveling (k=1.35 keeps voice clear & even without sounding crushed/loud)
            peak = float(np.max(np.abs(data))) if len(data) > 0 else 0.0
            if peak > 1e-4:
                data = data / peak
            k = 1.35
            data = (np.tanh(data * k) / np.tanh(k)).astype(np.float32)
            # Short 10 ms fade-in / fade-out prevents start/end speaker clicks
            fade = min(int(target_sr * 0.010), len(data) // 4)
            if fade > 1:
                ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
                data[:fade] *= ramp
                data[-fade:] *= ramp[::-1]
            # Send FULL-SCALE 8-bit (0..255) over USB so all 256 levels survive; Arko_Face.ino
            # scales by self.volume inside its 128 kHz 8x Sigma-Delta DAC (+20 dB cleaner SNR!).
            scaled = np.clip(np.round(128.0 + data * 127.0), 0, 255).astype(np.uint8)
            # Pad >= 120 ms silence (128) aligned to 256-sample (2048-byte @ 8x OSR) DMA chunk
            tail_len = int(target_sr * 0.12)
            total = len(scaled) + tail_len
            rem = total % 256
            if rem:
                tail_len += 256 - rem
            pcm_u8 = np.concatenate([scaled, np.full(tail_len, 128, dtype=np.uint8)]).tobytes()
            # Split into <= 48 KB (3.0s) segments so every clip fits even with WiFi heap active
            max_seg = 48 * 1024
            for off in range(0, len(pcm_u8), max_seg):
                err = self.face_serial.send_audio(pcm_u8[off:off + max_seg], sample_rate=target_sr, volume=self.volume)
                if err:
                    log("TTS", f"ESP speaker failed ({err})")
                    return err
            return None
