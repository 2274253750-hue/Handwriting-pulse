import base64
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from companion import Companion
from dialogue import ModelUnavailable
from family_inference import observe, reply
from profiles import InputError
from teaching import COMPANION_MODEL


PROFILE = {"id": "aunt", "name": "小姨", "persona": "叫小树", "work": "问孩子是否想歇会儿", "phrase": "小树，歇会儿吗？"}
FRAME = bytes.fromhex("ffd8ff0102ffd9")
DRAFT = bytes.fromhex("89504e470d0a1a0a0102")


class Family:
    def selected(self):
        return PROFILE.copy()


def judgment(**changes):
    return {"state": "可能紧张", "evidence": "笔记中反复改动同一行。", "source": "model",
            "selfReport": "", "noteSummary": "3x=6", "offer": True, "message": "小树，我们歇会儿也好。", **changes}


class FamilyCompanionTest(unittest.TestCase):
    def setUp(self):
        self.service = Companion(Family(), clock=lambda: 10)
        self.share = self.service.start("session", classroom_id="class1")["shareId"]
        self.body = {"shareId": self.share, "exercise": 1, "question": "求未知数"}
        self.open = {**self.body, "opened": True, "conversationId": "chat"}
        self.chat = {**self.body, "conversationId": "chat", "messageId": "one", "text": "能陪我一会儿吗？"}

    def test_actual_inputs_and_family_fallback(self):
        result = judgment(source="student", selfReport="我写不下去了", message="")
        with patch("family_inference.call_model", return_value=json.dumps(result)) as model:
            data = observe(FRAME, DRAFT, "方程", {"pauseMs": 4000}, PROFILE)
            args = model.call_args
            message = args.args[0][1]
            self.assertEqual([base64.b64decode(x) for x in message["images"]], [FRAME, DRAFT])
            self.assertEqual(json.loads(message["content"])["书写情况"], {"pauseMs": 4000})
            self.assertIn("叫小树", message["content"])
            self.assertEqual(args.kwargs["model"], COMPANION_MODEL)
            self.assertEqual(data["message"], PROFILE["phrase"])
            self.assertEqual(data["evidence"], "笔记自述：“我写不下去了”")
            for draft, question in [(b"", "方程"), (DRAFT, "抄写：“我写不下去 了。”")]:
                uncertain = observe(FRAME, draft, question, {}, PROFILE)
                self.assertEqual((uncertain["state"], uncertain["source"], uncertain["offer"], uncertain["message"]),
                                 ("信息不足", "model", False, ""))
        with patch("family_inference.call_model", return_value=json.dumps(judgment(state="信息不足"))) as model:
            self.assertFalse(observe(FRAME, b"", "", {}, PROFILE)["offer"])
            self.assertEqual(len(model.call_args.args[0][1]["images"]), 1)

    def test_family_chat_model_and_private_context(self):
        with patch("family_inference.call_model", return_value="小树，我听着呢。") as model:
            history = [{"role": "user", "content": "我有点着急。"}, {"role": "assistant", "content": "我听到了。"}]
            self.assertEqual(reply(PROFILE, "方程", DRAFT, PROFILE["phrase"], "3x=6", history, "我想继续。"), "小树，我听着呢。")
            messages = model.call_args.args[0]
            self.assertEqual(model.call_args.kwargs["model"], COMPANION_MODEL)
            self.assertNotIn(PROFILE["phrase"], messages[0]["content"])
            self.assertIn("3x=6", messages[0]["content"])
            self.assertEqual(messages[1:3], history)
            self.assertIn(history[0]["content"], messages[-1]["content"])
            self.assertEqual(base64.b64decode(messages[-1]["images"][0]), DRAFT)

    def test_repeated_opening_gets_one_focused_retry(self):
        history = [{"role": "user", "content": "我写久了有点累。"}, {"role": "assistant", "content": "小树，我听到了。"}]
        correction = "小树，你刚说是写久了有点累，想自己选接下来怎么做。"
        with patch("family_inference.call_model", side_effect=[PROFILE["phrase"], correction]) as model:
            actual = reply(PROFILE, "", b"", PROFILE["phrase"], "", history, "你记得原因吗？")
            self.assertEqual(actual, correction)
            self.assertEqual(model.call_count, 2)
            self.assertIn("我写久了有点累。", model.call_args.args[0][-1]["content"])
        with patch("family_inference.call_model", return_value=PROFILE["phrase"]) as model:
            with self.assertRaises(ValueError):
                reply(PROFILE, "", b"", PROFILE["phrase"], "", history, "你记得原因吗？")
            self.assertEqual(model.call_count, 2)

    def test_note_delta_manual_open_and_classroom_record_lifecycle(self):
        self.service.put_frame(self.share, FRAME)
        with patch("companion.observe", return_value=judgment()) as model:
            self.service.tick({**self.body, "draftVersion": 4, "image": base64.b64encode(DRAFT).decode()})
            with self.service.frames:
                self.assertTrue(self.service.frames.wait_for(lambda: not self.service.share.busy, 2))
            self.assertEqual(model.call_args.args[:2], (FRAME, DRAFT))
            res = self.service.tick({**self.body, "draftVersion": 4})
        self.assertEqual(self.service.draft(self.share)[0], DRAFT)
        card_id = res["care"]["id"]
        opening = {**self.open, "careId": card_id}
        self.assertEqual(self.service.opened(opening), self.service.opened(opening))
        self.assertIsNone(self.service.tick(self.body)["care"])
        self.service.opened({**opening, "opened": False})
        self.service.feedback({"shareId": self.share, "careId": card_id, "feedback": "okay"})
        entries = self.service.records("class1")["records"]
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["opened"])
        self.assertEqual(entries[0]["feedback"], "okay")
        self.service.tick({**self.body, "draftVersion": 3, "image": None})
        self.assertEqual(self.service.draft(self.share)[0], DRAFT)
        self.service.tick({**self.body, "draftVersion": 5, "image": None})
        self.assertEqual(self.service.draft(self.share)[0], b"")
        self.service.stop(self.share)
        self.service.start("session", classroom_id="class1")
        self.assertEqual(self.service.records("class1")["records"], entries)
        self.assertEqual(self.service.records("other")["records"], [])
        self.service.end_classroom("class1")
        self.assertEqual(self.service.records("class1")["records"], [])

    def test_open_after_rewriting_uses_snapshot_and_current_note(self):
        self.service.put_frame(self.share, FRAME)
        with patch("companion.observe", return_value=judgment(noteSummary="我不知道怎么移项")):
            self.service.tick({**self.body, "draftVersion": 4, "image": base64.b64encode(DRAFT).decode()})
            with self.service.frames:
                self.assertTrue(self.service.frames.wait_for(lambda: not self.service.share.busy, 2))
        new = DRAFT + b"new"
        card = self.service.tick({**self.body, "draftVersion": 5, "image": base64.b64encode(new).decode()})["care"]
        self.service.opened({**self.open, "careId": card["id"]})
        with patch("companion.reply", return_value="小树，慢慢来。") as model:
            self.service.chat(self.chat)
        self.assertEqual(model.call_args.args[2:5], (new, card["text"], "我不知道怎么移项"))
        self.assertEqual(self.service.share.cards[card["id"]][2], "我不知道怎么移项")

    def test_revised_family_with_same_id_invalidates_old_dialogue(self):
        self.service.opened(self.open)
        first = self.service.tick(self.body)["family"]
        revised = {**PROFILE, "persona": "改用小船这个称呼"}
        with patch.object(self.service.families, "selected", return_value=revised):
            second = self.service.tick(self.body)["family"]
            self.assertEqual(first["id"], second["id"])
            self.assertNotEqual(first["revision"], second["revision"])
            self.assertEqual(self.service.share.open_thread, "")
            with self.assertRaises(InputError):
                self.service.chat(self.chat)

    def test_same_message_concurrency_context_and_retry(self):
        self.service.opened(self.open)
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.set()
            release.wait(2)
            return "小树，我听着呢。"
        with patch("companion.reply", side_effect=delayed) as model, ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.service.chat, self.chat)
            self.assertTrue(entered.wait(1))
            second = pool.submit(self.service.chat, self.chat)
            release.set()
            self.assertEqual(first.result(2), second.result(2))
            self.assertEqual(model.call_count, 1)
        with self.assertRaises(InputError):
            self.service.chat({**self.chat, "text": "换个内容"})
        later = {**self.chat, "messageId": "two", "text": "我好了。"}
        with patch("companion.reply", side_effect=[TimeoutError(), "那就好。"]) as model:
            with self.assertRaises(ModelUnavailable):
                self.service.chat(later)
            self.assertEqual(self.service.chat(later)["text"], "那就好。")
            self.assertEqual(model.call_args.args[-2][0]["content"], self.chat["text"])
        self.assertNotIn(self.chat["text"], repr(self.service.records("class1")))

    def test_question_switch_discards_response_and_stale_tick(self):
        self.service.opened(self.open)
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.set()
            release.wait(2)
            return "旧题回答。"
        with patch("companion.reply", side_effect=delayed), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.service.chat, self.chat)
            self.assertTrue(entered.wait(1))
            self.service.tick({**self.body, "exercise": 2, "question": "新题"})
            self.service.tick({**self.body, "image": base64.b64encode(DRAFT).decode()})
            release.set()
            with self.assertRaises(InputError):
                future.result(2)
        self.assertEqual(self.service.public()["question"], "新题")
        self.assertEqual(self.service.draft(self.share)[0], b"")
