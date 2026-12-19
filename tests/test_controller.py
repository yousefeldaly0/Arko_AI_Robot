"""Member 1 acceptance tests: state machine + commands sent to the boards (mock serial, no hardware)."""
import importlib.util
import unittest

from Member_1_Main_Controller.robot_controller import ControllerHooks, RobotController
from Member_1_Main_Controller.serial_manager import Ack, MockSerialPort, RealSerialPort, SerialManager, TcpSerialPort
from shared.robot_commands import AIReply, AIResult, Action, Emotion, RobotState, SttResult, TtsResult


def make_rig():
    fp, mp = MockSerialPort("FACE", False), MockSerialPort("MOVE", False)
    face, move = SerialManager(fp, "face"), SerialManager(mp, "move")
    face.connect()
    move.connect()
    return fp, mp, face, move


def ok_speak(_t):
    return TtsResult(ok=True)


class ControllerTests(unittest.TestCase):
    def test_happy_path_happy_wave(self):
        fp, mp, face, move = make_rig()
        states, spoken = [], []
        h = ControllerHooks(think=lambda t: AIResult(ok=True, reply=AIReply("Hello!", Emotion.HAPPY, Action.WAVE)))
        robot = RobotController(face, move, h)
        h.speak = lambda t: (states.append(robot.state()), spoken.append(t), TtsResult(ok=True))[-1]
        robot.handle_text("hello arko")
        self.assertEqual(spoken, ["Hello!"])
        self.assertEqual(states, [RobotState.SPEAKING])
        self.assertEqual(robot.state(), RobotState.IDLE)
        self.assertEqual(fp.sent, ["FACE:NORMAL", "FACE:HAPPY", "FACE:NORMAL"])
        self.assertEqual(mp.sent, ["MOVE:WAVE", "MOVE:IDLE"])

    def test_no_action_means_no_move_command(self):
        fp, mp, face, move = make_rig()
        h = ControllerHooks(think=lambda t: AIResult(ok=True, reply=AIReply("MOVE:WAVE", Emotion.SURPRISED, Action.NONE)),
                            speak=ok_speak)
        RobotController(face, move, h).handle_text("test")
        self.assertEqual(mp.sent, [])
        self.assertEqual(len(fp.sent), 3)
        self.assertEqual(fp.sent[1], "FACE:SURPRISED")

    def test_sleep_and_wake(self):
        fp, mp, face, move = make_rig()
        turn = [0]
        spoke = []

        def think(_t):
            a = Action.SLEEP if turn[0] == 0 else Action.WAKE
            turn[0] += 1
            return AIResult(ok=True, reply=AIReply("ok", Emotion.NORMAL, a))
        robot = RobotController(face, move, ControllerHooks(
            think=think, speak=lambda t: (spoke.append(t), TtsResult(ok=True))[-1]))
        robot.handle_text("go to sleep")
        self.assertTrue(robot.sleeping())
        self.assertEqual(fp.sent[-1], "FACE:SLEEP")
        self.assertEqual(mp.sent[0], "MOVE:SLEEP")
        self.assertEqual(len(spoke), 1)
        # Voice turn while asleep must NOT overwrite FACE:SLEEP with FACE:LISTENING
        fp.sent.clear()
        robot.hooks.listen = lambda: SttResult(error="no speech heard")
        robot.handle_voice_turn()
        self.assertNotIn("FACE:LISTENING", fp.sent)
        self.assertEqual(fp.sent[-1], "FACE:SLEEP")
        # Non-wake speech while asleep must be completely ignored (no reply, no movement!)
        robot.handle_text("hello arko what time is it")
        self.assertTrue(robot.sleeping())
        self.assertEqual(len(spoke), 1)
        self.assertEqual(len(mp.sent), 1)
        self.assertEqual(fp.sent[-1], "FACE:SLEEP")
        # Saying "wake up" wakes Arko up and speaks again
        robot.handle_text("wake up")
        self.assertFalse(robot.sleeping())
        self.assertEqual(len(spoke), 2)
        self.assertEqual(fp.sent[-1], "FACE:NORMAL")
        self.assertEqual(mp.sent[1], "MOVE:WAKE")

    def test_wake_up_and_compound_action(self):
        fp, mp, face, move = make_rig()
        replies = [
            AIReply("Good night", Emotion.NORMAL, Action.SLEEP),
            AIReply("Good morning, right arm!", Emotion.HAPPY, Action.RIGHT_HAND),
        ]
        robot = RobotController(face, move, ControllerHooks(
            think=lambda _t: AIResult(ok=True, reply=replies.pop(0)), speak=ok_speak))
        robot.handle_text("go to sleep")
        self.assertTrue(robot.sleeping())
        mp.sent.clear()
        robot.handle_text("wake up and move your right arm")
        self.assertFalse(robot.sleeping())
        self.assertEqual(mp.sent, ["MOVE:WAKE", "MOVE:RIGHT_HAND", "MOVE:IDLE"])

    def test_head_up_stays_up(self):
        fp, mp, face, move = make_rig()
        robot = RobotController(face, move, ControllerHooks(
            think=lambda _t: AIResult(ok=True, reply=AIReply("Looking up!", Emotion.NORMAL, Action.HEAD_UP)),
            speak=ok_speak))
        robot.handle_text("move your head up")
        self.assertEqual(mp.sent, ["MOVE:HEAD_UP"])

    def test_ai_failure_speaks_fallback(self):
        fp, mp, face, move = make_rig()
        spoke = []
        h = ControllerHooks(
            think=lambda t: AIResult(ok=False, error="ollama down", reply=AIReply("Sorry", Emotion.SAD, Action.NONE)),
            speak=lambda t: (spoke.append(t), TtsResult(ok=True))[-1])
        robot = RobotController(face, move, h)
        robot.handle_text("hi")
        self.assertEqual(spoke, ["Sorry"])
        self.assertEqual(robot.state(), RobotState.IDLE)
        self.assertEqual(mp.sent, [])

    def test_board_error_keeps_going(self):
        fp, mp, face, move = make_rig()
        mp.scripted_replies.extend(["ERROR bad angle"] * 10)
        h = ControllerHooks(think=lambda t: AIResult(ok=True, reply=AIReply("x", Emotion.HAPPY, Action.WAVE)),
                            speak=ok_speak)
        robot = RobotController(face, move, h)
        robot.handle_text("wave")
        self.assertEqual(robot.state(), RobotState.IDLE)
        self.assertGreaterEqual(move.failure_count(), 1)

    def test_voice_turn_nothing_recognized(self):
        fp, mp, face, move = make_rig()
        asked = []
        h = ControllerHooks(listen=lambda: SttResult(error="no speech heard"),
                            think=lambda t: (asked.append(t), AIResult())[-1])
        robot = RobotController(face, move, h)
        robot.handle_voice_turn()
        self.assertEqual(asked, [])
        self.assertEqual(robot.state(), RobotState.IDLE)
        self.assertEqual(fp.sent[0], "FACE:LISTENING")

    @unittest.skipUnless(importlib.util.find_spec("serial"), "pyserial not installed")
    def test_unplugged_board_reports_disconnected(self):
        gone = SerialManager(RealSerialPort("COM98"), "gone")
        self.assertEqual(gone.send("FACE:HAPPY"), Ack.DISCONNECTED)
        self.assertFalse(gone.connected())

    def test_tcp_wifi_transport_commands_and_audio(self):
        # Verify TcpSerialPort's line + raw binary + fast send_audio path without binding real ports
        sent_chunks = []
        rx_queue = [b"OK\n", b"READY\n", b"AUDIO_RX min=10 max=250 sum=38800\nOK\n"]

        class FakeSock:
            def send(self, data):
                sent_chunks.append(bytes(data))
                return len(data)
            def recv(self, n):
                return rx_queue.pop(0) if rx_queue else b""
            def close(self):
                pass

        tp = TcpSerialPort("192.168.1.50", 8881)
        tp._sock = FakeSock()
        tp._recv_into_buf = lambda _t: (
            setattr(tp, "_rx", tp._rx + rx_queue.pop(0)) or True
        ) if rx_queue else False

        mgr = SerialManager(tp, "face-wifi")
        self.assertEqual(tp.name(), "TCP:192.168.1.50:8881")
        self.assertEqual(mgr.send("FACE:HAPPY"), Ack.OK)
        pcm = bytes([10, 128, 250] * 100)
        self.assertIsNone(mgr.send_audio(pcm, sample_rate=16000, volume=0.085))
        self.assertEqual(sent_chunks[0], b"FACE:HAPPY\n")
        self.assertEqual(sent_chunks[1], f"AUDIO:{len(pcm)}:85\n".encode())
        self.assertEqual(sent_chunks[2], pcm)
        tp.close()


if __name__ == "__main__":
    unittest.main()
