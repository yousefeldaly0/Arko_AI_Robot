"""Member 4 tests (no audio device or Piper needed): text cleaning + language choice."""
import unittest

from Member_2_Speech_Recognition.speech_recognizer import strip_non_speech_tags
from Member_4_Text_To_Speech.text_to_speech import sanitize
from shared.utf8 import is_mostly_arabic


class TtsTextTests(unittest.TestCase):
    def test_sanitize(self):
        self.assertEqual(sanitize("**Hello**  _world_\n\nok", 100), "Hello world ok")
        self.assertEqual(sanitize("بصيت لك، شو موضوع؟ 😊", 100), "بصيت لك، شو موضوع؟")
        self.assertEqual(sanitize("   ", 100), "")
        self.assertEqual(sanitize("abcdefghij", 5), "abcde")
        ar = sanitize("مرحبا بك في عالم الروبوت", 12)
        self.assertLessEqual(len(ar.encode("utf-8")), 12)
        self.assertTrue(ar)

    def test_language_choice(self):
        self.assertTrue(is_mostly_arabic("أهلاً يا صديقي"))
        self.assertFalse(is_mostly_arabic("Hello Arko"))
        self.assertTrue(is_mostly_arabic("قل لي كلمة hello"))   # mixed: more Arabic letters than Latin

    def test_whisper_tags_removed(self):
        self.assertEqual(strip_non_speech_tags("[BLANK_AUDIO]"), "")
        self.assertEqual(strip_non_speech_tags(" Can you smile? (music)"), "Can you smile?")


if __name__ == "__main__":
    unittest.main()
