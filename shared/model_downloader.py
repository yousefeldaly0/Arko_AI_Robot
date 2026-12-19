"""shared/model_downloader.py
First-run auto-downloader for Arko's local AI models:
  - Kokoro-ONNX TTS (models/kokoro/kokoro-v1.0.onnx + voices-v1.0.bin)
  - faster-whisper STT (models/faster-whisper/ -> large-v3-turbo)
  - Ollama LLM (gemma3:4b via Ollama HTTP /api/pull or CLI)

All helpers are fast no-ops when the files/models are already present.
"""
import json
import os
import shutil
import subprocess
import sys
from typing import Callable, Iterable, Optional, Sequence, Tuple

import requests

from shared.log import log

KOKORO_MODEL_URLS: Tuple[str, ...] = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx",
)
KOKORO_VOICES_URLS: Tuple[str, ...] = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin",
)

MIN_MODEL_BYTES = 1_000_000  # reject truncated/HTML error pages (< 1 MB)


def _download_file(
    urls: Sequence[str],
    dest_path: str,
    label: str,
    *,
    min_bytes: int = MIN_MODEL_BYTES,
    http: Optional[requests.Session] = None,
    chunk_size: int = 1024 * 256,
) -> Optional[str]:
    """Downloads the first working URL to dest_path atomically via a .part file."""
    if os.path.exists(dest_path) and os.path.getsize(dest_path) >= min_bytes:
        return None

    parent = os.path.dirname(os.path.abspath(dest_path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    session = http or requests.Session()
    part_path = dest_path + ".part"
    last_err = "no download URLs configured"

    for url in urls:
        try:
            log("SETUP", f"downloading {label} from {url} ...")
            with session.get(url, stream=True, timeout=(15, 60), allow_redirects=True) as res:
                if res.status_code != 200:
                    last_err = f"HTTP {res.status_code} from {url}"
                    continue
                total = int(res.headers.get("content-length") or 0)
                downloaded = 0
                next_pct = 10
                with open(part_path, "wb") as f:
                    for chunk in res.iter_content(chunk_size=chunk_size):
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            pct = int(downloaded * 100 / total)
                            if pct >= next_pct:
                                log("SETUP", f"  {label}: {pct}% ({downloaded / 1e6:.1f} / {total / 1e6:.1f} MB)")
                                while next_pct <= pct:
                                    next_pct += 10
            if downloaded < min_bytes:
                last_err = f"downloaded {label} is too small ({downloaded} bytes)"
                _safe_remove(part_path)
                continue
            os.replace(part_path, dest_path)
            log("SETUP", f"{label} saved ({downloaded / 1e6:.1f} MB)")
            return None
        except (requests.RequestException, OSError) as e:
            last_err = f"{e.__class__.__name__}: {e}"
            _safe_remove(part_path)

    return f"failed to download {label} ({last_err})"


def _safe_remove(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def ensure_kokoro_models(
    model_path: str = "models/kokoro/kokoro-v1.0.onnx",
    voices_path: str = "models/kokoro/voices-v1.0.bin",
    *,
    http: Optional[requests.Session] = None,
    min_bytes: int = MIN_MODEL_BYTES,
) -> Optional[str]:
    """Ensures both Kokoro-ONNX model files exist locally, downloading if missing."""
    err = _download_file(KOKORO_MODEL_URLS, model_path, "kokoro-v1.0.onnx", min_bytes=min_bytes, http=http)
    if err:
        return err
    return _download_file(KOKORO_VOICES_URLS, voices_path, "voices-v1.0.bin", min_bytes=min_bytes, http=http)


def _ollama_has_model(tags_payload: dict, model: str) -> bool:
    want = model.strip().lower()
    want_base = want.split(":")[0]
    for item in tags_payload.get("models") or []:
        name = str(item.get("name") or item.get("model") or "").strip().lower()
        if not name:
            continue
        if name == want or (":" not in want and name == want_base + ":latest"):
            return True
    return False


def ensure_ollama_model(
    base_url: str = "http://127.0.0.1:11434",
    model: str = "gemma3:4b",
    *,
    http: Optional[requests.Session] = None,
) -> Optional[str]:
    """If Ollama is running and `model` is not pulled yet, pulls it automatically via /api/pull."""
    session = http or requests.Session()
    try:
        res = session.get(base_url.rstrip("/") + "/api/tags", timeout=(2, 5))
    except requests.RequestException:
        # Try CLI fallback only if Ollama isn't listening on HTTP yet? No — report clearly.
        return f"cannot reach Ollama at {base_url} (install/start Ollama from https://ollama.com)"
    if res.status_code != 200:
        return f"Ollama /api/tags returned HTTP {res.status_code}"

    try:
        tags = res.json()
    except ValueError:
        return "invalid JSON from Ollama /api/tags"

    if _ollama_has_model(tags, model):
        return None

    log("AI", f"model '{model}' not found in Ollama -> auto-pulling (first run only, ~3.3 GB)...")
    try:
        with session.post(
            base_url.rstrip("/") + "/api/pull",
            json={"name": model, "stream": True},
            stream=True,
            timeout=(10, 600),
        ) as pull_res:
            if pull_res.status_code != 200:
                return f"Ollama pull failed (HTTP {pull_res.status_code}): {pull_res.text[:200]}"
            last_pct = -10
            for raw_line in pull_res.iter_lines(decode_unicode=True):
                if not raw_line:
                    continue
                try:
                    evt = json.loads(raw_line)
                except ValueError:
                    continue
                if evt.get("error"):
                    return f"Ollama pull error: {evt['error']}"
                total = evt.get("total") or 0
                completed = evt.get("completed") or 0
                if total > 0:
                    pct = int(completed * 100 / total)
                    if pct >= last_pct + 10 or pct == 100:
                        log("AI", f"  pulling {model}: {pct}% ({completed / 1e9:.2f} / {total / 1e9:.2f} GB)")
                        last_pct = pct
                elif evt.get("status") in ("success", "verifying sha256 digest", "writing manifest"):
                    log("AI", f"  {model}: {evt['status']}")
    except requests.RequestException as e:
        return f"Ollama pull failed ({e.__class__.__name__}: {e})"
    log("AI", f"model '{model}' ready!")
    return None


def ensure_whisper_model(
    model_name: str = "large-v3-turbo",
    download_root: str = "models/faster-whisper",
) -> Optional[str]:
    """Downloads the faster-whisper CTranslate2 model into download_root if not cached yet."""
    os.makedirs(download_root, exist_ok=True)
    try:
        from faster_whisper.utils import download_model
    except ImportError as e:
        return f"faster-whisper is not installed ({e})"
    try:
        log("SETUP", f"checking Whisper model '{model_name}' in {download_root} ...")
        path = download_model(model_name, cache_dir=download_root)
        log("SETUP", f"Whisper '{model_name}' ready ({path})")
        return None
    except Exception as e:
        return f"failed to download Whisper model '{model_name}': {e}"


def try_start_ollama_cli_pull(model: str = "gemma3:4b") -> Optional[str]:
    """Fallback for setup.py: if Ollama HTTP isn't running yet, try `ollama pull` CLI."""
    exe = shutil.which("ollama")
    if not exe:
        return "Ollama is not installed yet. Download it from https://ollama.com then re-run setup."
    log("SETUP", f"running `ollama pull {model}` ...")
    try:
        p = subprocess.run([exe, "pull", model], check=False)
        if p.returncode == 0:
            return None
        return f"`ollama pull {model}` exited with code {p.returncode} (is the Ollama app running?)"
    except OSError as e:
        return f"could not run ollama CLI ({e})"
