"""Member 1 - serial_manager.py
USB serial link to one ESP32 board. Sends one text line, waits for "OK" or "ERROR".
  RealSerialPort / MockSerialPort : raw port (real COM port or mock)
  SerialManager                   : adds ACK handling, timeouts and automatic reconnect
"""
import select
import socket
import time
from collections import deque
from enum import Enum
from typing import Dict, List, Optional, Tuple

from shared.log import log


class ISerialPort:
    def open(self) -> bool: raise NotImplementedError
    def close(self) -> None: raise NotImplementedError
    def is_open(self) -> bool: raise NotImplementedError
    def write_line(self, line: str) -> bool: raise NotImplementedError          # adds '\n'
    def write_raw(self, data: bytes) -> bool: raise NotImplementedError         # binary stream
    def read_line(self, timeout_ms: int) -> Optional[str]: raise NotImplementedError  # None on timeout/error
    def read_raw(self, n: int, timeout_ms: int) -> bytes: raise NotImplementedError   # reads up to n bytes
    def name(self) -> str: raise NotImplementedError


class RealSerialPort(ISerialPort):
    """Real COM port (Windows) / tty (Linux, macOS). 115200 8N1."""

    def __init__(self, port_name: str, baud: int = 115200):
        self.port_name = port_name
        self.baud = baud
        self._ser = None
        self._rx = b""

    def open(self) -> bool:
        self.close()
        try:
            import serial
        except ImportError:
            log("SERIAL", "pyserial is not installed (pip install pyserial)")
            return False
        try:
            s = serial.Serial()
            s.port = self.port_name
            s.baudrate = self.baud
            s.timeout = 0                 # non-blocking reads
            s.write_timeout = 0.5
            s.dtr = True                  # ESP32-S3 native USB needs DTR asserted
            s.rts = False
            s.open()
            s.reset_input_buffer()
            s.reset_output_buffer()
        except Exception:
            return False
        self._ser = s
        self._rx = b""
        return True

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    def is_open(self) -> bool:
        return self._ser is not None

    def write_line(self, line: str) -> bool:
        return self.write_raw((line + "\n").encode("utf-8"))

    def write_raw(self, data: bytes) -> bool:
        if not self.is_open():
            return False
        try:
            view = memoryview(data)
            sent = 0
            while sent < len(data):
                n = self._ser.write(view[sent:])
                if not n:
                    raise IOError("short write")
                sent += n
            return True
        except Exception:
            self.close()                  # cable unplugged -> mark as disconnected
            return False

    def read_line(self, timeout_ms: int) -> Optional[str]:
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            nl = self._rx.find(b"\n")
            if nl >= 0:
                line, self._rx = self._rx[:nl], self._rx[nl + 1:]
                return line.decode("utf-8", errors="replace").rstrip("\r ")
            if not self.is_open():
                return None
            try:
                chunk = self._ser.read(256)
            except Exception:
                self.close()
                return None
            if chunk:
                self._rx += chunk
                continue
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.005)

    def read_raw(self, n: int, timeout_ms: int) -> bytes:
        """Reads exactly n bytes (or fewer on timeout/disconnect), draining any buffered RX first."""
        deadline = time.monotonic() + timeout_ms / 1000.0
        while len(self._rx) < n:
            if not self.is_open():
                break
            try:
                chunk = self._ser.read(max(n - len(self._rx), 512))
            except Exception:
                self.close()
                break
            if chunk:
                self._rx += chunk
                continue
            if time.monotonic() >= deadline:
                break
            time.sleep(0.002)
        out, self._rx = self._rx[:n], self._rx[n:]
        return out

    def name(self) -> str:
        return self.port_name


