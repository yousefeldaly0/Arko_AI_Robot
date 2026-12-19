"""setup.py - One-shot model & environment verifier for Arko AI Robot.

Normally called automatically by setup.bat, or run directly inside .venv:
    .\.venv\Scripts\python.exe setup.py

Downloads anything missing (and skips anything already present):
  1. Kokoro-ONNX English TTS (models/kokoro/kokoro-v1.0.onnx + voices-v1.0.bin)
  2. faster-whisper large-v3-turbo STT (models/faster-whisper/)
  3. Ollama gemma3:4b LLM (via local Ollama server or `ollama pull`)
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

from Member_3_AI_Brain.personality_config import PersonalityConfig  # noqa: E402
from shared.log import log  # noqa: E402
from shared.model_downloader import (  # noqa: E402
    ensure_kokoro_models,
    ensure_ollama_model,
    ensure_whisper_model,
    try_start_ollama_cli_pull,
)


def main() -> int:
    p = argparse.ArgumentParser(description="Download all local models required by Arko AI Robot")
    p.add_argument("--whisper-model", default="large-v3-turbo", help="faster-whisper model name")
    p.add_argument("--skip-ollama", action="store_true", help="skip pulling the Ollama LLM model")
    p.add_argument("--skip-whisper", action="store_true", help="skip downloading the Whisper STT model")
    p.add_argument("--skip-kokoro", action="store_true", help="skip downloading the Kokoro TTS model")
    args = p.parse_args()

    errors = []

    if not args.skip_kokoro:
        err = ensure_kokoro_models()
        if err:
            log("SETUP", f"WARNING (Kokoro): {err}")
            errors.append(err)
        else:
            log("SETUP", "Kokoro TTS models ready.")

    if not args.skip_whisper:
        err = ensure_whisper_model(args.whisper_model)
        if err:
            log("SETUP", f"WARNING (Whisper): {err}")
            errors.append(err)

    if not args.skip_ollama:
        cfg = PersonalityConfig.from_environment()
        err = ensure_ollama_model(cfg.base_url, cfg.model)
        if err:
            cli_err = try_start_ollama_cli_pull(cfg.model)
            if cli_err:
                log("SETUP", f"WARNING (Ollama): {cli_err}")
                errors.append(cli_err)
            else:
                log("SETUP", f"Ollama model '{cfg.model}' ready.")
        else:
            log("SETUP", f"Ollama model '{cfg.model}' ready.")

    if errors:
        log("SETUP", f"Finished with {len(errors)} warning(s) above. Fix and re-run setup.bat anytime.")
        return 1

    log("SETUP", "All models are downloaded and ready!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
