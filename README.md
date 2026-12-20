# Arko AI Robot

Python desktop controller (Members 1–4) + ESP32 wireless/USB firmware (Members 5–6) for **Arko**, an interactive AI desk companion robot with animated facial expressions, servo head/arm motion, on-board microphone capture, and on-board speech playback.

```
INMP441 Mic (ESP32-S3) ──► Member 2 (faster-whisper CUDA) ──► Member 1 (Controller) ──► Member 3 (Ollama gemma3:4b)
                                                                       │
                                      ┌────────────────────────────────┼────────────────────────────────┐
                                      ▼                                ▼                                ▼
                       Member 4 (Kokoro-ONNX TTS)            FACE:* / TALK:* / AUDIO:*          MOVE:* / MIC:START
                                      │                                ▼                                ▼
                                      └──────────────────► ESP32 Face + Speaker (8881)     ESP32-S3 Move + Mic (8882)
```

---

## Project Structure

| Folder / File | Role |
|---|---|
| `main.py` | Main Python entry point (WiFi / USB / mock / text / selftest) |
| `setup.bat` / `setup.py` | One-click first-time setup (creates `.venv`, installs packages, downloads all AI models) |
| `Member_1_Main_Controller/` | State machine (`robot_controller.py`), WiFi TCP & USB Serial transport (`serial_manager.py`) |
| `Member_2_Speech_Recognition/` | INMP441 & laptop audio capture (`audio_capture.py`), `faster-whisper` GPU STT (`speech_recognizer.py`) |
| `Member_3_AI_Brain/` | Ollama client (`ai_controller.py`), JSON validation (`command_parser.py`), personality prompt (`personality_config.py`) |
| `Member_4_Text_To_Speech/` | Kokoro-ONNX / Edge / Piper TTS (`text_to_speech.py`), ESP32 speaker EQ & streaming (`audio_player.py`) |
| `Member_5_Facial_Expressions/Arko_Face/Arko_Face.ino` | Classic ESP32 (CYD 2.8" TFT) firmware — face animations + 128 kHz Sigma-Delta DAC speaker |
| `Member_6_Movement_Control/Arko_Movement/Arko_Movement.ino` | ESP32-S3 firmware — PCA9685 4-servo controller + INMP441 I2S microphone streaming |
| `shared/` | Fixed command enums (`robot_commands.py`), logging (`log.py`), UTF-8 helpers (`utf8.py`) |
| `tests/` | Python unit tests (`test_command_parser.py`, `test_controller.py`, `test_tts_text.py`) and Arduino host tests |
| `models/` | Local `faster-whisper` (`large-v3-turbo`) and `kokoro` (`kokoro-v1.0.onnx`) models |

---

## 1. Installation (Windows — Automatic First-Run Setup)

Prerequisites: install **Python 3.11+** ([python.org](https://www.python.org/downloads/), check *"Add Python to PATH"*) and **Ollama** ([ollama.com](https://ollama.com)).

Then double-click **`setup.bat`** (or run it in PowerShell):
```powershell
.\setup.bat
```

`setup.bat` automatically:
1. Creates `.venv` and installs all Python + CUDA packages from `requirements.txt`
2. Downloads **Kokoro-ONNX TTS** (`models/kokoro/kokoro-v1.0.onnx` & `voices-v1.0.bin`)
3. Downloads **Whisper `large-v3-turbo`** (`models/faster-whisper/`)
4. Pulls **Ollama `gemma3:4b`** (if Ollama is running)

*(Even if you skip `setup.bat` and run `main.py` directly inside `.venv`, Kokoro TTS, Whisper STT, and Ollama `gemma3:4b` all auto-download on first run!)*

---

## 2. Running Arko

### Wireless Mode (Recommended — Full Robot over WiFi)
Make sure your laptop and both ESP32 boards are connected to the configured 2.4 GHz WiFi / hotspot, then run:
```powershell
.\.venv\Scripts\python.exe main.py --wifi --language en --esp-mic --esp-speaker
```

To adjust Arko's built-in speaker volume on the fly (default `0.085`; try `0.12`–`0.18` for louder rooms):
```powershell
.\.venv\Scripts\python.exe main.py --wifi --language en --esp-mic --esp-speaker --esp-volume 0.14
```

### Other Useful Modes

| Command | Use |
|---|---|
| `.\.venv\Scripts\python.exe main.py --wifi --language en --esp-mic --esp-speaker` | Full wireless robot (auto-discovers board IPs over UDP) |
| `.\.venv\Scripts\python.exe main.py --face-ip 10.11.0.42 --move-ip 10.11.0.45 --language en --esp-mic --esp-speaker` | Wireless mode with explicit board IPs |
| `.\.venv\Scripts\python.exe main.py --face-port COM9 --move-port COM10 --language en --esp-mic --esp-speaker` | Wired USB Serial mode (460800 baud) |
| `.\.venv\Scripts\python.exe main.py --mock-serial --text --no-tts` | No hardware, no speaker: type prompts to inspect AI replies & commands |
| `.\.venv\Scripts\python.exe main.py --mock-serial --text` | No hardware, plays TTS on laptop speakers |
| `.\.venv\Scripts\python.exe main.py --selftest --mock-serial` | Sends a self-test FACE/MOVE sequence and exits |

### Key CLI Flags & Environment Variables
- `--language auto|en|ar` — speech recognition language (`en` recommended for fastest English demos; `auto` supports English + Egyptian Arabic).
- `--tts kokoro|edge|piper|arabic|voicetut` — TTS engine (default `kokoro`).
- `--kokoro-voice` — Kokoro voice preset (default `af_heart`, e.g., `am_michael`, `af_bella`).
- `--esp-volume` — ESP32 speaker level `0.02..1.0` (default `0.085`).
- `ARKO_MODEL` — override Ollama model (default `gemma3:4b`).
- `ARKO_OLLAMA_NUM_GPU` — set to `0` to force Ollama onto CPU if VRAM is tight.

---

## 3. ESP32 Firmware & Hardware Setup

Edit `WIFI_SSID` and `WIFI_PASS` near the top of both `.ino` sketches if changing WiFi networks, then flash with **Arduino IDE (ESP32 Core 3.x)**:

### Member 5 — Face + Speaker Board (`Arko_Face.ino`)
- **Board:** Classic ESP32 — **ESP32-2432S028 ("CYD") 2.8" TFT**
- **Arduino IDE Board Setting:** `ESP32 Dev Module`
- **Library:** `GFX Library for Arduino` (moononournation)
- **Built-in Speaker:** GPIO 26 driven by 128 kHz (8× oversampled) hardware DMA Sigma-Delta DAC (disabled while idle to prevent whine)
- **Transport:** WiFi TCP port `8881` (`arko-face.local`) or USB `460800` baud

### Member 6 — Movement + Mic Board (`Arko_Movement.ino`)
- **Board:** **ESP32-S3** (connect USB to the **`COM`** / UART port, not `USB`)
- **Arduino IDE Board Setting:** `ESP32S3 Dev Module`
- **Library:** `Adafruit PWM Servo Driver Library`
- **Transport:** WiFi TCP port `8882` (`arko-move.local`) or USB `460800` baud

#### Wiring Summary (ESP32-S3 + PCA9685 + INMP441)
- **PCA9685 Left Header → ESP32-S3:** `SDA` → GPIO 8 | `SCL` → GPIO 9 | `VCC` → `3V3` | `GND` → `GND`
- **PCA9685 Servo Channels:**
  - **Ch 0:** Left Arm (SG90 positional)
  - **Ch 1:** Right Arm (SG90 positional)
  - **Ch 2:** Head Pan (MG995 continuous rotation)
  - **Ch 3:** Head Tilt (MG995 continuous rotation)
- **INMP441 I2S Mic → ESP32-S3:** `VDD` → **`3V3` ONLY (never 5V!)** | `GND` & `L/R` → `GND` | `SCK` → GPIO 4 | `WS` → GPIO 5 | `SD` → GPIO 6
- **Power (5V 5A Supply — Star Wired):**
  - Dedicated thick wire pair from `5V 5A` (`+V` / `-V`) directly to **PCA9685 green screw terminal** (`V+` / `GND`).
  - Separate wire pair from `5V 5A` (`+V` / `-V`) to the **breadboard rails** feeding **ESP32-S3 (`5V`/`GND`)** and **Face Screen (`VIN`/`GND`)**.
  - Always **unplug the external 5V supply** before plugging either ESP32's USB cable into your laptop.

---

## 4. Command Protocol

Both boards accept newline-terminated (`\n`) text commands over **WiFi TCP** (`8881` / `8882`, auto-discovered on UDP `8880`) or **USB Serial** (`460800` baud) and reply `OK` or `ERROR <reason>`.

- **Face Board (`Arko_Face.ino`):**
  - `FACE:NORMAL | HAPPY | SAD | ANGRY | SURPRISED | BLINK | LISTENING | SLEEP`
  - `TALK:ON | OFF`
  - `AUDIO:<bytes>[:<vol_milli>]` (16 kHz 8-bit unsigned PCM)
  - `BEEP` / `PING`
- **Movement + Mic Board (`Arko_Movement.ino`):**
  - `MOVE:WAVE | RIGHT_HAND | LEFT_HAND | LOOK_LEFT | LOOK_RIGHT | HEAD_UP | SLEEP | WAKE | IDLE`
  - `MIC:START` (streams framed 16 kHz 16-bit mono PCM until laptop sends `S`) / `MIC:TEST`
  - `CENTER` / `ZERO` / `NUDGE:R|L|U|D` / `STOP` / `PING`
- **Sleep Behavior:** When put to sleep (`SLEEP`), Arko keeps the sleep face on screen and ignores all speech until a wake phrase (`"wake up"`, `"good morning"`, etc.) is heard. Compound wake requests (e.g., *"Wake up and move your right arm"*) execute `WAKE` followed by the requested action.

---

## 5. Running Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

---

## 6. License

This project is licensed under the [MIT License](LICENSE).