class TcpSerialPort(ISerialPort):
    """Wireless TCP link to an ESP32 board (WiFiServer on port 8881 face / 8882 move).
    Speaks the exact same line + binary protocol as USB serial, at full WiFi speed."""

    def __init__(self, host: str, port: int, connect_timeout: float = 3.0):
        self.host = host
        self.port_num = int(port)
        self.connect_timeout = connect_timeout
        self._sock: Optional[socket.socket] = None
        self._rx = b""

    def open(self) -> bool:
        self.close()
        try:
            s = socket.create_connection((self.host, self.port_num), timeout=self.connect_timeout)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.setblocking(False)
        except OSError:
            return False
        self._sock = s
        self._rx = b""
        return True

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def is_open(self) -> bool:
        return self._sock is not None

    def write_line(self, line: str) -> bool:
        return self.write_raw((line + "\n").encode("utf-8"))

    def write_raw(self, data: bytes) -> bool:
        if not self.is_open():
            return False
        view = memoryview(data)
        sent = 0
        deadline = time.monotonic() + 4.0
        while sent < len(data):
            try:
                n = self._sock.send(view[sent:])
                if n <= 0:
                    self.close()
                    return False
                sent += n
            except BlockingIOError:
                left = deadline - time.monotonic()
                if left <= 0:
                    self.close()
                    return False
                _, w, _ = select.select([], [self._sock], [], min(0.05, left))
                if not w:
                    continue
            except OSError:
                self.close()
                return False
        return True

    def _recv_into_buf(self, timeout_s: float) -> bool:
        if not self.is_open():
            return False
        try:
            r, _, _ = select.select([self._sock], [], [], max(0.0, timeout_s))
            if not r:
                return False
            chunk = self._sock.recv(4096)
            if not chunk:
                self.close()
                return False
            self._rx += chunk
            return True
        except BlockingIOError:
            return False
        except OSError:
            self.close()
            return False

    def read_line(self, timeout_ms: int) -> Optional[str]:
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            nl = self._rx.find(b"\n")
            if nl >= 0:
                line, self._rx = self._rx[:nl], self._rx[nl + 1:]
                return line.decode("utf-8", errors="replace").rstrip("\r ")
            if not self.is_open():
                return None
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            self._recv_into_buf(min(0.05, left))

    def read_raw(self, n: int, timeout_ms: int) -> bytes:
        deadline = time.monotonic() + timeout_ms / 1000.0
        while len(self._rx) < n:
            if not self.is_open():
                break
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self._recv_into_buf(min(0.05, left))
        out, self._rx = self._rx[:n], self._rx[n:]
        return out

    def name(self) -> str:
        return f"TCP:{self.host}:{self.port_num}"


def discover_wifi_boards(timeout_s: float = 6.0, udp_port: int = 8880) -> Dict[str, Tuple[str, int]]:
    """Auto-discovers Arko's WiFi ESP32 boards via UDP beacons on port 8880 (+ mDNS fallback).
    Returns {'face': (ip, 8881), 'move': (ip, 8882)} for whichever boards respond."""
    found: Dict[str, Tuple[str, int]] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", udp_port))
        sock.settimeout(0.25)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and len(found) < 2:
            try:
                data, addr = sock.recvfrom(128)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = data.decode("utf-8", errors="ignore").strip().upper()
            parts = msg.split()
            if len(parts) >= 2 and parts[1].isdigit():
                port = int(parts[1])
                if parts[0] == "ARKO_FACE" and "face" not in found:
                    found["face"] = (addr[0], port)
                    log("WIFI", f"discovered face board at {addr[0]}:{port}")
                elif parts[0] == "ARKO_MOVE" and "move" not in found:
                    found["move"] = (addr[0], port)
                    log("WIFI", f"discovered movement board at {addr[0]}:{port}")
    except OSError as e:
        log("WIFI", f"UDP discovery unavailable ({e}) - trying mDNS")
    finally:
        sock.close()

    # Fallback: try mDNS hostnames if a board was already connected or UDP broadcast was blocked
    for key, host, default_port in (("face", "arko-face.local", 8881), ("move", "arko-move.local", 8882)):
        if key not in found:
            try:
                ip = socket.gethostbyname(host)
                if ip:
                    found[key] = (ip, default_port)
                    log("WIFI", f"resolved {host} -> {ip}:{default_port}")
            except OSError:
                pass
    return found


class MockSerialPort(ISerialPort):
    """No hardware: prints what it receives and answers OK. Servos never move."""

    def __init__(self, label: str, verbose: bool = True):
        self.label = label
        self.verbose = verbose
        self._open = False
        self.sent: List[str] = []                 # every line written, in order
        self.scripted_replies: deque = deque()    # if empty -> "OK"
        self._pending: deque = deque()

    def open(self) -> bool:
        self._open = True
        return True

    def close(self) -> None:
        self._open = False

    def is_open(self) -> bool:
        return self._open

    def write_line(self, line: str) -> bool:
        if not self._open:
            return False
        self.sent.append(line)
        if self.verbose:
            log("MOCK " + self.label, "-> " + line)
        self._pending.append(self.scripted_replies.popleft() if self.scripted_replies else "OK")
        return True

    def write_raw(self, data: bytes) -> bool:
        return self._open

    def read_line(self, timeout_ms: int) -> Optional[str]:
        return self._pending.popleft() if self._pending else None

    def read_raw(self, n: int, timeout_ms: int) -> bytes:
        return b""

    def name(self) -> str:
        return "MOCK-" + self.label


class Ack(str, Enum):
    OK = "OK"
    ERROR_REPLY = "ERROR"
    TIMEOUT = "TIMEOUT"
    DISCONNECTED = "DISCONNECTED"


