"""Member 3 - ai_controller.py
Talks to the local Ollama server and returns a validated AIResult.
  Input : user text
  Output: AIResult(ok, reply=AIReply(reply, emotion, action), error)
On ANY failure (Ollama down, timeout, bad JSON) ok=False and reply holds a SAFE fallback
(sad face, no movement) so the main program can keep running.
"""
import json
import re
from typing import List, Optional, Tuple

import requests

from shared.log import log
from shared.robot_commands import AIReply, AIResult, Action, Emotion
from shared.utf8 import is_arabic_char, is_latin_letter, is_mostly_arabic

from .command_parser import parse_ai_json
from .personality_config import PersonalityConfig


def response_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "reply": {"type": "string"},
            "emotion": {"type": "string", "enum": [e.value for e in Emotion]},
            "action": {"type": "string", "enum": [a.value for a in Action]},
        },
        "required": ["reply", "emotion", "action"],
    }


def is_plain_english(text: str) -> bool:
    """No Arabic letters and at least one Latin letter (curly quotes etc. are fine)."""
    return not any(is_arabic_char(c) for c in text) and any(is_latin_letter(c) for c in text)


def _normalize_ar(text: str) -> str:
    """Normalizes Arabic spelling & common Whisper variants for reliable command matching."""
    s = text.lower()
    s = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", s)        # tashkeel + tatweel
    s = re.sub(r"[أإآ]", "ا", s)
    s = s.replace("ة", "ه").replace("ى", "ي")
    s = re.sub(r"\barko\b", "اركو", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return " ".join(s.split())


def match_quick_command(text: str) -> Optional[AIReply]:
    """Instant exact replies for specific user-defined Arabic commands."""
    n = _normalize_ar(text)
    if not n:
        return None
    words = n.split()
    if n in {"بقولك ايه يا اركو", "بقولك يا اركو", "بولك ايه يا اركو", "بولك يا اركو", "بقولك ايه"}:
        return AIReply(reply="نعم؟", emotion=Emotion.NORMAL, action=Action.NONE)
    if len(words) <= 6 and any(k in n for k in ("خليك زعلان", "ممكن تزعل", "ممكن تزال")) or n in {"ازعل", "ازعل يا اركو"}:
        return AIReply(reply="حاضر", emotion=Emotion.SAD, action=Action.NONE)
    if len(words) <= 6 and any(k in n for k in ("ممكن تفرح", "خليك فرحان")) or n in {"افرح", "افرح يا اركو"}:
        return AIReply(reply="من عنيا", emotion=Emotion.HAPPY, action=Action.NONE)
    return None


class AIController:
    def __init__(self, cfg: Optional[PersonalityConfig] = None):
        self.cfg = cfg or PersonalityConfig.from_environment()
        self.history: List[Tuple[str, str]] = []   # (user, assistant JSON)
        self._http = requests.Session()

    # ------------------------------------------------------------ Ollama
    def _options(self) -> dict:
        # The SAME options must be used for warm-up and for chat, otherwise Ollama reloads the model.
        o = {"temperature": self.cfg.temperature, "num_predict": self.cfg.max_tokens, "num_ctx": self.cfg.num_ctx}
        if self.cfg.num_gpu is not None:
            o["num_gpu"] = self.cfg.num_gpu
        return o

    def is_server_reachable(self) -> bool:
        try:
            return self._http.get(self.cfg.base_url + "/api/tags", timeout=(2, 3)).status_code == 200
        except requests.RequestException:
            return False

    def warmup(self) -> bool:
        """Loads the model AND processes the system prompt now, so the first question is fast
        (Ollama caches the prompt prefix and reuses it on every following turn)."""
        from shared.model_downloader import ensure_ollama_model
        pull_err = ensure_ollama_model(self.cfg.base_url, self.cfg.model, http=self._http)
        if pull_err:
            log("AI", f"model check: {pull_err}")
        content, err = self._call_ollama("Hello", include_history=False)
        if content is None:
            log("AI", f"warm-up failed: {err}")
            return False
        return True

    def _call_ollama(self, user_text: str, *, include_history: bool = True,
                     use_schema: bool = True) -> Tuple[Optional[str], str]:
        """Returns (content, error). content is None on failure."""
        messages = [{"role": "system", "content": self.cfg.system_prompt}]
        if include_history:
            for u, a in self.history:
                messages.append({"role": "user", "content": u})
                messages.append({"role": "assistant", "content": a})
        messages.append({"role": "user", "content": user_text})

        body = {
            "model": self.cfg.model,
            "messages": messages,
            "stream": False,
            "format": response_schema() if use_schema else "json",
            "keep_alive": self.cfg.keep_alive,
            "options": self._options(),
        }
        url = self.cfg.base_url + "/api/chat"
        try:
            res = self._http.post(url, json=body, timeout=(3, self.cfg.timeout_seconds))
        except requests.ConnectionError as e:
            return None, f"cannot reach Ollama at {self.cfg.base_url} ({e.__class__.__name__}). Is Ollama running?"
        except requests.Timeout:
            return None, (f"timeout: Ollama did not answer within {self.cfg.timeout_seconds}s "
                          f"(model still loading or not enough VRAM? try ARKO_OLLAMA_NUM_GPU=0)")
        if res.status_code != 200:
            return None, f"Ollama HTTP {res.status_code}: {res.text[:200]}"
        try:
            content = res.json()["message"]["content"]
        except (ValueError, KeyError, TypeError):
            return None, "unexpected Ollama response format"
        if not isinstance(content, str):
            return None, "unexpected Ollama response format"
        return content, ""

    # ------------------------------------------------------------ public
    def fallback_reply(self, user_text: str) -> AIReply:
        return AIReply(
            reply=("آسف، مخي مش شغال دلوقتي. جرب تاني بعد شوية." if is_mostly_arabic(user_text)
                   else "Sorry, my brain is not responding right now. Please try again."),
            emotion=Emotion.SAD,
            action=Action.NONE,   # never move on errors
        )

    def clear_history(self) -> None:
        self.history.clear()

    def _remember(self, user_text: str, r: AIReply) -> None:
        a = json.dumps({"reply": r.reply, "emotion": r.emotion.value, "action": r.action.value}, ensure_ascii=False)
        self.history.append((user_text, a))
        while len(self.history) > self.cfg.max_history_turns:
            self.history.pop(0)

    def ask(self, user_text: str) -> AIResult:
        result = AIResult()
        text = (user_text or "").strip()
        if not text:
            result.error = "empty user text"
            result.reply = self.fallback_reply(text)
            return result

        quick = match_quick_command(text)
        if quick is not None:
            result.ok = True
            result.reply = quick
            self._remember(text, quick)
            return result

        arabic = is_mostly_arabic(text)
        lang_prefix = ("[رد بعامية مصرية مهذبة وطبيعية في جملة واحدة قصيرة، بدون ألقاب شعبية وبدون فصحى جامدة أو شامي] " if arabic
                       else "[Reply ONLY in polite, natural English, 1 short sentence] ")
        strict_prefix = ("[مهم جداً: رد بعامية مصرية مهذبة بحروف عربي بس، من غير إنجليزي ولا فصحى جامدة!] " if arabic
                         else "[CRITICAL: You MUST reply in English only, absolutely no Arabic!] ")

        last_error = ""
        lang_retried = False
        for attempt in range(1, 4):
            query = (strict_prefix if lang_retried else lang_prefix) + text
            # On retry after a JSON glitch, drop history & relax schema so it can't get stuck in a loop.
            content, err = self._call_ollama(
                query,
                include_history=(attempt == 1 or lang_retried),
                use_schema=(attempt < 3),
            )
            if content is None:
                last_error = err
                if err.startswith("cannot reach") or err.startswith("timeout"):
                    break       # server down or stuck: retrying would only add more waiting
                continue

            p = parse_ai_json(content, self.cfg.max_reply_chars)
            if p.ok:
                matches = is_mostly_arabic(p.reply.reply) if arabic else is_plain_english(p.reply.reply)
                if not matches and not lang_retried:
                    log("AI", "reply language did not match the user; retrying with explicit language hint")
                    lang_retried = True
                    continue
                if not matches:
                    log("AI", "reply language still wrong after retry; using canned fallback")
                    p.reply.reply = "حاضر، تحت أمرك!" if arabic else "Sure!"
                for w in p.warnings:
                    log("AI", "warning: " + w)
                result.ok = True
                result.reply = p.reply
                self._remember(text, p.reply)
                return result

            last_error = "invalid model answer: " + p.error
            preview = content.replace("\n", " ")[:120]
            log("AI", f"{last_error} (attempt {attempt}, raw={preview!r})")

        result.ok = False
        result.error = last_error
        result.reply = self.fallback_reply(text)
        return result
