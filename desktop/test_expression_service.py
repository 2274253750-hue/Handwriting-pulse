import base64
import io
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from expression_service import Outcome, classify, configuration
from server import App
from test_live_classroom import http_port, request


def jpeg(colour):
    output = io.BytesIO()
    Image.new("RGB", (24, 24), colour).save(output, "JPEG")
    return output.getvalue()


FRAME = jpeg("white")
NEWER_FRAME = jpeg("green")


class ExpressionObserverTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "expression-service.json"
        self.app = App(directory.name, 0)
        self.addCleanup(self.app.assessment.close)
        self.addCleanup(self.app.companion.close)
        self.addCleanup(self.app.live.close)
        self.configure()
        self.link_usb()
        self.start_lesson()

    def configure(self, **options):
        self.config.write_text(json.dumps({"enabled": True, **options}), encoding="utf-8")

    def link_usb(self):
        self.app.connections.usb_session = ("fake USB", time.monotonic())
        self.app.connections.status["usb"] = {"ok": True, "message": "USB"}

    def start_lesson(self):
        self.room = self.app.live.start({"sessionId": "test-student"})["shareId"]
        self.camera = self.app.live.set_camera({"shareId": self.room, "active": True})["cameraId"]

    def consent(self):
        return self.app.live.start_care("test-student", self.room)["shareId"]

    def frame(self, frame=FRAME):
        self.app.live.put_frame(self.camera, frame)

    def test_latest_frame_after_active_consent_and_usb_only(self):
        observer = self.app.expression
        with patch("expression_service.classify", return_value=Outcome("ok", "release", "unknown", "fixture")) as infer:
            self.frame()
            observer.sample()
            self.consent()
            observer.sample()
            infer.assert_not_called()
            self.frame()
            self.frame(NEWER_FRAME)
            observer.sample()
            observer.sample()
            infer.assert_called_once_with(("127.0.0.1", 17865), NEWER_FRAME)
            self.assertEqual(observer.public()["display"], "无法判断")
            self.assertEqual(observer.stats()["unknown"], 1)
            self.assertEqual(observer.stats()["freshRate"], 1)

            self.app.connections.usb_session = None
            self.assertIsNone(observer.public())
            self.link_usb()
            observer.sample()
            infer.assert_called_once()
            self.frame()
            observer.sample()
            self.assertEqual(infer.call_count, 2)
            self.app.live.set_camera({"shareId": self.room, "active": False})
            self.assertIsNone(observer.public())

    def test_one_in_flight_and_late_result_discarded_on_session_change(self):
        observer = self.app.expression
        self.consent()
        self.frame()
        entered, leave = threading.Event(), threading.Event()

        def delayed(_endpoint, _frame):
            entered.set()
            leave.wait(2)
            return Outcome("ok", "release", "smile", "fixture")

        with patch("expression_service.classify", side_effect=delayed) as infer:
            flight = threading.Thread(target=observer.sample)
            flight.start()
            try:
                self.assertTrue(entered.wait(2))
                self.start_lesson()
                self.consent()
                self.frame(NEWER_FRAME)
                observer.sample()
                self.assertTrue(observer.stats()["inFlight"])
                self.assertIsNone(observer.public())
                infer.assert_called_once()
            finally:
                leave.set()
                flight.join(3)
            self.assertIsNone(observer.public())
            self.assertEqual(observer.stats()["discarded"], 1)
            observer.sample()
            self.assertEqual(observer.public()["display"], "嘴角上提")

    def test_shadow_and_rollback_leave_care_and_scores_untouched(self):
        observer = self.app.expression
        self.configure(shadow=True)
        consent = self.consent()
        self.frame()
        with patch("expression_service.classify", return_value=Outcome("ok", "shadow", "surprise", "fixture")):
            observer.sample()
        self.assertEqual(observer.stats()["fresh"], 1)
        self.assertIsNone(observer.public())
        self.assertIsNone(self.app.companion.public()["care"])
        self.assertEqual(self.app.companion.records(self.room), {"records": []})

        self.configure()
        with patch("expression_service.classify", return_value=Outcome("ok", "shadow", "surprise", "fixture")):
            observer.sample()
        self.assertIsNone(observer.public())

        self.configure(shadow=False)
        with patch("expression_service.classify", return_value=Outcome("busy", "release")):
            observer.sample()
        self.assertEqual(observer.public()["display"], "暂不可用")
        self.assertEqual(observer.stats()["busy"], 1)
        self.assertEqual(observer.stats()["unknown"], 0)

        self.configure(enabled=False)
        observer.sample()
        self.assertIsNone(observer.public())
        self.assertEqual(self.app.companion.public()["shareId"], consent)
        self.assertEqual(observer.stats()["attempts"], 3)

    def test_diagnostics_teacher_only(self):
        self.configure(shadow=False)
        self.consent()
        self.frame()
        with patch("expression_service.classify", return_value=Outcome("ok", "release", "surprise", "fixture-v1")):
            self.app.expression.sample()
        with http_port(self.app, False) as web, http_port(self.app, True) as tablet:
            with request(web, "/api/state") as response:
                self.assertEqual(json.load(response)["expression"]["display"], "睁眼并张口")
            with request(web, "/api/expression/stats") as response:
                self.assertEqual(json.load(response)["fresh"], 1)
            with request(tablet, "/api/expression/stats") as response:
                self.assertEqual(response.status, 404)


class ExpressionProtocolTest(unittest.TestCase):
    def test_service_receives_only_jpeg_and_deadline_and_returns_status(self):
        observed = []

        class FakeService(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                observed.append((self.path, body, self.headers["X-InkPulse-Deadline-Ms"]))
                status = (200, 429, 504, 503, 200)[len(observed) - 1]
                answer = json.dumps({"label": "surprise", "model_version": "fixture-v1"}).encode()
                self.send_response(status)
                if len(observed) != 5:
                    self.send_header("X-InkPulse-Mode", "release")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                try:
                    self.wfile.write(answer)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), FakeService) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                endpoint = "127.0.0.1", server.server_port
                start_ms = int(time.time() * 1000)
                first, *other = [classify(endpoint, FRAME) for _ in range(5)]
                self.assertEqual(first, Outcome("ok", "release", "surprise", "fixture-v1"))
                self.assertEqual([item.status for item in other], ["busy", "timeout", "unavailable", "unavailable"])
                for path, body, deadline in observed:
                    self.assertEqual(path, "/v1/expression")
                    self.assertEqual(body, {"image": base64.b64encode(FRAME).decode("ascii")})
                    self.assertGreater(int(deadline), start_ms)
            finally:
                server.shutdown()
                worker.join(2)

    def test_configuration_is_loopback_only_and_explicit_opt_out_wins(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                "os.environ", {"INKPULSE_EXPRESSION_URL": "http://127.0.0.1:17865/v1/expression"}):
            config = Path(directory) / "expression-service.json"
            self.assertTrue(configuration(directory).shadow)
            config.write_text('{"enabled":false}', encoding="utf-8")
            self.assertIsNone(configuration(directory))
            config.write_text('{"enabled":true,"url":"http://remote.invalid/v1/expression"}', encoding="utf-8")
            self.assertIsNone(configuration(directory))


if __name__ == "__main__":
    unittest.main()