class SerialManager:
    def __init__(self, port: ISerialPort, label: str):
        self.port = port
        self.label = label
        self.failures = 0
        self._last_reconnect = 0.0

    def connect(self) -> bool:
        """Opens the port and waits for the ESP32 to finish resetting."""
        self._last_reconnect = time.monotonic()
        if not self.port.open():
            log("SERIAL", f"{self.label}: cannot open {self.port.name()}")
            return False
        # Opening a USB COM port resets most ESP32 boards; TCP WiFi sockets do NOT reset the board.
        if not self.port.name().startswith(("MOCK", "TCP:")):
            time.sleep(2.0)
        log("SERIAL", f"{self.label}: connected on {self.port.name()}")
        return True

    def connected(self) -> bool:
        return self.port.is_open()

    def failure_count(self) -> int:
        return self.failures

    def send(self, command: str, timeout_ms: int = 1500) -> Ack:
        if not self.port.is_open():
            # try to reconnect, but not more often than every 3 seconds
            if time.monotonic() - self._last_reconnect < 3.0 or not self.connect():
                self.failures += 1
                return Ack.DISCONNECTED
        if not self.port.write_line(command):
            log("SERIAL", f"{self.label}: write failed, link lost")
            self.failures += 1
            return Ack.DISCONNECTED

        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            left = int((deadline - time.monotonic()) * 1000)
            if left <= 0:
                break
            line = self.port.read_line(left)
            if line is None:
                break
            if line == "OK":
                return Ack.OK
            if line.startswith("ERROR"):
                self.failures += 1
                log("SERIAL", f"{self.label}: board replied {line}")
                return Ack.ERROR_REPLY
            # any other text is firmware debug output: ignore it
        self.failures += 1
        return Ack.TIMEOUT

    def send_audio(self, pcm_u8: bytes, sample_rate: int = 16000, volume: float = 0.085) -> Optional[str]:
        """Streams full-scale unsigned 8-bit PCM to Arko_Face.ino via AUDIO:<len>:<vol_milli>.
        ESP32 applies volume inside its 128 kHz 8x oversampled Sigma-Delta DAC (+20 dB cleaner!).
        Returns None on success or an error string."""
        if not self.port.is_open():
            if time.monotonic() - self._last_reconnect < 3.0 or not self.connect():
                self.failures += 1
                return "ESP speaker board not connected"
        vol_milli = max(15, min(1000, int(round(volume * 1000))))
        if not self.port.write_line(f"AUDIO:{len(pcm_u8)}:{vol_milli}"):
            self.failures += 1
            return "failed to send AUDIO header"

        # 1. Wait for READY handshake from ESP32
        deadline = time.monotonic() + 2.0
        ready = False
        while time.monotonic() < deadline:
            line = self.port.read_line(int((deadline - time.monotonic()) * 1000))
            if line is None:
                break
            if line == "READY":
                ready = True
                break
            if line.startswith("ERROR"):
                self.failures += 1
                return f"ESP audio error: {line}"
        if not ready:
            self.failures += 1
            return "ESP did not reply READY (did you upload the new Arko_Face.ino?)"

        # 2. Upload raw bytes quickly into the ESP32 RAM buffer:
        #    Over WiFi TCP, send at full speed (~50 ms for 2s audio!); over USB CH340, pace safely at 28 KB/s.
        if self.port.name().startswith("TCP:"):
            if not self.port.write_raw(pcm_u8):
                self.failures += 1
                return "ESP audio stream lost"
        else:
            chunk = 512
            tx_rate = 28000.0  # safely below 460800 baud (~46 KB/s) so CH340/ESP32 RX never drops bytes
            t0 = time.monotonic()
            sent = 0
            while sent < len(pcm_u8):
                piece = pcm_u8[sent:sent + chunk]
                if not self.port.write_raw(piece):
                    self.failures += 1
                    return "ESP audio stream lost"
                sent += len(piece)
                target_t = sent / tx_rate
                wait = target_t - (time.monotonic() - t0)
                if wait > 0:
                    time.sleep(wait)

        # 3. Wait for final OK after ESP32 finishes playing the RAM buffer
        play_s = len(pcm_u8) / float(sample_rate)
        tail_timeout = max(3.5, play_s + 3.0)
        deadline = time.monotonic() + tail_timeout
        while time.monotonic() < deadline:
            line = self.port.read_line(int((deadline - time.monotonic()) * 1000))
            if line is None:
                break
            if line == "OK":
                return None
            if line.startswith("AUDIO_RX"):
                # Compare what the ESP32 received against what we sent (detects USB byte corruption)
                exp_sum = sum(pcm_u8)
                exp_lo, exp_hi = min(pcm_u8), max(pcm_u8)
                got = dict(kv.split("=", 1) for kv in line.split()[1:] if "=" in kv)
                intact = got.get("sum") == str(exp_sum)
                log("TTS", f"ESP {line} | sent min={exp_lo} max={exp_hi} sum={exp_sum} -> "
                           f"{'bytes OK' if intact else 'CORRUPTED over USB!'}")
            if line.startswith("ERROR"):
                self.failures += 1
                return f"ESP audio error: {line}"
        self.failures += 1
        return "ESP audio timed out waiting for OK"
