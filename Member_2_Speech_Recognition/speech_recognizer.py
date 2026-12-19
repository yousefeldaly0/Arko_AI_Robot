"""Member 2 - speech_recognizer.py
Whisper large-v3-turbo on the NVIDIA GPU through faster-whisper (CTranslate2).
Input: 16 kHz mono float32 PCM.  Output: SttResult (text + language). It never invents a reply.
"""
import glob
import os
import sys
import time
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np

from shared.log import log
from shared.robot_commands import SttResult


@dataclass
class SttConfig:
    # A faster-whisper model name ("large-v3-turbo") or a folder with a converted model.
    model: str = "large-v3-turbo"
    download_root: str = "models/faster-whisper"
    device: str = "cuda"                # "cuda" (RTX GPU) or "cpu"
    compute_type: str = "int8_float16"  # cuda: int8_float16 (~1.1 GB VRAM, fastest) or float16; cpu: int8
    language: str = "auto"              # "auto" (strictly Arabic or English), "ar" or "en"
    initial_prompt_en: str = "Hello Arko. Can you smile, wave, look left, look right, or go to sleep?"
    initial_prompt_ar: str = "بقولك إيه يا أركو، خليك زعلان، ممكن تفرح، ابتسم، سلم عليا."
    initial_prompt: str = ""            # optional override; if empty, picks language-specific prompt
    beam_size: int = 1                  # greedy = fastest
    min_seconds: float = 0.4            # ignore clips shorter than this


def _add_nvidia_dll_dirs() -> None:
    """On Windows the CUDA libraries come from the nvidia-cublas-cu12 / nvidia-cudnn-cu12 wheels."""
    if sys.platform != "win32":
        return
    for sp in sys.path:
        for d in glob.glob(os.path.join(sp, "nvidia", "*", "bin")):
            try:
                os.add_dll_directory(d)
            except (OSError, AttributeError):
                pass
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


def strip_non_speech_tags(text: str) -> str:
    """Whisper sometimes prints tags like [BLANK_AUDIO] or (music) for non-speech."""
    out, depth = [], 0
    for c in text:
        if c in "[(":
            depth += 1
            continue
        if c in "])" and depth > 0:
            depth -= 1
            continue
        if depth == 0:
            out.append(c)
    return "".join(out).strip()


class SpeechRecognizer:
    def __init__(self, cfg: Optional[SttConfig] = None):
        self.cfg = cfg or SttConfig()
        self.model = None
        self.device = self.cfg.device

    def is_loaded(self) -> bool:
        return self.model is not None

    def load(self) -> bool:
        _add_nvidia_dll_dirs()
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            log("STT", f"ERROR: faster-whisper is not installed ({e}). Run: pip install -r requirements.txt")
            return False
        t0 = time.perf_counter()
        try:
            self.model = WhisperModel(self.cfg.model, device=self.cfg.device, compute_type=self.cfg.compute_type,
                                      download_root=self.cfg.download_root)
            self.device = self.cfg.device
        except Exception as e:
            if self.cfg.device != "cuda":
                log("STT", f"ERROR: cannot load Whisper: {e}")
                return False
            log("STT", f"WARNING: GPU load failed ({e}); falling back to CPU (much slower)")
            try:
                self.model = WhisperModel(self.cfg.model, device="cpu", compute_type="int8",
                                          download_root=self.cfg.download_root)
                self.device = "cpu"
            except Exception as e2:
                log("STT", f"ERROR: cannot load Whisper: {e2}")
                return False
        log("STT", f"Whisper {self.cfg.model} loaded on {self.device.upper()} in {time.perf_counter() - t0:.1f}s")
        return True

    def warmup(self) -> None:
        """Runs one tiny transcription so the first real question is not slower."""
        if self.model is None:
            return
        silence = np.zeros(16000, dtype=np.float32)
        try:
            list(self.model.transcribe(silence, language="en", beam_size=1, without_timestamps=True)[0])
        except Exception as e:
            log("STT", f"warm-up failed: {e}")

    def _detect_ar_en(self, pcm: np.ndarray) -> Tuple[str, float, float]:
        """Strictly choose between Arabic and English - no random languages allowed."""
        probs = {}
        try:
            _, _, all_probs = self.model.detect_language(pcm)
            probs = dict(all_probs)
        except (AttributeError, TypeError):
            # older faster-whisper: run a short transcription and read its language probabilities
            _, info = self.model.transcribe(pcm, beam_size=1, without_timestamps=True)
            probs = dict(info.all_language_probs or [])
        p_ar, p_en = float(probs.get("ar", 0.0)), float(probs.get("en", 0.0))
        return ("ar" if p_ar > p_en else "en"), p_ar, p_en

    def recognize(self, pcm: np.ndarray) -> SttResult:
        r = SttResult()
        if self.model is None:
            r.error = "Whisper model not loaded"
            return r
        if len(pcm) < int(self.cfg.min_seconds * 16000):
            r.error = "audio too short"
            return r
        pcm = np.ascontiguousarray(pcm, dtype=np.float32)

        lang = self.cfg.language
        if lang == "auto":
            lang, p_ar, p_en = self._detect_ar_en(pcm)
            log("STT", f"Auto-detected strictly: {lang} (p_ar={p_ar:.4f} vs p_en={p_en:.4f})")

        prompt = self.cfg.initial_prompt or (
            self.cfg.initial_prompt_ar if lang == "ar" else self.cfg.initial_prompt_en
        )

        try:
            segments, _ = self.model.transcribe(
                pcm, language=lang, task="transcribe", beam_size=self.cfg.beam_size, best_of=1,
                temperature=0.0, condition_on_previous_text=False, without_timestamps=True,
                repetition_penalty=1.1, no_repeat_ngram_size=3,
                initial_prompt=prompt or None, vad_filter=False)
            text = "".join(s.text for s in segments)   # segments is a generator: this runs the model
        except Exception as e:
            r.error = f"Whisper failed to process the audio: {e}"
            return r

        text = strip_non_speech_tags(text)
        if not text:
            r.error = "no speech recognized"
            return r
        r.text, r.language, r.ok = text, lang, True
        return r
