"""shared/robot_commands.py
The single agreed contract between all team members.
Names here are FIXED. Nobody executes anything that is not in these lists.
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class RobotState(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    SPEAKING = "SPEAKING"


class Emotion(str, Enum):
    """Emotions the AI is allowed to return."""
    NORMAL = "NORMAL"
    HAPPY = "HAPPY"
    SAD = "SAD"
    ANGRY = "ANGRY"
    SURPRISED = "SURPRISED"
    BLINK = "BLINK"


class Face(str, Enum):
    """Everything the face board understands (FACE:<name>)."""
    NORMAL = "NORMAL"
    HAPPY = "HAPPY"
    SAD = "SAD"
    ANGRY = "ANGRY"
    SURPRISED = "SURPRISED"
    BLINK = "BLINK"
    LISTENING = "LISTENING"
    SLEEP = "SLEEP"


class Action(str, Enum):
    """Actions the AI is allowed to return. NONE = "do not move"."""
    NONE = "NONE"
    WAVE = "WAVE"
    RIGHT_HAND = "RIGHT_HAND"
    LEFT_HAND = "LEFT_HAND"
    LOOK_LEFT = "LOOK_LEFT"
    LOOK_RIGHT = "LOOK_RIGHT"
    HEAD_UP = "HEAD_UP"
    SLEEP = "SLEEP"
    WAKE = "WAKE"
    IDLE = "IDLE"


def parse_emotion(raw) -> Optional[Emotion]:
    if not isinstance(raw, str):
        return None
    try:
        return Emotion(raw.strip().upper())
    except ValueError:
        return None


def parse_action(raw) -> Optional[Action]:
    if not isinstance(raw, str):
        return None
    try:
        return Action(raw.strip().upper())
    except ValueError:
        return None


def face_from_emotion(e: Emotion) -> Face:
    return Face(e.value)  # every Emotion has a Face with the same name


# ---------------------------------------------------------------- wire protocol
# Lines sent over USB serial (115200 baud, '\n' terminated). Boards answer "OK" or "ERROR".
def face_command(f: Face) -> str:
    return f"FACE:{f.value}"


def move_command(a: Action) -> str:
    """Returns "" for Action.NONE (nothing to send)."""
    return "" if a == Action.NONE else f"MOVE:{a.value}"


# ---------------------------------------------------------------- results passed between members
@dataclass
class SttResult:            # Member 2 -> Member 1
    ok: bool = False
    text: str = ""
    language: str = ""
    error: str = ""


@dataclass
class AIReply:              # Member 3 JSON, validated
    reply: str = ""
    emotion: Emotion = Emotion.NORMAL
    action: Action = Action.NONE


@dataclass
class AIResult:             # Member 3 -> Member 1
    ok: bool = False
    reply: AIReply = field(default_factory=AIReply)   # always usable (safe fallback if not ok)
    error: str = ""


@dataclass
class TtsResult:            # Member 4 -> Member 1
    ok: bool = False
    error: str = ""
