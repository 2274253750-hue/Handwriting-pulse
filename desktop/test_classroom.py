"""验证画像持久化、图片传递、层级升级及相同请求的并发去重。"""

import base64
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from classroom import Classroom
from profiles import InputError, ProfileStore
from teaching import generate_hint, grounded_opening, hint_gives_result, quality_hint, repeats_hint


class ClassroomTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = ProfileStore(temp.name)
        self.room = Classroom(self.store)
        self.body = {"sessionId": "a", "eventId": "1", "type": "speed_drop", "durationMs": 350,
                     "question": "怎样求底角？", "level": 1,
                     "image": base64.b64encode(b"\xff\xd8\xfffixture").decode()}

    def test_switch_teacher_for_new_event_keep_existing_context(self):
        with patch("classroom.read_draft", return_value="B=C") as read, patch("classroom.generate_hint", return_value="先看看已知条件。") as generate:
            first = self.room.request(self.body)
            self.assertEqual(first["teacher"], "林老师")
            self.assertEqual(read.call_args.args[1], self.body["image"])
            self.assertEqual(generate.call_args.args[-1], "B=C")
            second_teacher = self.store.save({"name": "陈老师", "work": "问一个问题", "persona": "用短句"})
            self.store.select(second_teacher["id"])
            self.assertEqual(ProfileStore(self.store.directory).selected(), second_teacher)
            self.assertEqual(self.room.request({**self.body, "level": 2})["teacher"], "林老师")
            self.assertEqual(generate.call_args.args[-2], [first["text"]])
            self.assertEqual(read.call_count, 1)
            self.assertEqual(self.room.request({**self.body, "eventId": "2"})["teacher"], "陈老师")
            self.assertEqual(len(self.room.feed()), 2)

    def test_duplicate_requests_share_work(self):
        started, release = threading.Event(), threading.Event()
        def generate(*args, **kwargs):
            started.set()
            release.wait(2)
            return "先看看已知条件。"
        with patch("classroom.read_draft", return_value="B=C"), patch("classroom.generate_hint", side_effect=generate) as model, ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.room.request, self.body)
            self.assertTrue(started.wait(1))
            second = pool.submit(self.room.request, self.body)
            self.assertEqual(self.room.feed()[0]["hints"][0]["status"], "loading")
            release.set()
            self.assertEqual(first.result(), second.result())
            self.assertEqual(model.call_count, 1)

    def test_unavailable_model_and_input(self):
        with patch("classroom.read_draft", side_effect=OSError):
            result = self.room.request(self.body)
        self.assertEqual(result["source"], "offline")
        self.assertEqual(self.room.feed()[0]["hints"][0]["text"], result["text"])
        with self.assertRaises(InputError):
            self.room.request({**self.body, "eventId": "2", "image": "broken"})
        self.assertFalse(quality_hint("最终答案是 20。"))
        self.assertFalse(quality_hint("Well done, try again."))
        self.assertTrue(quality_hint("再看看，哪个条件能用上？"))

    def test_repeated_upgrade_is_regenerated_or_falls_back(self):
        initial = "你已经写出了关系，接下来该观察什么呢？"
        next_step = "请在等式两边标出相同的变化。"
        previous = [initial]
        with patch("teaching.call_model", side_effect=[initial, next_step]) as model:
            result = generate_hint(self.store.selected(), self.body, 2, previous, "等式")
            self.assertEqual(result, next_step)
            self.assertEqual(model.call_count, 2)
        with patch("classroom.read_draft", return_value="等式"), patch("teaching.call_model", return_value=initial):
            self.room.request(self.body)
            upgrade = self.room.request({**self.body, "level": 2})
            self.assertEqual(upgrade["source"], "offline")
            self.assertNotEqual(upgrade["text"], initial)

    def test_only_transcribed_work_is_repeated_to_student(self):
        raw = "你已经把右边的数移到左边了。接下来看哪里呢？"
        grounded = grounded_opening(raw, "2x = 7 - 3", 1, [])
        self.assertIn("2x = 7 - 3", grounded)
        self.assertNotIn("移到左边", grounded)
        self.assertNotIn("x = 2", grounded_opening(raw, "x = 2", 1, []))
        self.assertTrue(repeats_hint(grounded_opening(grounded, "2x = 7 - 3", 2, [grounded]), [grounded]))

    def test_hint_result_check_preserves_intermediate_steps_and_givens(self):
        for text in (
            "再看看，怎么把x = 5代入原方程左边验证一下？",
            "把你算出的 ｘ＝１/２ 代回原式检查。",
            "先想想，为什么 15÷3=5？",
            "接着验证 x 的值是五。",
            "先检查计算，再选 B。",
        ):
            with self.subTest(text=text):
                self.assertTrue(hint_gives_result(text))
        for text in (
            "先把 3x = 15 的两边同时除以 3。",
            "先把 3 x = 15 的两边同时除以 3。",
            "比较 2x = 7 - 3 的两边。",
            "先把 x + y = 8 写在第二行。",
            "把 y = 2x + 1 代回另一式。",
            "先把 x = 5 代进含 y 的式子。",
        ):
            with self.subTest(text=text):
                self.assertFalse(hint_gives_result(text, "已知 ｘ＝５，求 y。"))

    def test_leaking_level_three_is_rewritten_or_falls_back(self):
        leaked = "你已经写下中间式。再看看，怎么把x = 5代入原方程左边验证一下？"
        revised = "先把 3x = 15 的两边同时除以 3，再把你算出的值代回原式。"
        body = {**self.body, "question": "解方程：3x + 7 = 22", "level": 3}
        with patch("classroom.read_draft", return_value="3x = 15"), \
                patch("teaching.call_model", side_effect=[leaked, revised]) as model:
            hint = self.room.request(body)
            self.assertEqual(hint["source"], "teacher")
            self.assertEqual(hint["text"], revised)
            self.assertEqual(model.call_count, 2)
            self.assertNotIn(leaked, [message["content"] for message in model.call_args.args[0]])
        with patch("classroom.read_draft", return_value="3x = 15"), \
                patch("teaching.call_model", return_value=leaked) as model:
            hint = self.room.request({**body, "eventId": "2"})
            self.assertEqual(hint["source"], "offline")
            self.assertNotIn("x = 5", hint["text"])
            self.assertEqual(model.call_count, 2)

    def test_level_three_rewrites_a_lone_followup_question(self):
        raw = "你已经把等式化简为 3x = 15 了。再看看，怎么从这里求出 x 的值？"
        revised = "先把等式两边同时除以 3，再把你算出的值代回原式。"
        with patch("teaching.call_model", side_effect=[raw, revised]) as model:
            self.assertEqual(generate_hint(self.store.selected(), self.body, 3, [], "3x = 15"), revised)
            self.assertEqual(model.call_count, 2)


if __name__ == "__main__":
    unittest.main()
