"""Member 4 - text_to_speech.py
speak(text) blocks until the audio has finished playing.
  1. VoiceTuT-TTS server (http://127.0.0.1:5005/tts, Egyptian "Mohammed" voice, GPU)
  2. Piper (CPU, local .onnx voices) as fallback - or as the main engine with mode="piper"
"""
import asyncio
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Optional

from shared.log import log
from shared.robot_commands import TtsResult
from shared.utf8 import is_mostly_arabic, utf8_truncate

from .audio_player import AudioPlayer


@dataclass
class TtsConfig:
    piper_exe: str = "piper/piper.exe"
    arabic_voice: str = "voices/ar_JO-kareem-medium.onnx"
    english_voice: str = "voices/en_US-lessac-high.onnx"
    max_chars: int = 400
    # "kokoro"   = Kokoro-82M ONNX offline on CPU for English (0 GB VRAM) + Edge/Piper for Arabic
    # "edge"     = Microsoft Edge neural TTS (0 GB VRAM, Piper offline fallback)
    # "voicetut" = VoiceTuT for everything (Piper only if the server is down)
    # "arabic"   = VoiceTuT for Arabic replies, Piper for English replies
    # "piper"    = Piper only (offline, fastest local, 0 GB VRAM)
    mode: str = "kokoro"
    kokoro_model: str = "models/kokoro/kokoro-v1.0.onnx"
    kokoro_voices: str = "models/kokoro/voices-v1.0.bin"
    kokoro_voice: str = "af_heart"
    kokoro_speed: float = 1.0
    auto_download: bool = True
    edge_english_voice: str = "en-US-GuyNeural"
    edge_arabic_voice: str = "ar-EG-ShakirNeural"
    edge_timeout: int = 5
    voicetut_url: str = "http://127.0.0.1:5005/tts"
    voicetut_speaker: str = "Mohammed"
    voicetut_timeout: int = 30


def sanitize(text: str, max_chars: int) -> str:
    """Removes markdown noise and emojis, joins lines, squeezes spaces, cuts on a character boundary."""
    out = []
    last_space = True
    for c in text:
        if c in "*_#`~":
            continue
        if ord(c) >= 0x1F000 or (0x2600 <= ord(c) <= 0x27BF):  # emojis & dingbats break TTS prosody
            continue
        if c in "\n\r\t":
            c = " "
        space = c == " "
        if space and last_space:
            continue
        out.append(c)
        last_space = space
    return utf8_truncate("".join(out).strip(), max_chars)


