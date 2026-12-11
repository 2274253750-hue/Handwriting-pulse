import base64
import io
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from companion import Companion
from dialogue import CHAT_TOTAL_SECONDS, ChatRoom, ModelUnavailable
from profiles import InputError, ProfileStore, preview
from teaching import ModelOutputTruncated, ModelSchedule, call_model


class InteractionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.teachers = ProfileStore(Path(temp.name) / "teachers")
        self.family = ProfileStore(Path(temp.name) / "family", family=True)
        self.room = ChatRoom(self.teachers)
        self.body = {"sessionId": "s", "conversationId": "c", "messageId": "m",
                     "text": "为什么？", "question": "解方程", "teacherId": "zhou-demo", "image": None}
        self.now = 200
        self.camera = Companion(self.family, lambda: self.now)
        self.share = self.camera.start("s")["shareId"]
        self.frame = bytes.fromhex("ffd8ff100affd9")

    def test_chat_retry_and_roles(self):
        with patch("dialogue.answer", side_effect=[TimeoutError(), "因为要先移项。", "先移项，再除以二。"]) as model:
            with self.assertRaises(ModelUnavailable):
                self.room.request(self.body)
            self.assertEqual(self.room.feed()[0]["messages"][0]["status"], "failed")
            first = self.room.request(self.body)
            self.assertEqual(first, self.room.request(self.body))
            self.room.request({**self.body, "messageId": "n", "text": "请完整讲解"})
            self.assertEqual(len(model.call_args.args[3]), 2)
            self.assertEqual(len(self.room.feed()[0]["messages"]), 4)
            self.assertEqual(first["teacher"], "周老师")
            self.assertEqual(self.teachers.selected()["name"], "林老师")
            with self.assertRaises(InputError):
                self.room.request({**self.body, "teacherId": "lin-demo"})

    def test_concurrent_same_chat(self):
        began, release = threading.Event(), threading.Event()
        def delayed(*args):
            began.set()
            release.wait(3)
            return "先观察一下等号。"
        with patch("dialogue.answer", side_effect=delayed) as m, ThreadPoolExecutor(2) as pool:
            one = pool.submit(self.room.request, self.body)
            self.assertTrue(began.wait(1))
            two = pool.submit(self.room.request, self.body)
            release.set()
            self.assertEqual(one.result(), two.result())
            self.assertEqual(m.call_count, 1)

    def test_ollama_length_reply_is_not_a_complete_answer(self):
        raw = json.dumps({"done": True, "done_reason": "length", "message": {"content": "算到一半"}}).encode()
        with patch('teaching.LOCAL_HTTP.open', return_value=io.BytesIO(raw)):
            with self.assertRaises(ModelOutputTruncated):
                call_model([])

    def test_truncated_chat_regenerates_once_with_original_context_and_remaining_time(self):
        image = base64.b64encode(self.frame).decode('ascii')
        payload = {**self.body, 'image': image, 'text': '请完整讲解', 'priorHint': '检查等式两边。'}
        complete = '先两边同时减去七，再两边除以三，最后代回原式检验。'
        with patch('dialogue.monotonic', side_effect=[100, 152]), \
             patch('dialogue.call_model', side_effect=[ModelOutputTruncated(), complete]) as model:
            self.assertEqual(self.room.request(payload)['text'], complete)
            self.assertEqual(self.room.request(payload)['text'], complete)
        first, retry = model.call_args_list
        self.assertEqual(first.kwargs['timeout'], 75)
        self.assertEqual(retry.kwargs['timeout'], CHAT_TOTAL_SECONDS - 52)
        self.assertLess(retry.kwargs['tokens'], first.kwargs['tokens'])
        messages, retried = first.args[0], retry.args[0]
        self.assertEqual(messages[1:], retried[1:])
        self.assertEqual(retried[-1]['images'], [image])
        self.assertIn(messages[0]['content'], retried[0]['content'])
        self.assertIn('完整的结论句', retried[0]['content'])
        self.assertEqual(len(self.room.feed()[0]['messages']), 2)

    def test_chat_never_publishes_truncated_or_unusable_results(self):
        for effects in ([ModelOutputTruncated(), ModelOutputTruncated()], [OSError()],
                        [ValueError()], ['Answer in English']):
            with self.subTest(effects=effects), patch('dialogue.call_model', side_effect=effects) as model:
                with self.assertRaises(ModelUnavailable):
                    self.room.request(self.body)
                self.assertEqual(model.call_count, len(effects))
                saved, = self.room.feed()[0]['messages']
                self.assertEqual((saved['role'], saved['status']), ('user', 'failed'))

    def test_short_followup_retries_when_model_omits_substitution(self):
        first = {**self.body, "question": "解方程 3x + 7 = 22", "text": "为什么两边都减去 7？"}
        followup = {**first, "messageId": "m2", "text": "接刚才的步骤，求出 x 并代回原式检验。",
                    "image": base64.b64encode(self.frame).decode()}
        complete = "由 3x = 15 得 x = 5。\n代入检验：左边 3×5 + 7 = 22，等于右边 22，所以原式成立。"
        with patch("dialogue.call_model", side_effect=["要让等式两边保持相等。", "15 ÷ 3 = 5。", complete]) as model:
            self.room.request(first)
            self.assertEqual(self.room.request(followup)["text"], complete)

        first_check, retry = [call.args[0] for call in model.call_args_list[1:]]
        self.assertIn("本轮学生明确要求验算", first_check[0]["content"])
        self.assertIn("上次回复漏掉", retry[0]["content"])
        self.assertEqual(retry[1:], first_check[1:])
        self.assertIn("images", retry[-1])
        self.assertEqual(len(self.room.feed()[0]["messages"]), 4)

    def test_verification_request_returns_complete_calculation_or_asks_for_missing_problem(self):
        for text, complete in [
            ("请验算一下。", "代入检验：3×5+7=22，左右两边相等，所以成立。"),
            ("检查一下这个解。", "把 5 代入原方程，3×5+7=22，与右边相同。"),
            ("别省略验算。", "代入检验：左边是 5，右边也是 5，原式成立。"),
            ("把它代回原式。", "代入检验：5 = 5，因此成立。"),
            ("请验算这个解。", "代入检验：f(a)=b，因此满足方程。"),
            ("请验算。", "请提供原方程和要验算的值。"),
        ]:
            with self.subTest(text=text, complete=complete), patch("dialogue.call_model", return_value=complete) as model:
                payload = {**self.body, "conversationId": str(len(self.room.feed()) + 1), "text": text}
                self.assertEqual(self.room.request(payload)["text"], complete)
                model.assert_called_once()

    def test_verification_without_work_is_not_returned_as_a_complete_reply(self):
        for incomplete in ("x = 5，代入检验即可。", "代入检验：把5代入后等于22，因此成立。",
                           "验算：左边等于右边，所以成立。", "请补充原式。"):
            with self.subTest(incomplete=incomplete), patch("dialogue.call_model", return_value=incomplete) as model:
                with self.assertRaises(ModelUnavailable):
                    self.room.request({**self.body, "question": "3x + 7 = 22", "text": "请验算 x = 5。"})
                self.assertEqual(model.call_count, 2)
                saved, = self.room.feed()[0]["messages"]
                self.assertEqual((saved["role"], saved["status"]), ("user", "failed"))

    def test_ordinary_reply_does_not_require_verification_when_student_declines_it(self):
        with patch("dialogue.call_model", return_value="两边同时除以三，得到 x = 5。") as model:
            self.room.request({**self.body, "text": "只给我答案，不用代回原式验算。"})
        model.assert_called_once()
        self.assertNotIn("本轮学生明确要求验算", model.call_args.args[0][0]["content"])

    def test_no_regeneration_after_deadline(self):
        with patch('dialogue.monotonic', side_effect=[100, 100 + CHAT_TOTAL_SECONDS]), \
             patch('dialogue.call_model', side_effect=ModelOutputTruncated()) as model:
            with self.assertRaises(ModelUnavailable):
                self.room.request(self.body)
            self.assertEqual(model.call_count, 1)

    def test_new_hint_in_existing_chat_survives_retry_and_followup(self):
        first_hint = "先读第一行。"
        next_hint = "对照两行等号右边的常数。"
        image = base64.b64encode(self.frame).decode("ascii")
        first = {**self.body, "priorHint": first_hint}
        second = {**self.body, "messageId": "m2", "text": "这一步呢？", "priorHint": next_hint, "image": image}
        third = {**self.body, "messageId": "m3", "text": "那还要做什么？"}
        with patch("dialogue.call_model", side_effect=["请读这一行。", TimeoutError(), "看看常数。", "再检验一次。"]) as model:
            self.room.request(first)
            with self.assertRaises(ModelUnavailable):
                self.room.request(second)
            reply = self.room.request({**second, "priorHint": "另一张卡", "image": None})
            self.assertEqual(reply, self.room.request({**second, "priorHint": "过期的卡"}))
            self.room.request(third)

        calls = [call.args[0] for call in model.call_args_list]
        self.assertEqual([json.loads(messages[0]["content"].split("参考资料：")[1])["最近一张提示卡"]
                          for messages in calls], [first_hint, next_hint, next_hint, next_hint])
        self.assertEqual(calls[1], calls[2])
        self.assertEqual(calls[2][-1]["images"], [image])
        self.assertNotIn("images", calls[3][-1])
        self.assertEqual([(m["role"], m["content"]) for m in calls[3][1:-1]],
                         [("user", first["text"]), ("assistant", "请读这一行。"),
                          ("user", second["text"]), ("assistant", "看看常数。")])
        user_texts = [message["text"] for message in self.room.feed()[0]["messages"] if message["role"] == "user"]
        self.assertEqual(user_texts, [first["text"], second["text"], third["text"]])

    def test_family_store_separate(self):
        person = self.family.save({"name": "姨姨", "work": "先问需不需要帮助", "persona": "爱说慢慢来", "phrase": "先歇一歇呀。"})
        self.family.select(person["id"])
        self.assertEqual(ProfileStore(self.family.directory, family=True).selected(), person)
        self.assertEqual({p["id"] for p in self.teachers.all()}, {"lin-demo", "zhou-demo"})
        self.assertEqual(self.teachers.selected()["id"], "lin-demo")

    def test_family_preview_uses_expression_guide_and_chinese_fields(self):
        fields = {"work": "让孩子决定何时继续。", "persona": "称呼孩子为小队长。", "phrase": "小队长，歇一站还是搭把手？"}
        with patch("profiles.call_model", return_value=json.dumps(fields)) as model:
            self.assertEqual(preview("虚构家人", fields["phrase"], family=True), {"name": "虚构家人", **fields})
            prompt = model.call_args.args[0][0]["content"]
            self.assertIn("recurring phrases", prompt)
            self.assertNotIn("Scope of Responsibility", prompt)
        for entry in ({"work": "Domain: 协调训练"}, {"persona": "说" * 201}):
            with self.subTest(entry=entry), patch("profiles.call_model", return_value=json.dumps({**fields, **entry})):
                with self.assertRaises(InputError):
                    preview("虚构家人", fields["phrase"], family=True)

    def sample(self, when, state, offer):
        self.now = when
        self.camera.share.last_frame = when
        self.camera.put_frame(self.share, self.frame)
        judgment = {"state": state, "offer": offer, "source": "model", "evidence": "目视当前草稿。",
                    "message": self.family.selected()["phrase"]}
        with patch("companion.observe", return_value=judgment):
            self.camera.tick({"shareId": self.share, "writing": {"started": False}})
            with self.camera.frames:
                self.assertTrue(self.camera.frames.wait_for(lambda: not self.camera.share.busy, 2))
        return self.camera.public()["care"]

    def test_model_decision_without_writing_threshold_and_duplicate_cooldown(self):
        self.assertIsNone(self.sample(200, "信息不足", False))
        care = self.sample(203, "可能紧张", True)
        self.assertEqual(care["text"], self.family.selected()["phrase"])
        self.assertEqual(self.sample(206, "可能紧张", True), care)
        self.assertEqual(len(self.camera.records("s")["records"]), 2)
        new = self.sample(325, "可能紧张", True)
        self.assertNotEqual(new["id"], care["id"])
        self.assertEqual(self.sample(328, "可能紧张", True), new)

    def test_usb_loss_expires_everything_no_resurrection(self):
        self.camera.put_frame(self.share, self.frame, 100)
        self.assertEqual(self.camera.next_frame(self.share, -1), (1, self.frame))
        self.assertEqual(self.camera.public()["capturedAt"], 100)
        self.now += 5
        self.assertFalse(self.camera.public()["active"])
        with self.assertRaises(InputError):
            self.camera.put_frame(self.share, self.frame)
        newer = self.camera.start("s")["shareId"]
        self.camera.stop(self.share)
        self.assertEqual(self.camera.public()["shareId"], newer)
        self.camera.stop(newer)
        self.assertFalse(self.camera.public()["active"])

    def test_stop_during_inference_discards_response(self):
        began, release, done = threading.Event(), threading.Event(), threading.Event()
        original = self.camera._sample
        def delayed(*args):
            began.set()
            release.wait(2)
            return {"state": "需要陪伴", "source": "model", "evidence": "眉间收紧。",
                    "offer": True, "message": "可以先歇一会儿呀。"}
        def finished(*args):
            original(*args)
            done.set()
        with patch("companion.observe", side_effect=delayed), patch.object(self.camera, "_sample", side_effect=finished):
            self.camera.put_frame(self.share, self.frame)
            self.camera.tick({"shareId": self.share, "writing": {"started": True, "rewritten": True}})
            self.assertTrue(began.wait(1))
            self.camera.stop(self.share)
            release.set()
            self.assertTrue(done.wait(1))
        self.assertIsNone(self.camera.public()["care"])
        self.assertEqual(self.camera.records("s"), {"records": []})

    def test_model_priority(self):
        gpu = ModelSchedule()
        order = []
        def job(priority):
            with gpu.reserve(priority, 2):
                order.append(priority)
        with ThreadPoolExecutor(2) as pool:
            with gpu.reserve(1, 2):
                low = pool.submit(job, 1)
                high = pool.submit(job, 0)
                for _ in range(100):
                    with gpu.condition:
                        if len(gpu.queue) == 2:
                            break
                    time.sleep(.002)
                with self.assertRaises(TimeoutError):
                    job(2)
            low.result()
            high.result()
        self.assertEqual(order, [0, 1])
