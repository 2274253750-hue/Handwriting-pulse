"""按会话与事件保存内存中的草稿，同一次提示的并发请求共享生成结果。"""

import base64
import binascii
import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from profiles import InputError
from question_ocr import decode_question_image
from teaching import EVENT_LABELS, fallback, generate_hint, read_draft


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9:_-]{1,96}", value):
        raise InputError("这条课堂事件的编号无效，请重新触发提示。")
    return value


def read_image(encoded):
    if encoded is None or encoded == "":
        return b"", ""
    if not isinstance(encoded, str) or len(encoded) > 4 * 1024 * 1024:
        raise InputError("草稿图过大，请重新触发提示。")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise InputError("草稿图未完整送达，请重试。") from None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return data, "image/jpeg"
    raise InputError("草稿图格式无效，请使用新版平板应用。")


@dataclass
class Hint:
    teacher: str
    done: threading.Event = field(default_factory=threading.Event)
    result: dict = field(default_factory=dict)
    ended: float = 0

    def public(self, level):
        if not self.done.is_set():
            return {"level": level, "text": "", "source": "teacher", "teacher": self.teacher, "status": "loading"}
        return {"level": level, "status": "ready", **self.result}


@dataclass
class Event:
    info: dict
    profile: dict
    picture: bytes
    mime: str
    question_picture: bytes = b""
    hints: dict = field(default_factory=dict)
    evidence: str | None = None
    image_lock: threading.Lock = field(default_factory=threading.Lock)

    def public(self):
        return {**self.info, "hasImage": bool(self.picture),
                "hints": [h.public(level) for level, h in sorted(self.hints.items())]}


class Classroom:
    def __init__(self, profiles):
        self.profiles = profiles
        self.events = OrderedDict()
        self.lock = threading.RLock()
        self.slots = threading.BoundedSemaphore(2)

    def feed(self):
        with self.lock:
            return [event.public() for event in reversed(self.events.values())]

    def image(self, session, identity):
        with self.lock:
            event = self.events.get((session, identity))
            return (event.picture, event.mime) if event and event.picture else (None, None)

    def request(self, body):
        key = identifier(body.get("sessionId")), identifier(body.get("eventId"))
        level, kind, duration = body.get("level"), body.get("type"), body.get("durationMs")
        question = body.get("question", "")
        if (type(level) is not int or level not in (1, 2, 3) or not isinstance(kind, str)
                or kind not in EVENT_LABELS or type(duration) is not int or duration < 0
                or not isinstance(question, str) or len(question) > 16000):
            raise InputError("平板发送的课堂事件格式无效，请重试。")
        with self.lock:
            event = self.events.get(key)
            if not event:
                picture, mime = read_image(body.get("image"))
                question_picture = decode_question_image(body["questionImage"]) if body.get("questionImage") is not None else b""
                if question_picture:
                    # 多次卡壳常发生在同一道题，只保留一份相同的 JPEG。
                    question_picture = next((old.question_picture for old in reversed(self.events.values())
                                             if old.question_picture == question_picture), question_picture)
                info = {"sessionId": key[0], "eventId": key[1], "type": kind, "durationMs": duration,
                        "question": question, "at": int(time.time() * 1000)}
                event = Event(info, self.profiles.selected(), picture, mime, question_picture)
                self.events[key] = event
                while len(self.events) > 32:
                    self.events.popitem(last=False)
            hint = event.hints.get(level)
            retry = (hint and hint.done.is_set() and hint.result["source"] == "offline"
                     and time.monotonic() - hint.ended >= 2)
            generate = not hint or retry
            if generate:
                hint = Hint(event.profile["name"])
                event.hints[level] = hint
            prior = [h.result["text"] for n, h in sorted(event.hints.items()) if n < level and h.done.is_set()]
        if not generate:
            hint.done.wait()
            return hint.result
        result = {"source": "offline", "text": fallback(kind, level), "teacher": ""}
        try:
            if self.slots.acquire(blocking=False):
                try:
                    deadline = time.monotonic() + 65
                    if event.picture:
                        with event.image_lock:
                            if event.evidence is None:
                                encoded = base64.b64encode(event.picture).decode("ascii")
                                event.evidence = read_draft(event.info, encoded, max(1, deadline - time.monotonic()))
                    text = generate_hint(event.profile, event.info, level, prior, event.evidence,
                                         timeout=max(1, deadline - time.monotonic()),
                                         question_image=base64.b64encode(event.question_picture).decode("ascii") if event.question_picture else None)
                    result = {"source": "teacher", "teacher": hint.teacher, "text": text}
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    # 避免在诊断日志中保存模型响应、题目或图片。
                    logging.warning("本机生成未完成，已使用本地提示（%s）", type(exc).__name__)
                finally:
                    self.slots.release()
        finally:
            with self.lock:
                hint.result = result
                hint.ended = time.monotonic()
                hint.done.set()
        return result
