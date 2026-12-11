import http.client
import json
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from companion import Companion
from live_classroom import INK_TTL, LiveClassroom
from profiles import InputError, ProfileStore
from server import App, Handler, data_directory, serve


FRAME = bytes.fromhex("ffd8ff100affd9")
POINT = {"x": 12.5, "y": 42}
EMPTY_CANVAS = {"width": 720, "height": 400, "strokes": []}


class LiveClassroomTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        families = ProfileStore(Path(directory.name) / "family", family=True)
        self.now = 50
        self.care = Companion(families, lambda: self.now)
        self.live = LiveClassroom(self.care, lambda: self.now)
        self.share = self.live.start({"sessionId": "student", "question": "演算"})["shareId"]

    def ink(self, seq, **data):
        return self.live.ink({"shareId": self.share, "seq": seq, **data})

    def event(self, previous=None):
        rev, body = self.live.next_event(previous, timeout=0)
        return rev, json.loads(body) if body else None

    def camera(self, active):
        return self.live.set_camera({"shareId": self.share, "active": active})

    def test_incremental_active_stroke_undo_and_reconnect(self):
        self.assertEqual(self.ink(1, snapshot=EMPTY_CANVAS, capturedAt=100), {"seq": 1})
        current, first = self.event()
        self.assertEqual(first["capturedAt"], 100)
        self.assertEqual(first["snapshot"], EMPTY_CANVAS)
        ops = [{"type": "begin", "id": 8, "tool": "pen"}, {"type": "points", "id": 8, "points": [POINT]}]
        self.ink(2, ops=ops, capturedAt=150)
        current, delta = self.event(current)
        self.assertEqual(delta["ops"], ops)
        self.assertEqual(delta["capturedAt"], 150)
        self.assertEqual(self.event()[1]["snapshot"]["strokes"], [{"id": 8, "tool": "pen", "points": [POINT], "open": True}])
        self.assertEqual(self.ink(2, ops=ops), {"seq": 2})
        self.assertIsNone(self.event(current)[1])

        self.ink(3, ops=[{"type": "end", "id": 8}, {"type": "begin", "id": 9, "tool": "eraser"},
                         {"type": "points", "id": 9, "points": [POINT]}, {"type": "end", "id": 9}])
        self.assertEqual([stroke["tool"] for stroke in self.event()[1]["snapshot"]["strokes"]], ["pen", "eraser"])
        self.ink(4, ops=[{"type": "undo", "id": 9}, {"type": "begin", "id": 9, "tool": "pen"}])
        self.assertEqual([stroke["tool"] for stroke in self.event()[1]["snapshot"]["strokes"]], ["pen", "pen"])

    def test_gaps_and_invalid_batches_do_not_partially_apply(self):
        self.ink(1, snapshot=EMPTY_CANVAS)
        self.assertEqual(self.ink(3, ops=[]), {"seq": 1, "resync": True})
        self.assertEqual(self.ink(2, ops=[{"type": "begin", "id": 1, "tool": "pen"},
                                          {"type": "points", "id": 2, "points": [POINT]}]),
                         {"seq": 1, "resync": True})
        self.assertEqual(self.event()[1]["snapshot"], EMPTY_CANVAS)
        rotated = {**EMPTY_CANVAS, "width": 400, "height": 720}
        self.assertEqual(self.ink(4, snapshot=rotated), {"seq": 4})
        self.assertEqual(self.event()[1]["snapshot"], rotated)
        with self.assertRaises(InputError):
            self.ink(5, snapshot={**rotated, "width": float("nan")})
        self.assertEqual(self.event()[1]["snapshot"], rotated)

    def test_per_stroke_style_survives_incremental_drawing_and_redo_snapshot(self):
        style = {"color": "#C25348", "width": 5.5}
        legacy = {"id": 1, "tool": "pen", "points": [POINT], "open": False}
        active = {"id": 2, "tool": "pen", **style, "points": [POINT], "open": True}
        self.ink(1, snapshot={**EMPTY_CANVAS, "strokes": [legacy]})
        rev, _ = self.event()
        begin = {"type": "begin", "id": 2, "tool": "pen", **style}
        self.ink(2, ops=[begin, {"type": "points", "id": 2, "points": [POINT]}])
        self.assertEqual(self.event(rev)[1]["ops"][0], begin)
        self.assertEqual(self.event()[1]["snapshot"]["strokes"], [legacy, active])
        self.ink(3, ops=[{"type": "end", "id": 2}, {"type": "undo", "id": 2}])
        self.assertEqual(self.event()[1]["snapshot"]["strokes"], [legacy])
        restored = {**EMPTY_CANVAS, "strokes": [legacy, {**active, "open": False}]}
        self.ink(4, snapshot=restored)
        self.assertEqual(self.event()[1]["snapshot"], restored)
        for bad_style in ({"color": "orange"}, {"width": 64}, {"width": True}):
            with self.subTest(bad_style=bad_style), self.assertRaises(InputError):
                self.ink(5, ops=[{"type": "undo", "id": 2}, {**begin, **bad_style}])
        self.assertEqual(self.event()[1]["snapshot"], restored)

    def test_question_heartbeat_and_expiry_clear_backlog(self):
        self.ink(1, snapshot=EMPTY_CANVAS)
        rev, _ = self.event()
        self.now += INK_TTL - 1
        self.ink(2, ops=[])
        self.assertIsNone(self.event(rev)[1])
        self.ink(3, question="", ops=[])
        rev, event = self.event(rev)
        self.assertEqual(event["question"], "")
        self.assertNotIn("snapshot", event)
        self.now += INK_TTL
        _, event = self.event(rev)
        self.assertFalse(event["active"])
        self.assertNotIn("snapshot", event)
        with self.assertRaises(InputError):
            self.ink(4, snapshot=EMPTY_CANVAS)
        latest = self.live.start({"sessionId": "next"})["shareId"]
        self.live.stop(self.share)
        self.assertEqual(self.live.public()["shareId"], latest)

    def test_camera_is_independent_and_shared_with_care_only_by_opt_in(self):
        self.ink(1, snapshot=EMPTY_CANVAS)
        token = self.camera(True)["cameraId"]
        self.live.put_frame(token, FRAME, 123)
        self.assertFalse(self.care.public()["active"])
        self.assertEqual(self.live.next_frame(token, -1), (1, FRAME))
        with self.assertRaises(InputError):
            self.live.start_care("another", self.share)
        linked = self.live.start_care("student", self.share)["shareId"]
        self.assertEqual(self.care.public()["frameCount"], 0)
        with self.assertRaises(InputError):
            self.care.put_frame(linked, FRAME)
        self.live.put_frame(token, FRAME, 456)
        self.assertEqual(self.care.public()["capturedAt"], 456)
        self.care.stop(linked)
        self.assertTrue(self.live.public()["cameraActive"])
        self.live.start_care("student", self.share)
        self.camera(False)
        self.assertIsNone(self.live.next_frame(token, -1))
        self.assertTrue(self.live.public()["active"])
        self.assertFalse(self.care.public()["active"])
        resumed = self.camera(True)["cameraId"]
        self.assertNotEqual(token, resumed)
        with self.assertRaises(InputError):
            self.live.put_frame(token, FRAME)
        self.live.stop(self.share)
        self.assertIsNone(self.live.next_frame(resumed, -1))
        self.assertFalse(self.live.public()["active"])

    def test_stale_camera_expires_while_ink_heartbeats_continue(self):
        token = self.camera(True)["cameraId"]
        self.now += 3
        self.ink(1, snapshot=EMPTY_CANVAS)
        self.now += 2
        self.assertFalse(self.live.public()["cameraActive"])
        self.assertTrue(self.live.public()["active"])
        with self.assertRaises(InputError):
            self.live.put_frame(token, FRAME)