class TextToSpeech:
    def __init__(self, cfg: Optional[TtsConfig] = None, player: Optional[AudioPlayer] = None):
        self.cfg = cfg or TtsConfig()
        self.player = player or AudioPlayer()
        self._lock = threading.Lock()
        self._http = None
        self._kokoro_engine = None
        self.last_play_started = 0.0   # perf_counter() when the last reply started playing

    # ------------------------------------------------------------ engines
    def _kokoro(self, text: str, wav_path: str) -> Optional[str]:
        try:
            import soundfile as sf
            from kokoro_onnx import Kokoro
        except ImportError:
            return "kokoro-onnx is not installed (pip install kokoro-onnx)"
        model = os.path.abspath(self.cfg.kokoro_model)
        voices = os.path.abspath(self.cfg.kokoro_voices)
        if self.cfg.auto_download and (not os.path.exists(model) or not os.path.exists(voices)):
            from shared.model_downloader import ensure_kokoro_models
            dl_err = ensure_kokoro_models(model, voices)
            if dl_err:
                return dl_err
        if not os.path.exists(model) or not os.path.exists(voices):
            return f"kokoro model files missing in {os.path.dirname(model)}"
        try:
            if self._kokoro_engine is None:
                self._kokoro_engine = Kokoro(model, voices)
            samples, sr = self._kokoro_engine.create(
                text, voice=self.cfg.kokoro_voice, speed=self.cfg.kokoro_speed, lang="en-us"
            )
            sf.write(wav_path, samples, sr)
        except Exception as e:
            return f"kokoro failed ({e})"
        return None
    def _edge_tts(self, text: str, arabic: bool, audio_path: str) -> Optional[str]:
        try:
            import edge_tts
        except ImportError:
            return "edge-tts is not installed (pip install edge-tts)"
        voice = self.cfg.edge_arabic_voice if arabic else self.cfg.edge_english_voice

        async def _save():
            await edge_tts.Communicate(text, voice).save(audio_path)

        try:
            asyncio.run(asyncio.wait_for(_save(), timeout=self.cfg.edge_timeout))
        except asyncio.TimeoutError:
            return f"edge-tts timed out after {self.cfg.edge_timeout}s"
        except Exception as e:
            return f"edge-tts failed ({e})"
        if not os.path.exists(audio_path) or os.path.getsize(audio_path) == 0:
            return "edge-tts returned empty audio"
        return None

    def _voicetut(self, text: str, wav_path: str) -> Optional[str]:
        import requests
        if self._http is None:
            self._http = requests.Session()
        try:
            res = self._http.post(self.cfg.voicetut_url,
                                  json={"text": text, "speaker": self.cfg.voicetut_speaker},
                                  timeout=(1, self.cfg.voicetut_timeout))
        except requests.ConnectionError:
            return "VoiceTuT server is not running (start_voicetut.bat)"
        except requests.Timeout:
            return f"VoiceTuT did not answer within {self.cfg.voicetut_timeout}s"
        if res.status_code != 200 or not res.content:
            return f"VoiceTuT HTTP {res.status_code}: {res.text[:200]}"
        with open(wav_path, "wb") as f:
            f.write(res.content)
        return None

    def _piper(self, text: str, arabic: bool, wav_path: str) -> Optional[str]:
        exe = os.path.abspath(self.cfg.piper_exe)
        voice = os.path.abspath(self.cfg.arabic_voice if arabic else self.cfg.english_voice)
        if not os.path.exists(exe):
            return "piper not found: " + exe
        if not os.path.exists(voice):
            return "voice model not found: " + voice
        try:
            p = subprocess.run([exe, "--model", voice, "--output_file", wav_path],
                               input=(text + "\n").encode("utf-8"),
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               cwd=os.path.dirname(exe), timeout=60)
        except subprocess.TimeoutExpired:
            return "piper timed out"
        if p.returncode != 0 or not os.path.exists(wav_path):
            err = p.stderr.decode("utf-8", errors="replace").strip().splitlines()[-1:] or [""]
            return f"piper failed (exit code {p.returncode}) {err[0]}"
        return None

    # ------------------------------------------------------------ public
    def warmup(self) -> None:
        """Loads Kokoro and runs one silent synthesis so the first reply is not slow."""
        if self.cfg.mode != "kokoro":
            return
        fd, wav = tempfile.mkstemp(prefix="arko_warm_", suffix=".wav")
        os.close(fd)
        try:
            t0 = time.perf_counter()
            err = self._kokoro("Hello there.", wav)
            if err:
                log("TTS", f"warm-up failed: {err}")
            else:
                log("TTS", f"Kokoro ({self.cfg.kokoro_voice}) ready in {time.perf_counter() - t0:.1f}s")
        finally:
            try:
                os.remove(wav)
            except OSError:
                pass

    def speak(self, raw_text: str) -> TtsResult:
        with self._lock:
            r = TtsResult()
            text = sanitize(raw_text, self.cfg.max_chars)
            if not text:
                r.error = "nothing to say"
                return r
            if not self.player.is_ready():
                r.error = "audio output not available"
                return r

            arabic = is_mostly_arabic(text)
            fd_wav, wav = tempfile.mkstemp(prefix="arko_tts_", suffix=".wav")
            os.close(fd_wav)
            fd_mp3, mp3 = tempfile.mkstemp(prefix="arko_tts_", suffix=".mp3")
            os.close(fd_mp3)
            try:
                use_kokoro = self.cfg.mode == "kokoro" and not arabic
                use_edge = self.cfg.mode == "edge" or (self.cfg.mode == "kokoro" and arabic)
                use_voicetut = self.cfg.mode == "voicetut" or (self.cfg.mode == "arabic" and arabic)
                engine, err, play_path = "", "no engine", wav
                t0 = time.perf_counter()
                if use_kokoro:
                    err = self._kokoro(text, wav)
                    engine = f"Kokoro ({self.cfg.kokoro_voice})"
                    play_path = wav
                    if err:
                        log("TTS", err + " -> falling back to Piper")
                elif use_edge:
                    err = self._edge_tts(text, arabic, mp3)
                    engine = "Edge-TTS"
                    play_path = mp3
                    if err:
                        log("TTS", err + " -> falling back to Piper")
                elif use_voicetut:
                    err = self._voicetut(text, wav)
                    engine = "VoiceTuT-TTS"
                    play_path = wav
                    if err:
                        log("TTS", err + " -> falling back to Piper")
                if (not use_kokoro and not use_edge and not use_voicetut) or err:
                    t0 = time.perf_counter()
                    err = self._piper(text, arabic, wav)
                    engine = "Piper"
                    play_path = wav
                if err:
                    r.error = err
                    return r
                synth = time.perf_counter() - t0
                log("TTS", f"{engine} synthesized ({'Arabic' if arabic else 'English'}) in {synth:.1f}s: {text}")

                t1 = time.perf_counter()
                self.last_play_started = t1
                err = self.player.play_wav_blocking(play_path)
                if err:
                    r.error = err
                    return r
                log("TTS", f"played in {time.perf_counter() - t1:.1f}s")
                r.ok = True
                return r
            finally:
                for p in (wav, mp3):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    def speak_async(self, text: str, on_done=None) -> threading.Thread:
        def run():
            res = self.speak(text)
            if on_done:
                on_done(res)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t
