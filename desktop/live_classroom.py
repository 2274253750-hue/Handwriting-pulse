"""Keep a single live classroom's canvas and latest camera frame in memory."""

import json
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

from classroom import identifier
from companion import FRAME_TTL, validate_frame
from profiles import InputError
from question_ocr import decode_question_image


INK_TTL = 5
MAX_STROKES = 4096
MAX_POINTS = 160_000
MAX_BATCH_POINTS = 2048
MAX_SEQUENCE = 2**53 - 1
TOOLS = {"pen", "eraser"}


def number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def positive_int(value):
    return type(value) is int and 0 < value <= MAX_SEQUENCE


def brush(item):
    value = item.get("tool")
    if not isinstance(value, str) or value not in TOOLS:
        raise InputError("实时笔迹的工具类型无效。")
    result = {"tool": value}
    if "color" in item:
        color = item["color"]
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise InputError("实时笔迹的颜色无效。")
        result["color"] = color
    if "width" in item:
        if not number(item["width"], 1, 32):
            raise InputError("实时笔迹的笔宽无效。")
        result["width"] = item["width"]
    return result


def points(items, limit):
    if not isinstance(items, list) or len(items) > limit:
        raise InputError("实时笔迹的点数超出单次传输限制。")
    result = []
    for item in items:
        if not isinstance(item, dict) or not all(number(item.get(axis), -32768, 32768) for axis in ("x", "y")):
            raise InputError("实时笔迹坐标无效。")
        result.append({"x": item["x"], "y": item["y"]})
    return result


def snapshot(data):
    if not isinstance(data, dict) or not all(number(data.get(dim), 0.01, 16384) for dim in ("width", "height")):
        raise InputError("实时画布尺寸无效。")
    items = data.get("strokes")
    if not isinstance(items, list) or len(items) > MAX_STROKES:
        raise InputError("实时画布的笔画超出单次传输限制。")
    strokes = []
    seen = set()
    total = 0
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not positive_int(item.get("id")) or type(item.get("open")) is not bool:
            raise InputError("实时画布的笔画格式无效。")
        key, opened = item["id"], item["open"]
        if key in seen or (opened and index != len(items) - 1):
            raise InputError("实时画布的笔画顺序无效。")
        seen.add(key)
        path = points(item.get("points"), MAX_POINTS - total)
        total += len(path)
        strokes.append({"id": key, **brush(item), "points": path, "open": opened})
    return {"width": data["width"], "height": data["height"], "strokes": strokes}, total


def operations(items):
    if not isinstance(items, list) or len(items) > 256:
        raise InputError("实时笔迹操作超出单次传输限制。")
    result = []
    count = 0
    for item in items:
        if not isinstance(item, dict) or not positive_int(item.get("id")):
            raise InputError("实时笔迹操作的编号无效。")
        name = item.get("type")
        if name not in ("begin", "points", "end", "undo"):
            raise InputError("实时笔迹的操作类型无效。")
        entry = {"type": name, "id": item["id"]}
        if name == "begin":
            entry.update(brush(item))
        if name == "points":
            entry["points"] = points(item.get("points"), MAX_BATCH_POINTS - count)
            count += len(entry["points"])
        result.append(entry)
    return result


def draft_question(body, default=""):
    value = body.get("question", default)
    if not isinstance(value, str) or len(value) > 16000:
        raise InputError("题干过长，请缩短后重试。")
    return value


@dataclass
class LiveCamera:
    identity: str
    last_frame: float
    frame: bytes = b""
    count: int = 0
    captured_at: int = 0
    received_at: int = 0


