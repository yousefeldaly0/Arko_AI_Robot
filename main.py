"""Arko - main.py : single entry point of the laptop program (Python version).

  python main.py                                   real boards (COM12 face, COM11 movement), voice mode
  python main.py --mock-serial --text              no hardware, type questions
  python main.py --mock-serial --text --no-tts     also no speaker
  python main.py --selftest --mock-serial          send test FACE/MOVE commands
  python main.py --tts arabic                      VoiceTuT for Arabic, Piper for English (faster)
"""
import argparse
import os
import sys
import time

# Run from anywhere: always work relative to this folder (models/, piper/, voices/).
ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

from shared.log import log  # noqa: E402
from shared.robot_commands import SttResult, TtsResult  # noqa: E402
from Member_1_Main_Controller.robot_controller import ControllerHooks, RobotController  # noqa: E402
from Member_1_Main_Controller.serial_manager import (  # noqa: E402
    MockSerialPort, RealSerialPort, SerialManager, TcpSerialPort, discover_wifi_boards,
)
from Member_3_AI_Brain.ai_controller import AIController  # noqa: E402


def parse_args():
    p = argparse.ArgumentParser(description="Arko robot - laptop program")
    p.add_argument("--mock-serial", action="store_true", help="no boards: print FACE/MOVE commands instead")
    p.add_argument("--wifi", action="store_true",
                   help="connect to Arko's ESP32 boards wirelessly over WiFi (auto-discovers IPs)")
    p.add_argument("--face-ip", default=None, help="WiFi IP of face board (default: auto-discover, port 8881)")
    p.add_argument("--move-ip", default=None, help="WiFi IP of movement board (default: auto-discover, port 8882)")
    p.add_argument("--text", action="store_true", help="type sentences instead of speaking")
    p.add_argument("--no-tts", action="store_true", help="do not speak the answers")
    p.add_argument("--selftest", action="store_true", help="send the test FACE/MOVE sequence and exit")
    p.add_argument("--face-port", default="COM12")
    p.add_argument("--move-port", default="COM11")
    p.add_argument("--language", default="auto", choices=["auto", "ar", "en"],
                   help="auto = Arabic and English in one conversation")
    p.add_argument("--whisper-model", default="large-v3-turbo")
    p.add_argument("--device", default="cuda", choices=["cuda", "cpu"], help="device for Whisper")
    p.add_argument("--compute-type", default=None,
                   help="Whisper precision (cuda: float16 or int8_float16; cpu: int8)")
    p.add_argument("--tts", default="kokoro", choices=["kokoro", "edge", "voicetut", "arabic", "piper"],
                   help="kokoro = Kokoro-ONNX offline English (default) + Edge/Piper Arabic; edge; voicetut; arabic; piper")
    p.add_argument("--kokoro-voice", default="af_heart", help="Kokoro voice (e.g. af_heart, am_michael, am_adam, af_bella)")
    p.add_argument("--esp-speaker", action="store_true",
                   help="play voice through the ESP32-2432S028 built-in speaker (COM9) instead of laptop speaker")
    p.add_argument("--esp-mic", action="store_true",
                   help="capture voice from the INMP441 mic wired to the ESP32-S3 movement board (COM11)")
    p.add_argument("--esp-volume", type=float, default=0.085,
                   help="ESP32 speaker volume 0.02..1.0 (default 0.085 stays cleanly below SC8002B clipping)")
    p.add_argument("--piper", default="piper/piper.exe")
    p.add_argument("--voice-ar", default="voices/ar_JO-kareem-medium.onnx")
    p.add_argument("--voice-en", default="voices/en_US-lessac-high.onnx")
    return p.parse_args()


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Arabic in the Windows console
    except Exception:
        pass
    args = parse_args()

    # ---- serial / WiFi links (real USB, wireless TCP, or mock) ----
    use_wifi = args.wifi or bool(args.face_ip) or bool(args.move_ip)
    if args.mock_serial:
        face_port = MockSerialPort("FACE")
        move_port = MockSerialPort("MOVE")
    elif use_wifi:
        discovered = {}
        if not args.face_ip or not args.move_ip:
            log("WIFI", "searching for Arko boards on WiFi (up to 6s)...")
            discovered = discover_wifi_boards(timeout_s=6.0)
        f_host, f_port = (args.face_ip, 8881) if args.face_ip else discovered.get("face", ("arko-face.local", 8881))
        m_host, m_port = (args.move_ip, 8882) if args.move_ip else discovered.get("move", ("arko-move.local", 8882))
        face_port = TcpSerialPort(f_host, f_port)
        move_port = TcpSerialPort(m_host, m_port)
    else:
        face_port = RealSerialPort(args.face_port, baud=460800)
        move_port = RealSerialPort(args.move_port, baud=460800)
    face = SerialManager(face_port, "face")
    move = SerialManager(move_port, "move")

    # ---- Member 3: AI brain ----
    ai = AIController()
    hooks = ControllerHooks()
    hooks.think = ai.ask

    # ---- Member 4: voice output ----
    tts = None
    if not args.no_tts:
        from Member_4_Text_To_Speech.audio_player import AudioPlayer, EspSerialAudioPlayer
        from Member_4_Text_To_Speech.text_to_speech import TextToSpeech, TtsConfig
        player = EspSerialAudioPlayer(face, volume=args.esp_volume) if args.esp_speaker else AudioPlayer()
        tts = TextToSpeech(TtsConfig(piper_exe=args.piper, arabic_voice=args.voice_ar,
                                     english_voice=args.voice_en, mode=args.tts,
                                     kokoro_voice=args.kokoro_voice), player=player)
        hooks.speak = tts.speak
        tts.warmup()
    else:
        def muted(t):
            log("TTS", "(muted) " + t)
            return TtsResult(ok=True)
        hooks.speak = muted

    # ---- Member 2: speech recognition (voice mode only) ----
    stt = None
    speech_end = {"t": 0.0}   # when the user stopped talking (for the real reply-latency log)
    if not args.text and not args.selftest:
        from Member_2_Speech_Recognition.audio_capture import CaptureOptions, Inmp441Source, LaptopMicSource
        from Member_2_Speech_Recognition.speech_recognizer import SpeechRecognizer, SttConfig
        compute = args.compute_type or ("int8_float16" if args.device == "cuda" else "int8")
        log("MAIN", f"speech recognition language: {args.language} (mic={'ESP32 INMP441' if args.esp_mic else 'laptop'})")
        mic = Inmp441Source(move) if args.esp_mic else LaptopMicSource()
        stt = SpeechRecognizer(SttConfig(model=args.whisper_model, device=args.device,
                                         compute_type=compute, language=args.language))
        if not mic.is_ready() or not stt.load():
            log("MAIN", "speech recognition unavailable -> switching to --text mode")
            stt = None
        else:
            stt.warmup()

            def listen() -> SttResult:
                t_start = time.perf_counter()
                c = mic.record_utterance(CaptureOptions())
                if not c.ok:
                    return SttResult(error=c.error)
                if not c.heard_speech:
                    return SttResult(error="no speech heard")
                t_rec = time.perf_counter()
                speech_end["t"] = t_rec
                log("STT", f"Captured {len(c.samples) / 16000:.2f}s speech in {t_rec - t_start:.2f}s")
                res = stt.recognize(c.samples)
                log("STT", f"Whisper transcribed in {time.perf_counter() - t_rec:.2f}s")
                return res
            hooks.listen = listen

    # ---- warm up the LLM so the first answer is fast ----
    if not args.selftest:
        if not ai.is_server_reachable():
            log("MAIN", f"WARNING: Ollama is not reachable at {ai.cfg.base_url}. "
                        f"Start Ollama and run: ollama pull {ai.cfg.model}")
        else:
            t0 = time.perf_counter()
            if ai.warmup():
                log("AI", f"{ai.cfg.model} loaded in {time.perf_counter() - t0:.1f}s "
                          f"(num_gpu={'auto' if ai.cfg.num_gpu is None else ai.cfg.num_gpu})")

    robot = RobotController(face, move, hooks)
    robot.connect_boards()

    if args.selftest:
        robot.run_self_test()
        return 0

    try:
        if hooks.listen is None:   # text mode
            log("MAIN", "text mode: type a sentence (Arabic or English), 'quit' to exit")
            while True:
                try:
                    line = input().strip()
                except EOFError:
                    break
                if line in ("quit", "exit"):
                    break
                if line:
                    t0 = time.perf_counter()
                    robot.handle_text(line)
                    log("MAIN", f"turn took {time.perf_counter() - t0:.1f}s")
        else:
            log("MAIN", "voice mode: just talk to Arko. Ctrl+C to exit")
            while True:
                speech_end["t"] = 0.0
                robot.handle_voice_turn()
                if speech_end["t"] and tts is not None and tts.last_play_started > speech_end["t"]:
                    log("MAIN", f"Arko answered {tts.last_play_started - speech_end['t']:.1f}s "
                                f"after you stopped talking")
    except KeyboardInterrupt:
        pass
    log("MAIN", "bye")
    return 0


if __name__ == "__main__":
    sys.exit(main())
