import base64
import io
import json
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from classroom import Classroom
from dialogue import ChatRoom
from profiles import InputError, ProfileStore
from question_ocr import MAX_IMAGE_BASE64, QuestionRecognitionUnavailable, decode_question_image, recognize_question
from teaching import ModelOutputTruncated
from test_live_classroom import http_port, request


def sample(size=(80, 40), *, blank=False, fmt="JPEG"):
    im = Image.new("RGB", size, "white")
    if not blank:
        ImageDraw.Draw(im).text((2, 2), "x+2=3", fill="black")
    buffer = io.BytesIO()
    im.save(buffer, fmt)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


class QuestionOCRTest(unittest.TestCase):
    def test_live_photo_version_clear_and_expiry(self):
        from server import App
        image = sample()
        with tempfile.TemporaryDirectory() as directory:
            app = App(directory, 0)
            self.addCleanup(app.companion.close)
            self.addCleanup(app.live.close)
            with http_port(app, False) as web, http_port(app, True) as device:
                share = app.live.start({"sessionId": "test-photo"})["shareId"]
                url = f"/api/live/question-image?shareId={share}&v=1"
                with request(device, "/api/live/ink", {"shareId": share, "seq": 1, "ops": [],
                        "questionImage": image, "question": "题图"}) as res:
                    self.assertEqual(res.status, 200)
                self.assertEqual(app.live.public()["questionPhotoVersion"], 1)
                self.assertNotIn(image, json.dumps(app.live.public()))
                with request(web, url) as res:
                    self.assertEqual(res.getheader("Content-Type"), "image/jpeg")
                    self.assertEqual(res.read(), base64.b64decode(image))
                with request(device, url) as res:
                    self.assertEqual(res.status, 404)
                with self.assertRaises(InputError):
                    app.live.ink({"shareId": share, "seq": 2, "questionImage": "invalid"})
                app.live.ink({"shareId": share, "seq": 2, "ops": [], "question": "仅改文字"})
                self.assertEqual(app.live.public()["questionPhotoVersion"], 1)
                app.live.ink({"shareId": share, "seq": 3, "ops": [], "questionImage": None})
                with request(web, url) as res:
                    self.assertEqual(res.status, 404)
                app.live.ink({"shareId": share, "seq": 4, "ops": [], "questionImage": image})
                app.live.stop(share)
                self.assertFalse(app.live.question_photo(share, "4"))

    def test_hint_freezes_exercise_photo_separately_from_observed_draft(self):
        image, alternate, draft = sample(), sample((90, 50)), sample((75, 35))
        payload = {"sessionId": "sample", "eventId": "e", "type": "pause_erase", "level": 1,
                   "durationMs": 3000, "question": "手动校对过的题目", "questionImage": image, "image": draft}
        with tempfile.TemporaryDirectory() as directory, patch("classroom.read_draft", return_value="A=B") as read, \
                patch("teaching.call_model", side_effect=["先看看你的中间式。", "请标出对应边。"]) as model:
            room = Classroom(ProfileStore(directory))
            self.assertEqual(room.request(payload)["source"], "teacher")
            self.assertEqual(room.request({**payload, "level": 2, "questionImage": alternate})["source"], "teacher")
            self.assertEqual(read.call_args.args[1], draft)
            self.assertEqual(read.call_count, 1)
            for call in model.call_args_list:
                rules, user = call.args[0]
                self.assertIn("原题图片", rules["content"])
                self.assertEqual(user["images"], [image])
                self.assertEqual(json.loads(user["content"])["从草稿直接辨认出的线索"], "A=B")
            self.assertNotIn(image, json.dumps(room.feed()))

    def test_chat_tracks_same_exercise_and_orders_question_then_draft(self):
        image, draft = sample(), sample((70, 30))
        body = {"sessionId": "s", "conversationId": "c", "messageId": "one", "teacherId": "zhou-demo",
                "question": "校对后的题意", "questionImage": image, "text": "这道题如何下手？", "image": draft}
        with tempfile.TemporaryDirectory() as directory, patch("dialogue.call_model", return_value="先看看题图。") as model:
            chat = ChatRoom(ProfileStore(directory))
            chat.request(body)
            chat.request({**body, "messageId": "two", "image": None})
            first, second = [call.args[0] for call in model.call_args_list]
            self.assertEqual(first[-1]["images"], [image, draft])
            self.assertIn("第二张图是学生本轮的草稿", first[0]["content"])
            self.assertEqual(second[-1]["images"], [image])
            self.assertIn("校对后的题意", second[0]["content"])
            self.assertNotIn(image, json.dumps(chat.feed()))
            with self.assertRaises(InputError):
                chat.request({**body, "messageId": "three", "questionImage": sample((90, 40))})

    def test_transcribes_question_at_device_port(self):
        image = sample()
        expected = {"text": "1. 解方程：x + 2 = 3。\nA. 1    B. 2"}
        with patch("question_ocr.call_model", return_value=json.dumps(expected)) as model:
            with http_port(object(), True) as device, request(device, "/api/questions/recognize", {"image": image}) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.load(response), expected)
            with http_port(object(), False) as web, request(web, "/api/questions/recognize", {"image": image}) as response:
                self.assertEqual(response.status, 404)
        model.assert_called_once()
        self.assertEqual(model.call_args.args[0][-1]["images"], [image])

    def test_invalid_or_blank_images_never_reach_model(self):
        image = sample()
        bad = [None, "", "abc!", "也不是图片", sample(fmt="PNG"), "A" * (MAX_IMAGE_BASE64 + 1),
               base64.b64encode(base64.b64decode(image)[:-80]).decode(), sample((4097, 10)),
               sample((3001, 2000)), sample(blank=True)]
        with patch("question_ocr.call_model") as model:
            for value in bad:
                with self.assertRaises(InputError):
                    recognize_question({"image": value})
        model.assert_not_called()
        self.assertTrue(decode_question_image(sample(blank=True)).startswith(b"\xff\xd8"))

    def test_unreadable_vs_unavailable_errors(self):
        body = {"image": sample()}
        with patch("question_ocr.call_model", return_value='{"text":"   "}'), self.assertRaisesRegex(InputError, "清晰"):
            recognize_question(body)
        for failure, message in [(TimeoutError(), "超时"), (OSError(), "Ollama"),
                                 (ModelOutputTruncated(), "裁剪"), (ValueError(), "完整")]:
            with patch("question_ocr.call_model", side_effect=failure), self.assertRaisesRegex(QuestionRecognitionUnavailable, message):
                recognize_question(body)
        for output in ('not json', '{"text":3}', '[]'):
            with patch("question_ocr.call_model", return_value=output), self.assertRaises(QuestionRecognitionUnavailable):
                recognize_question(body)