@dataclass
class LiveSession:
    identity: str
    session_id: str
    question: str
    last_ink: float
    seq: int = 0
    captured_at: int = 0
    canvas: dict | None = None
    point_count: int = 0
    question_photo: bytes = b""
    question_photo_version: int = 0
    camera: LiveCamera | None = None
    stroke_ids: set = field(default_factory=set)

    def apply(self, ops):
        if not ops:
            return True
        if self.canvas is None:
            return False

        strokes = self.canvas["strokes"]
        # Simulate only the end of the drawing, keeping the batch atomic without copying its points.
        remaining = len(strokes)
        changed = []
        added_ids, removed_ids = set(), set()
        total = self.point_count
        for op in ops:
            kind, key = op["type"], op["id"]
            if not changed and remaining:
                remaining -= 1
                last = strokes[remaining]
                changed.append([last["id"], last["open"], len(last["points"])])
            current = changed[-1] if changed else None
            if kind == "begin":
                if (current and current[1] or key in added_ids or
                        key in self.stroke_ids and key not in removed_ids or remaining + len(changed) >= MAX_STROKES):
                    return False
                changed.append([key, True, 0])
                added_ids.add(key)
            elif not current or current[0] != key:
                return False
            elif kind == "undo":
                total -= current[2]
                changed.pop()
                added_ids.discard(key)
                removed_ids.add(key)
            elif not current[1]:
                return False
            elif kind == "points":
                count = len(op["points"])
                total += count
                current[2] += count
                if total > MAX_POINTS:
                    return False
            else:
                current[1] = False

        for op in ops:
            kind, key = op["type"], op["id"]
            if kind == "begin":
                stroke = op.copy()
                del stroke["type"]
                strokes.append({**stroke, "points": [], "open": True})
            elif kind == "points":
                strokes[-1]["points"].extend(op["points"])
            elif kind == "end":
                strokes[-1]["open"] = False
            else:
                strokes.pop()
        self.stroke_ids.difference_update(removed_ids)
        self.stroke_ids.update(added_ids)
        self.point_count = total
        return True


