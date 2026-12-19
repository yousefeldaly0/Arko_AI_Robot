"""Member 1 - robot_controller.py
The state machine:  IDLE -> LISTENING -> THINKING -> SPEAKING -> IDLE
It only sends FACE:/MOVE: names from the approved lists in shared/robot_commands.py.
"""
import re
import time
from dataclasses import dataclass
from typing import Callable, Optional

from shared.log import log
from shared.robot_commands import (Action, AIResult, Face, RobotState, SttResult, TtsResult,
                                   face_command, face_from_emotion, move_command)

from .serial_manager import Ack, SerialManager

_WAKE_PHRASES = (
    "wake up", "wake", "good morning", "rise and shine", "get up", "open your eyes",
    "اصحى", "اصحي", "اصحا", "قوم", "فوق", "صباح الخير",
)


def _is_wake_phrase(text: str) -> bool:
    s = " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())
    if not s:
        return False
    return any(p in s for p in _WAKE_PHRASES)


@dataclass
class ControllerHooks:
    listen: Optional[Callable[[], SttResult]] = None      # Member 2
    think: Optional[Callable[[str], AIResult]] = None     # Member 3
    speak: Optional[Callable[[str], TtsResult]] = None    # Member 4 (blocks until the audio ends)


class RobotController:
    def __init__(self, face: SerialManager, move: SerialManager, hooks: ControllerHooks):
        self.face = face
        self.move = move
        self.hooks = hooks
        self._state = RobotState.IDLE
        self._sleeping = False

    # ------------------------------------------------------------ state
    def state(self) -> RobotState:
        return self._state

    def sleeping(self) -> bool:
        return self._sleeping

    def _set_state(self, s: RobotState) -> None:
        if s == self._state:
            return
        log("STATE", f"{self._state.value} -> {s.value}")
        self._state = s

    # ------------------------------------------------------------ boards
    def connect_boards(self) -> bool:
        f = self.face.connect()
        m = self.move.connect()
        if not f:
            log("MAIN", "face board NOT connected - continuing without the screen")
        if not m:
            log("MAIN", "movement board NOT connected - continuing without motion")
        return f and m

    def send_face(self, f: Face) -> Ack:
        cmd = face_command(f)            # built only from the Face enum
        a = self.face.send(cmd)
        if a != Ack.OK:
            log("MAIN", f"{cmd} -> {a.value}")
        return a

    def send_move(self, a: Action) -> Ack:
        cmd = move_command(a)            # built only from the Action enum
        if not cmd:
            return Ack.OK                # Action.NONE: nothing to send
        r = self.move.send(cmd, 5000)    # motions can take longer to acknowledge
        log("MAIN", f"{cmd} -> {r.value}")
        return r

    def resting_face(self) -> None:
        self.send_face(Face.SLEEP if self._sleeping else Face.NORMAL)

    def run_self_test(self) -> None:
        log("MAIN", "self test: faces")
        for f in (Face.NORMAL, Face.HAPPY, Face.SAD, Face.ANGRY, Face.SURPRISED, Face.LISTENING, Face.BLINK, Face.NORMAL):
            self.send_face(f)
            time.sleep(0.6)
        log("MAIN", "self test: movement (IDLE only - use --mock-serial to keep servos still)")
        self.send_move(Action.IDLE)
        log("MAIN", "self test done")

    # ------------------------------------------------------------ turns
    def handle_voice_turn(self) -> None:
        self._set_state(RobotState.LISTENING)
        if not self._sleeping:           # stay showing FACE:SLEEP while quietly waiting for "wake up"
            self.send_face(Face.LISTENING)
        heard = self.hooks.listen() if self.hooks.listen else SttResult()
        if not heard.ok or not heard.text:
            if heard.error:
                log("MAIN", "nothing recognized: " + heard.error)
            self.resting_face()
            self._set_state(RobotState.IDLE)
            return
        log("MAIN", "user said: " + heard.text)
        self.handle_text(heard.text)

    def handle_text(self, text: str) -> None:
        # While asleep, stay completely quiet and ignore everything until told to wake up.
        if self._sleeping and not _is_wake_phrase(text):
            log("MAIN", f"(asleep) ignoring: {text}")
            self.resting_face()
            self._set_state(RobotState.IDLE)
            return

        self._set_state(RobotState.THINKING)
        self.resting_face()
        t0 = time.perf_counter()
        ai = self.hooks.think(text)
        if not ai.ok:
            log("MAIN", f"AI error: {ai.error} (using safe fallback)")
        log("MAIN", f"AI ({time.perf_counter() - t0:.1f}s) -> emotion={ai.reply.emotion.value} "
                    f"action={ai.reply.action.value} reply={ai.reply.reply}")

        self._set_state(RobotState.SPEAKING)
        action = ai.reply.action
        follow_up = Action.NONE
        if self._sleeping and action != Action.WAKE:
            # Compound command like "Wake up and move your right arm": wake up FIRST, then do the extra action!
            if action not in (Action.NONE, Action.SLEEP, Action.IDLE):
                follow_up = action
            action = Action.WAKE         # wake phrase always lifts head & opens eyes
        if action == Action.SLEEP:
            self._sleeping = True
        if action == Action.WAKE:
            self._sleeping = False

        if action == Action.SLEEP or self._sleeping:
            self.send_face(Face.SLEEP)
        else:
            self.send_face(face_from_emotion(ai.reply.emotion))
        self.send_move(action)
        if follow_up != Action.NONE:
            # Give WAKE's head tilt (~570 ms) time to finish before starting the follow-up arm/head move
            if not self.move.port.name().startswith("MOCK"):
                time.sleep(0.65)
            self.send_move(follow_up)

        if self.hooks.speak:
            t = self.hooks.speak(ai.reply.reply)   # blocks until the audio ends
            if not t.ok:
                log("MAIN", "speech failed: " + t.error)

        # back to a calm state (don't reset head after SLEEP or HEAD_UP)
        final_action = follow_up if follow_up != Action.NONE else action
        if final_action not in (Action.NONE, Action.SLEEP, Action.IDLE, Action.HEAD_UP):
            self.send_move(Action.IDLE)
        self.resting_face()
        self._set_state(RobotState.IDLE)
