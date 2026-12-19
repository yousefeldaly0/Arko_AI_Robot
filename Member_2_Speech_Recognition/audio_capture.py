"""Member 2 - audio_capture.py
Records ONE spoken sentence from a microphone (16 kHz, mono, float32 -1..1).
Recording starts when the user starts talking and stops after a short silence.
The microphone is only open while listening, so the robot does not hear its own voice.
"""
import queue
import time
from dataclasses import dataclass, field

import numpy as np

from shared.log import log


@dataclass
class CaptureOptions:
    sample_rate: int = 16000            # whisper wants 16 kHz mono
    speech_threshold: float = 0.008     # minimum voice onset RMS (auto-raises above room noise)
    silence_seconds: float = 1.0        # stop after 1s of quiet (full sentences, but snappier replies)
    wait_for_speech_seconds: float = 8.0  # give up if nobody speaks
    max_seconds: float = 15.0           # allow full sentences before hard cap
    pre_roll_seconds: float = 0.35      # keep a small buffer before the first word


@dataclass
class CaptureResult:
    ok: bool = False                    # device worked
    heard_speech: bool = False          # speech was detected before the timeout
    samples: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    error: str = ""


def _resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or len(x) == 0:
        return x
    n = int(round(len(x) * dst / src))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


class IAudioSource:
    def record_utterance(self, opt: CaptureOptions) -> CaptureResult:
        raise NotImplementedError


class LaptopMicSource(IAudioSource):
    def __init__(self, device=None):
        self.device = device
        self._ready = False
        try:
            import sounddevice as sd
            sd.query_devices(device, "input")
            self._ready = True
        except Exception as e:
            log("STT", f"ERROR: could not open the microphone ({e})")

    def is_ready(self) -> bool:
        return self._ready

    def record_utterance(self, o: CaptureOptions = None) -> CaptureResult:
        o = o or CaptureOptions()
        r = CaptureResult()
        if not self._ready:
            r.error = "microphone not available"
            return r
        import sounddevice as sd

        q: "queue.Queue[np.ndarray]" = queue.Queue()

        def callback(indata, frames, t, status):
            q.put(indata[:, 0].copy())

        # Open at 16 kHz; if the device refuses, use its native rate and resample.
        rate = o.sample_rate
        try:
            stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32",
                                    device=self.device, callback=callback, blocksize=0)
        except Exception:
            rate = int(sd.query_devices(self.device, "input")["default_samplerate"])
            try:
                stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32",
                                        device=self.device, callback=callback, blocksize=0)
            except Exception as e:
                r.error = f"failed to start microphone: {e}"
                return r
        r.ok = True

        sr = o.sample_rate
        chunk = int(sr * 0.03)                                    # 30 ms analysis window
        required_silent = max(5, int(o.silence_seconds / 0.03))
        wait_limit = int(o.wait_for_speech_seconds * sr)
        max_limit = int(o.max_seconds * sr)
        pre_roll = int(o.pre_roll_seconds * sr)
        # Adaptive noise floor: measure ambient room/fan RMS in the first ~210 ms,
        # using the quietest chunks so talking immediately doesn't skew the floor.
        speech_on = o.speech_threshold
        speech_off = speech_on * 0.55
        calib_levels = []
        calibrated = False

        audio = np.zeros(0, dtype=np.float32)
        processed = speech_start = last_loud_end = 0
        speaking = False
        silent_chunks = 0
        wall_limit = o.wait_for_speech_seconds + o.max_seconds + 1.0
        t0 = time.monotonic()

        with stream:
            done = False
            while not done:
                try:
                    block = q.get(timeout=0.05)
                    blocks = [block]
                    while not q.empty():
                        blocks.append(q.get_nowait())
                    audio = np.concatenate([audio, _resample(np.concatenate(blocks), rate, sr)])
                except queue.Empty:
                    pass

                while len(audio) - processed >= chunk:
                    w = audio[processed:processed + chunk]
                    level = float(np.sqrt(np.mean(w * w)))
                    chunk_start = processed
                    processed += chunk

                    if not calibrated:
                        calib_levels.append(level)
                        if len(calib_levels) >= 7:
                            noise_floor = float(np.percentile(calib_levels, 25))
                            speech_on = min(0.035, max(o.speech_threshold, noise_floor * 2.5 + 0.003))
                            speech_off = max(0.004, speech_on * 0.55)
                            calibrated = True
                            # If user already started talking during calibration, catch it immediately
                            if max(calib_levels) >= speech_on:
                                speaking = True
                                speech_start = 0
                                last_loud_end = processed
                                silent_chunks = 0
                        continue

                    if not speaking:
                        if level >= speech_on:
                            speaking = True
                            speech_start = max(0, chunk_start - pre_roll)
                            last_loud_end = processed
                            silent_chunks = 0
                    else:
                        if level >= speech_off:
                            last_loud_end = processed
                            silent_chunks = 0
                        else:
                            silent_chunks += 1
                            if silent_chunks >= required_silent:
                                done = True
                                break
                    if not speaking and processed >= wait_limit:
                        done = True
                        break
                    if speaking and processed - speech_start >= max_limit:
                        done = True
                        break
                if time.monotonic() - t0 > wall_limit:
                    break

        if speaking:
            end = min(len(audio), last_loud_end + pre_roll)
            r.samples = audio[speech_start:end].copy()
            r.heard_speech = True
        return r