class LiveClassroom:
    def __init__(self, companion, clock=time.monotonic):
        self.companion = companion
        self.clock = clock
        self.changed = threading.Condition()
        self.current = None
        self.closed = False
        self.revision = 0
        self.history = deque(maxlen=48)

    def _status(self):
        session = self.current
        camera = session.camera if session else None
        return {
            "active": session is not None,
            "shareId": session.identity if session else "",
            "question": session.question if session else "",
            "questionPhotoVersion": session.question_photo_version if session else 0,
            "seq": session.seq if session else 0,
            "cameraActive": camera is not None,
            "cameraId": camera.identity if camera else "",
            "cameraReady": bool(camera and camera.frame),
            "cameraFrameCount": camera.count if camera else 0,
            "cameraCapturedAt": camera.captured_at if camera else 0,
            "cameraReceivedAt": camera.received_at if camera else 0,
        }

    def _event(self, **values):
        return json.dumps({**self._status(), **values}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _publish(self, *, fresh=False, **values):
        self.revision += 1
        if fresh:
            # Reconnecting readers receive the new canvas instead of old operations.
            self.history.clear()
        else:
            self.history.append((self.revision, self._event(**values)))
        self.changed.notify_all()

    def _clear_camera(self, session):
        if session.camera:
            self.companion.stop_linked(session.camera.identity)
            session.camera.frame = b""
            session.camera = None

    def _clear(self):
        if self.current:
            self._clear_camera(self.current)
            self.companion.end_classroom(self.current.identity)
            self.current.canvas = None
            self.current = None
            self._publish(fresh=True)

    def _expire(self):
        if not self.current:
            return
        now = self.clock()
        if now - self.current.last_ink >= INK_TTL:
            self._clear()
        elif self.current.camera and now - self.current.camera.last_frame >= FRAME_TTL:
            self._clear_camera(self.current)
            self._publish()

    def _get(self, identity):
        self._expire()
        if not self.current or self.current.identity != identity:
            raise InputError("课堂已结束，请在平板上重新进入课堂。")
        return self.current

    def start(self, body):
        session_id = identifier(body.get("sessionId"))
        question = draft_question(body)
        with self.changed:
            if self.closed:
                raise InputError("教师端正在关闭。")
            if self.current:
                self._clear_camera(self.current)
                self.companion.end_classroom(self.current.identity)
                self.current.canvas = None
            session = LiveSession(uuid.uuid4().hex, session_id, question, self.clock())
            self.current = session
            self._publish(fresh=True)
            return {"shareId": session.identity}

    def stop(self, identity):
        with self.changed:
            if self.current and self.current.identity == identity:
                self._clear()

    def expire(self):
        with self.changed:
            self._expire()

    def close(self):
        with self.changed:
            self.closed = True
            self._clear()
            self.changed.notify_all()

    def public(self, *, include_records=False):
        with self.changed:
            self._expire()
            status = self._status()
            if include_records:
                status["companionRecords"] = (self.companion.records(self.current.identity)["records"]
                                              if self.current else [])
            return status

    def question_photo(self, identity, version):
        with self.changed:
            self._expire()
            session = self.current
            if session and session.identity == identity and str(session.question_photo_version) == version:
                return session.question_photo
            return b""

    def ink(self, body):
        identity = identifier(body.get("shareId"))
        seq = body.get("seq")
        if not positive_int(seq):
            raise InputError("实时笔迹批次的编号无效。")
        captured_at = body.get("capturedAt", 0)
        if not positive_int(captured_at):
            captured_at = 0
        photo = body.get("questionImage")
        updated_photo = decode_question_image(photo) if photo is not None else b""
        with self.changed:
            session = self._get(identity)
            if seq <= session.seq:
                return {"seq": session.seq}
            question = draft_question(body, session.question)
            is_snapshot = "snapshot" in body
            if is_snapshot:
                session.canvas, session.point_count = snapshot(body["snapshot"])
                session.stroke_ids = {stroke["id"] for stroke in session.canvas["strokes"]}
                ops = []
            else:
                if seq != session.seq + 1:
                    return {"seq": session.seq, "resync": True}
                ops = operations(body.get("ops", []))
                if not session.apply(ops):
                    return {"seq": session.seq, "resync": True}

            question_changed = question != session.question
            session.question = question
            if "questionImage" in body and updated_photo != session.question_photo:
                session.question_photo = updated_photo
                session.question_photo_version = seq if updated_photo else 0
                question_changed = True
            session.seq = seq
            session.last_ink = self.clock()
            if is_snapshot or ops:
                session.captured_at = captured_at
            if is_snapshot:
                self._publish(fresh=True)
            elif ops:
                self._publish(ops=ops, capturedAt=captured_at)
            elif question_changed:
                self._publish()
            return {"seq": seq}

    def set_camera(self, body):
        identity = identifier(body.get("shareId"))
        active = body.get("active")
        if type(active) is not bool:
            raise InputError("实时摄像头状态无效。")
        with self.changed:
            session = self._get(identity)
            if active and not session.camera:
                session.camera = LiveCamera(uuid.uuid4().hex, self.clock())
                self._publish()
            elif not active and session.camera:
                self._clear_camera(session)
                self._publish()
            return {"active": active, "cameraId": session.camera.identity if session.camera else ""}

    def _camera(self, identity):
        camera = self.current.camera if self.current else None
        return camera if camera and camera.identity == identity else None

    def put_frame(self, identity, data, captured_at=0):
        validate_frame(data)
        with self.changed:
            self._expire()
            camera = self._camera(identity)
            if not camera:
                raise InputError("实时摄像头已关闭，请在平板上重新开启。")
            camera.frame, camera.last_frame = data, self.clock()
            camera.count += 1
            camera.captured_at = captured_at
            camera.received_at = int(time.time() * 1000)
            self.companion.put_linked_frame(identity, data, captured_at)
            if camera.count == 1:
                self._publish()
            else:
                self.changed.notify_all()

    def next_frame(self, identity, previous):
        with self.changed:
            while not self.closed:
                self._expire()
                camera = self._camera(identity)
                if not camera:
                    return None
                if camera.frame and camera.count != previous:
                    return camera.count, camera.frame
                self.changed.wait(0.5)
            return None

    def expression_frame(self):
        with self.changed:
            self._expire()
            session = self.current
            camera = session.camera if session else None
            if camera and camera.frame:
                frame = self.companion.linked_frame(camera.identity, session.identity)
                if frame:
                    consent, seq, last_frame, jpeg = frame
                    return (session.identity, camera.identity, consent), seq, last_frame, jpeg
            return None

    def start_care(self, session_id, identity):
        session_id = identifier(session_id)
        with self.changed:
            session = self._get(identity)
            if session.session_id != session_id or not session.camera:
                raise InputError("请在开启课堂摄像头后开启家人陪伴。")
            return self.companion.start(session_id, live_camera_id=session.camera.identity,
                                        classroom_id=session.identity)

    def next_event(self, previous, timeout=10):
        deadline = time.monotonic() + timeout
        with self.changed:
            while not self.closed:
                self._expire()
                if previous is None or previous != self.revision:
                    if previous is not None and self.history and self.history[0][0] <= previous + 1 <= self.history[-1][0]:
                        return self.history[previous + 1 - self.history[0][0]]
                    current = self.current
                    values = {"snapshot": current.canvas, "capturedAt": current.captured_at} if current and current.canvas else {}
                    return self.revision, self._event(**values)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return previous, b""
                self.changed.wait(min(0.5, remaining))
            return None
