"""shared/log.py - tiny thread-safe logger:  HH:MM:SS [TAG] message"""
import threading
import time

_lock = threading.Lock()


def log(tag: str, msg: str) -> None:
    with _lock:
        print(f"{time.strftime('%H:%M:%S')} [{tag}] {msg}", flush=True)