class Inmp441Source(IAudioSource):
    """Records one spoken sentence from the INMP441 I2S mic wired to the ESP32-S3 movement board
    (GPIO 4=SCK, 5=WS, 6=SD, L/R=GND) over its USB serial link (460800 baud, framed 16 kHz int16 PCM)."""

    def __init__(self, move_serial):
        self.move_serial = move_serial
        self._ambient_floor = None

    def is_ready(self) -> bool:
        return True  # checked dynamically when listening (connect_boards runs after init)

    def _read_frame(self, timeout_ms: int = 1000):
        """Reads one [0xAA, 0x55, len_lo, len_hi, payload...] frame.
        Returns bytes payload (b'' on EOF), or None on timeout/disconnect."""
        port = self.move_serial.port
        deadline = time.monotonic() + timeout_ms / 1000.0
        # Sync to 0xAA 0x55
        state = 0
        while time.monotonic() < deadline:
            b = port.read_raw(1, int((deadline - time.monotonic()) * 1000))
            if not b:
                return None
            if state == 0:
                if b[0] == 0xAA:
                    state = 1
            else:
                if b[0] == 0x55:
                    break
                state = 1 if b[0] == 0xAA else 0
        else:
            return None

        hdr = port.read_raw(2, 500)
        if len(hdr) < 2:
            return None
        length = hdr[0] | (hdr[1] << 8)
        if length == 0:
            return b""  # clean EOF frame
        payload = port.read_raw(length, 1000)
        return payload if len(payload) == length else None

    def record_utterance(self, o: CaptureOptions = None) -> CaptureResult:
        o = o or CaptureOptions()
        r = CaptureResult()
        if not self.move_serial or not self.move_serial.connected():
            if not self.move_serial or not self.move_serial.connect():
                r.error = "ESP32-S3 mic board not connected"
                return r
        port = self.move_serial.port
        # Wait for MIC_READY handshake (auto-recover once if ESP32-S3 was left streaming from Ctrl+C)
        ready = False
        for attempt in range(2):
            if attempt == 1:
                # Stop any leftover binary mic stream, drain stale bytes, then re-send MIC:START
                port.write_raw(b"S\n")
                t_drain = time.monotonic() + 0.25
                while time.monotonic() < t_drain:
                    if not port.read_raw(4096, 40):
                        break
            else:
                # Drain any stray unread bytes before sending MIC:START
                port.read_raw(4096, 10)

            if not port.write_line("MIC:START"):
                r.error = "failed to send MIC:START to ESP32-S3"
                return r

            wait_s = 5.0 if attempt == 0 else 2.5
            deadline = time.monotonic() + wait_s
            while time.monotonic() < deadline:
                line = port.read_line(int((deadline - time.monotonic()) * 1000))
                if line is None:
                    break
                if line == "MIC_READY":
                    ready = True
                    break
                if line.startswith("ERROR"):
                    r.error = f"ESP32 mic error: {line}"
                    return r
            if ready:
                break
        if not ready:
            r.error = "ESP32-S3 did not reply MIC_READY (check COM11 connection / upload Arko_Movement.ino)"
            return r

        r.ok = True
        sr = o.sample_rate
        chunk = int(sr * 0.03)
        required_silent = max(5, int(min(o.silence_seconds, 0.70) / 0.03))
        wait_limit = int(o.wait_for_speech_seconds * sr)
        max_limit = int(min(o.max_seconds, 8.0) * sr)
        pre_roll = int(o.pre_roll_seconds * sr)

        bg = self._ambient_floor if self._ambient_floor is not None else 0.025
        speech_on = max(0.035, bg * 2.2 + 0.015)
        speech_off = max(bg * 1.5 + 0.012, speech_on * 0.65)
        calib_levels = []
        speech_levels = []
        calibrated = False
        speech_peak = 0.0

        audio = np.zeros(0, dtype=np.float32)
        processed = speech_start = last_loud_end = 0
        speaking = False
        silent_chunks = 0
        loud_streak = 0
        wall_limit = o.wait_for_speech_seconds + min(o.max_seconds, 8.0) + 1.0
        t0 = time.monotonic()
        eof_seen = False

        try:
            done = False
            while not done:
                frame = self._read_frame(timeout_ms=1000)
                if frame is None:
                    r.error = "ESP32 mic stream timed out"
                    break
                if len(frame) == 0:
                    eof_seen = True
                    break
                samples = np.frombuffer(frame, dtype="<i2").astype(np.float32) / 32768.0
                audio = np.concatenate([audio, samples])

                while len(audio) - processed >= chunk:
                    w = audio[processed:processed + chunk]
                    # Remove any residual DC offset before RMS so silence detection stays accurate
                    w_ac = w - float(np.mean(w))
                    level = float(np.sqrt(np.mean(w_ac * w_ac)))
                    chunk_start = processed
                    processed += chunk

                    if not calibrated:
                        calib_levels.append(level)
                        if len(calib_levels) >= 7:
                            # Use 75th percentile (background ceiling, not quietest dip) so room noise
                            # fluctuations never keep the mic stuck recording until max_seconds.
                            measured_bg = float(np.percentile(calib_levels, 75))
                            if self._ambient_floor is not None:
                                bg = min(measured_bg, self._ambient_floor * 1.5)
                            else:
                                bg = measured_bg
                            speech_on = min(0.45, max(0.035, bg * 2.2 + 0.015))
                            speech_off = max(bg * 1.5 + 0.012, speech_on * 0.65)
                            calibrated = True
                            if max(calib_levels) >= speech_on:
                                speaking = True
                                speech_start = 0
                                last_loud_end = processed
                                speech_peak = max(calib_levels)
                                speech_levels.append(speech_peak)
                                silent_chunks = 0
                                loud_streak = 2
                        continue

                    if not speaking:
                        if level >= speech_on:
                            speaking = True
                            speech_start = max(0, chunk_start - pre_roll)
                            last_loud_end = processed
                            speech_peak = level
                            speech_levels.append(level)
                            silent_chunks = 0
                            loud_streak = 2
                    else:
                        if level > speech_peak:
                            speech_peak = level
                        # Dynamic silence cutoff: stay well above background AND below speaker's voice
                        voice_ref = float(np.percentile(speech_levels, 80)) if speech_levels else speech_peak
                        eff_off = max(speech_off, voice_ref * 0.35)
                        if level >= eff_off:
                            speech_levels.append(level)
                            loud_streak += 1
                            if loud_streak >= 2:  # ignore single 30ms room clicks
                                last_loud_end = processed
                                silent_chunks = 0
                            else:
                                silent_chunks += 1
                        else:
                            loud_streak = 0
                            silent_chunks += 1
                        if silent_chunks >= required_silent:
                            done = True
                            break
                    if not speaking and processed >= wait_limit:
                        done = True
                        break
                    if speaking and processed - speech_start >= max_limit:
                        done = True
                        break
                if time.monotonic() - t0 > wall_limit:
                    break
        finally:
            if not eof_seen and port.is_open():
                port.write_raw(b"S\n")
                # Drain remaining frames until EOF marker so COM11 is clean for MOVE commands
                drain_end = time.monotonic() + 1.5
                while time.monotonic() < drain_end:
                    f = self._read_frame(timeout_ms=300)
                    if f is None or len(f) == 0:
                        break

        if calibrated:
            if not speaking:
                self._ambient_floor = bg if self._ambient_floor is None else (
                    self._ambient_floor * 0.7 + bg * 0.3
                )
            elif self._ambient_floor is None:
                self._ambient_floor = bg
            final_off = max(speech_off, (float(np.percentile(speech_levels, 80)) * 0.35) if speech_levels else 0.0)
            log("STT", f"INMP441 bg={bg:.4f} on={speech_on:.4f} off={final_off:.4f} peak={speech_peak:.4f}")

        if speaking:
            end = min(len(audio), last_loud_end + pre_roll)
            clip = audio[speech_start:end].copy()
            if len(clip) > 0:
                clip = clip - float(np.mean(clip))
            r.samples = clip
            r.heard_speech = True
        return r
