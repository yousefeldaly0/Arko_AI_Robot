"""Member 3 - command_parser.py
Turns the raw model text into a validated AIReply. Unknown values fall back to SAFE defaults.
"""
import json
from dataclasses import dataclass, field
from typing import List

from shared.robot_commands import AIReply, parse_action, parse_emotion
from shared.utf8 import utf8_truncate


@dataclass
class ParseOutcome:
    ok: bool = False
    reply: AIReply = field(default_factory=AIReply)
    error: str = ""
    warnings: List[str] = field(default_factory=list)


def extract_json_object(raw: str) -> str:
    b = raw.find("{")
    e = raw.rfind("}")
    if b < 0 or e < 0 or e < b:
        return ""
    return raw[b:e + 1]


def parse_ai_json(raw: str, max_reply_chars: int = 400) -> ParseOutcome:
    out = ParseOutcome()

    body = extract_json_object(raw or "")
    if not body:
        out.error = "no JSON object found in model output"
        return out

    try:
        j = json.loads(body, strict=False)
    except ValueError:
        out.error = "model output is not valid JSON"
        return out
    if not isinstance(j, dict):
        out.error = "model output is not valid JSON"
        return out

    # --- reply (required) ---
    reply = j.get("reply")
    if not isinstance(reply, str):
        out.error = "missing or non-string field 'reply'"
        return out
    reply = reply.strip()
    if not reply:
        out.error = "field 'reply' is empty"
        return out
    out.reply.reply = utf8_truncate(reply, max_reply_chars)

    # --- emotion (optional, validated) ---
    if "emotion" in j:
        e = parse_emotion(j["emotion"])
        if e is not None:
            out.reply.emotion = e
        else:
            out.warnings.append("invalid emotion -> NORMAL")
    else:
        out.warnings.append("missing emotion -> NORMAL")

    # --- action (optional, validated) ---
    if "action" in j:
        a = parse_action(j["action"])
        if a is not None:
            out.reply.action = a
        else:
            out.warnings.append("invalid action -> NONE")
    else:
        out.warnings.append("missing action -> NONE")

    out.ok = True
    return out
