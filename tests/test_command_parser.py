"""Member 3 acceptance tests: the JSON contract and validation rules."""
import unittest

from Member_3_AI_Brain.ai_controller import is_plain_english, match_quick_command
from Member_3_AI_Brain.command_parser import parse_ai_json
from shared.robot_commands import Action, Emotion, Face, face_command, move_command


class CommandParserTests(unittest.TestCase):
    def test_plan_example(self):
        p = parse_ai_json('{"reply":"Hello, I\'m Arko!","emotion":"HAPPY","action":"WAVE"}')
        self.assertTrue(p.ok)
        self.assertEqual(p.reply.reply, "Hello, I'm Arko!")
        self.assertEqual(p.reply.emotion, Emotion.HAPPY)
        self.assertEqual(p.reply.action, Action.WAVE)
        self.assertEqual(p.warnings, [])

    def test_arabic_text(self):
        p = parse_ai_json('{"reply":"حاضر! أهلاً بيك!","emotion":"HAPPY","action":"WAVE"}')
        self.assertTrue(p.ok and p.reply.emotion == Emotion.HAPPY and p.reply.action == Action.WAVE)
        self.assertEqual(p.reply.reply, "حاضر! أهلاً بيك!")

    def test_wrapped_in_prose_and_fences(self):
        p = parse_ai_json('Sure!\n```json\n{"reply":"Hi","emotion":"sad","action":"look_left"}\n```\n')
        self.assertTrue(p.ok and p.reply.emotion == Emotion.SAD and p.reply.action == Action.LOOK_LEFT)

    def test_unknown_values_fall_back_safely(self):
        p = parse_ai_json('{"reply":"ok","emotion":"JOYFUL","action":"DANCE"}')
        self.assertTrue(p.ok)
        self.assertEqual(p.reply.emotion, Emotion.NORMAL)
        self.assertEqual(p.reply.action, Action.NONE)
        self.assertEqual(len(p.warnings), 2)

    def test_missing_fields_default(self):
        p = parse_ai_json('{"reply":"just text"}')
        self.assertTrue(p.ok and p.reply.emotion == Emotion.NORMAL and p.reply.action == Action.NONE)

    def test_wrong_types(self):
        p = parse_ai_json('{"reply":"x","emotion":5,"action":["WAVE"]}')
        self.assertTrue(p.ok and p.reply.emotion == Emotion.NORMAL and p.reply.action == Action.NONE)
        self.assertFalse(parse_ai_json('{"reply":123}').ok)

    def test_unusable_outputs(self):
        self.assertFalse(parse_ai_json("wave your hand please").ok)
        self.assertFalse(parse_ai_json("{not json}").ok)
        self.assertFalse(parse_ai_json('{"emotion":"HAPPY","action":"WAVE"}').ok)
        self.assertFalse(parse_ai_json('{"reply":"   ","emotion":"HAPPY"}').ok)
        self.assertFalse(parse_ai_json("").ok)

    def test_reply_text_is_never_an_action(self):
        p = parse_ai_json('{"reply":"MOVE:WAVE","emotion":"NORMAL","action":"NONE"}')
        self.assertTrue(p.ok and p.reply.action == Action.NONE)

    def test_long_arabic_reply_cut_on_char_boundary(self):
        long_reply = "مرحبا " * 300
        p = parse_ai_json('{"reply":"' + long_reply + '","emotion":"NORMAL","action":"NONE"}', 100)
        self.assertTrue(p.ok)
        self.assertLessEqual(len(p.reply.reply.encode("utf-8")), 100)
        p.reply.reply.encode("utf-8").decode("utf-8")   # valid UTF-8

    def test_protocol_strings(self):
        self.assertEqual(face_command(Face.HAPPY), "FACE:HAPPY")
        self.assertEqual(move_command(Action.LOOK_LEFT), "MOVE:LOOK_LEFT")
        self.assertEqual(move_command(Action.RIGHT_HAND), "MOVE:RIGHT_HAND")
        self.assertEqual(move_command(Action.LEFT_HAND), "MOVE:LEFT_HAND")
        self.assertEqual(move_command(Action.HEAD_UP), "MOVE:HEAD_UP")
        self.assertEqual(move_command(Action.NONE), "")

    def test_english_check(self):
        self.assertTrue(is_plain_english("Sure thing! I’m waving at you!"))
        self.assertFalse(is_plain_english("أهلاً"))
        self.assertFalse(is_plain_english("123"))

    def test_quick_commands(self):
        r1 = match_quick_command("بقولك إيه يا أركو؟")
        self.assertIsNotNone(r1)
        self.assertEqual((r1.reply, r1.emotion, r1.action), ("نعم؟", Emotion.NORMAL, Action.NONE))

        r1b = match_quick_command("بولك يا Arko.")
        self.assertIsNotNone(r1b)
        self.assertEqual(r1b.reply, "نعم؟")

        r2 = match_quick_command("خليك زعلان")
        self.assertIsNotNone(r2)
        self.assertEqual((r2.reply, r2.emotion, r2.action), ("حاضر", Emotion.SAD, Action.NONE))

        r2b = match_quick_command("ممكن تزال.")
        self.assertIsNotNone(r2b)
        self.assertEqual((r2b.reply, r2b.emotion), ("حاضر", Emotion.SAD))

        r3 = match_quick_command("ممكن تفرح يا أركو")
        self.assertIsNotNone(r3)
        self.assertEqual((r3.reply, r3.emotion, r3.action), ("من عنيا", Emotion.HAPPY, Action.NONE))

        r3b = match_quick_command("إفرح.")
        self.assertIsNotNone(r3b)
        self.assertEqual((r3b.reply, r3b.emotion), ("من عنيا", Emotion.HAPPY))

        # Longer questions should still go to Ollama
        self.assertIsNone(match_quick_command("بقولك إيه يا أركو الجو عامل إيه النهاردة"))


if __name__ == "__main__":
    unittest.main()