@contextmanager
def http_port(app, device):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        http.app, http.device = app, device
        worker = threading.Thread(target=http.serve_forever)
        worker.start()
        try:
            yield http.server_port
        finally:
            http.shutdown()
            worker.join(2)


@contextmanager
def request(port, path, body=None, content_type="application/json"):
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
        connection.request("GET" if data is None else "POST", path, data, {"Content-Type": content_type})
        with connection.getresponse() as response:
            yield response


def read_live(response):
    while line := response.readline():
        if line.startswith(b"data: "):
            return json.loads(line[6:])
    raise AssertionError("Expected a live SSE message")


class LiveEndpointTest(unittest.TestCase):
    def test_empty_profile_path_override_uses_the_daily_directory(self):
        daily = Path("local-data") / "笔迹脉搏" / "教师端"
        with patch.dict("os.environ", {"LOCALAPPDATA": "local-data", "INKPULSE_DATA_DIR": ""}):
            self.assertEqual(data_directory(), daily)
        with patch.dict("os.environ", {"LOCALAPPDATA": "local-data", "INKPULSE_DATA_DIR": "test-data"}):
            self.assertEqual(data_directory(), Path("test-data"))

    def test_sse_mjpeg_and_port_separation(self):
        with tempfile.TemporaryDirectory() as directory:
            app = App(directory, 0)
            self.addCleanup(app.companion.close)
            self.addCleanup(app.live.close)
            with http_port(app, False) as web, http_port(app, True) as device, request(web, "/api/live/events") as sse:
                self.assertEqual(sse.getheader("Content-Type"), "text/event-stream; charset=utf-8")
                self.assertFalse(read_live(sse)["active"])
                with request(web, "/api/live/start", {"sessionId": "student"}) as response:
                    self.assertEqual(response.status, 404)
                with request(device, "/api/live/start", {"sessionId": "student"}) as response:
                    share = json.load(response)["shareId"]
                self.assertEqual(read_live(sse)["shareId"], share)
                with request(device, "/api/live/ink", {"shareId": share, "seq": 1, "snapshot": EMPTY_CANVAS}) as response:
                    self.assertEqual(json.load(response), {"seq": 1})
                self.assertEqual(read_live(sse)["snapshot"], EMPTY_CANVAS)
                with request(device, "/api/live/camera", {"shareId": share, "active": True}) as response:
                    camera = json.load(response)["cameraId"]
                with request(device, f"/api/live/frame?shareId={camera}", FRAME, "image/jpeg") as response:
                    self.assertEqual(json.load(response), {"ok": True})
                with request(web, f"/api/live/camera?shareId={camera}") as response:
                    self.assertEqual(response.getheader("Content-Type"), "multipart/x-mixed-replace; boundary=inkpulse")
                    self.assertEqual(response.readline(), b"--inkpulse\r\n")
                    self.assertIn(b"image/jpeg", response.readline())
                    response.readline()
                    response.readline()
                    self.assertEqual(response.read(len(FRAME)), FRAME)
                with request(device, "/api/live/stop", {"shareId": share}) as response:
                    self.assertEqual(json.load(response), {"ok": True})
                state = read_live(sse)
                while state["active"]:
                    state = read_live(sse)
                self.assertFalse(state["cameraActive"])

    def test_launcher_events_close_server(self):
        with tempfile.TemporaryDirectory() as directory, patch("connections.Connections.monitor"):
            stop, ready = threading.Event(), threading.Event()
            worker = threading.Thread(target=serve, args=(directory, 0, 0),
                                      kwargs={"stop_event": stop, "ready_event": ready}, daemon=True)
            worker.start()
            try:
                self.assertTrue(ready.wait(2))
            finally:
                stop.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())
