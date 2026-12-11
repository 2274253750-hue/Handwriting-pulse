"""临时前摄帧、实时预览与家人陪伴。这里只持有最近一帧。"""

import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field

from classroom import identifier, read_image
from dialogue import ModelUnavailable
from family_inference import observe, reply, writing_context
from profiles import InputError


FRAME_TTL = 4
SAMPLE_INTERVAL = 2.8
CARE_COOLDOWN = 120
MAX_CARDS = 12
MAX_THREADS = 8


def validate_frame(data):
    if not 4 <= len(data) <= 1024 * 1024 or not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9"):
        raise InputError("摄像头画面无效，请重新开启共享。")


@dataclass
class FamilyTurn:
    text: str
    answer: str = ""
    pending: bool = True


@dataclass
class FamilyThread:
    profile: dict
    opening: str
    opening_note: str
    care_id: str
    turns: dict = field(default_factory=dict)


@dataclass
class Share:
    identity: str
    last_frame: float
    live_camera_id: str
    classroom_id: str
    family_revision: str = ""
    frame: bytes = b""
    seq: int = 0
    received_at: int = 0
    captured_at: int = 0
    question: str = ""
    exercise: int = 0
    generation: int = 0
    on_canvas: bool = True
    draft: bytes = b""
    mime: str = ""
    draft_version: int = 0
    client_version: int = -1
    last_sample: float = -100
    sampled_seq: int = -1
    busy: bool = False
    care: dict | None = None
    care_at: float = -100
    open_thread: str = ""
    threads: dict = field(default_factory=dict)
    cards: dict = field(default_factory=dict)


def describe_family(profile):
    values = [profile.get(field, "") for field in ("id", "name", "persona", "work", "phrase")]
    revision = hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()[:20]
    return {"id": profile["id"], "name": profile["name"], "revision": revision}


class Companion:
    def __init__(self, families, clock=time.monotonic):
        self.families = families
        self.clock = clock
        self.frames = threading.Condition()
        self.share = None
        self.lesson = ""
        self.entries = []
        self.cooldown = {}

    def _expire(self):
        if self.share and self.clock() - self.share.last_frame >= FRAME_TTL:
            self._clear()

    def _clear(self):
        if self.share:
            self.share.frame = self.share.draft = b""
            self.share.threads.clear()
            self.share.cards.clear()
            self.share = None
        self.frames.notify_all()

    def _get(self, identity):
        self._expire()
        if not self.share or self.share.identity != identity:
            raise InputError("共享已结束，请在平板上重新开启陪伴。")
        return self.share

    def start(self, session, *, live_camera_id="", classroom_id=""):
        identifier(session)
        lesson = identifier(classroom_id or session)
        with self.frames:
            self._clear()
            if self.lesson != lesson:
                self.entries.clear()
                self.cooldown.clear()
                self.lesson = lesson
            family = describe_family(self.families.selected())
            self.share = Share(uuid.uuid4().hex, self.clock(), live_camera_id, lesson, family["revision"])
            return {"shareId": self.share.identity, "family": family}

    def end_classroom(self, classroom_id):
        with self.frames:
            if classroom_id == self.lesson:
                self._clear()
                self.entries.clear()
                self.cooldown.clear()
                self.lesson = ""

    def records(self, classroom_id):
        with self.frames:
            return {"records": [dict(entry) for entry in self.entries] if classroom_id == self.lesson else []}

    def preview_session(self, identity):
        with self.frames:
            self._expire()
            share = self.share
            if share and (share.live_camera_id or share.identity) == identity:
                return share.identity
            return None

    def linked_frame(self, camera_id, classroom_id):
        with self.frames:
            self._expire()
            share = self.share
            if share and share.live_camera_id == camera_id and share.classroom_id == classroom_id and share.frame:
                return share.identity, share.seq, share.last_frame, share.frame
            return None

    def stop(self, identity):
        with self.frames:
            if self.share and self.share.identity == identity:
                self._clear()

    def stop_linked(self, camera_id):
        with self.frames:
            if self.share and self.share.live_camera_id == camera_id:
                self._clear()

    def close(self):
        with self.frames:
            self._clear()
            self.entries.clear()
            self.cooldown.clear()
            self.lesson = ""

    def expire(self):
        with self.frames:
            self._expire()

    def put_frame(self, identity, data, captured_at=0):
        validate_frame(data)
        with self.frames:
            share = self._get(identity)
            if share.live_camera_id:
                raise InputError("陪伴使用课堂摄像头，请在平板上恢复课堂画面。")
            self._put_frame(share, data, captured_at)

    def put_linked_frame(self, camera_id, data, captured_at):
        with self.frames:
            self._expire()
            if self.share and self.share.live_camera_id == camera_id:
                self._put_frame(self.share, data, captured_at)

    def _put_frame(self, share, data, captured_at):
        share.frame, share.last_frame = data, self.clock()
        share.received_at = int(time.time() * 1000)
        share.captured_at = captured_at
        share.seq += 1
        self.frames.notify_all()

    def next_frame(self, identity, previous):
        with self.frames:
            while True:
                self._expire()
                share = self.share
                if not share or share.identity != identity:
                    return None
                if share.frame and share.seq != previous:
                    return share.seq, share.frame
                self.frames.wait(0.6)

    def public(self):
        with self.frames:
            self._expire()
            share = self.share
            profile = self.families.selected()
            family = self._sync_family(share, profile) if share else describe_family(profile)
            return {"active": bool(share), "shareId": share.identity if share else "",
                    "family": family,
                    "care": share.care if share else None, "question": share.question if share else "",
                    "draftVersion": share.draft_version if share and share.draft else 0,
                    "frameCount": share.seq if share else 0, "receivedAt": share.received_at if share else 0,
                    "capturedAt": share.captured_at if share else 0}

    def draft(self, identity):
        with self.frames:
            share = self._get(identity)
            return share.draft, share.mime

    def _sync_family(self, share, profile):
        family = describe_family(profile)
        if share.family_revision != family["revision"]:
            share.family_revision = family["revision"]
            share.generation += 1
            share.open_thread = ""
            share.cards.clear()
            share.threads.clear()
            share.care = None
            self.frames.notify_all()
        return family

    def _context(self, share, body):
        exercise = body.get("exercise", share.exercise)
        question = body.get("question", share.question)
        if type(exercise) is not int or exercise < 0 or not isinstance(question, str) or len(question) > 16000:
            raise InputError("题号或题干无效，请返回草稿后重试。")
        if exercise < share.exercise:
            return False
        if exercise != share.exercise or question != share.question:
            share.exercise, share.question = exercise, question
            share.generation += 1
            share.draft, share.mime = b"", ""
            share.draft_version += 1
            share.client_version = -1
            share.care = None
            share.open_thread = ""
            share.threads.clear()
            share.cards.clear()
            self.frames.notify_all()
        return True

    def tick(self, body):
        identity = identifier(body.get("shareId"))
        image = read_image(body.get("image")) if "image" in body else None
        version = body.get("draftVersion")
        if version is not None and (type(version) is not int or version < 0):
            raise InputError("草稿版本无效。")
        with self.frames:
            share = self._get(identity)
            profile = self.families.selected()
            family = self._sync_family(share, profile)
            if not self._context(share, body):
                return {"care": None, "family": family}
            if image is not None and (version is None or version >= share.client_version):
                if version is not None:
                    share.client_version = version
                if image[0] != share.draft:
                    share.draft, share.mime = image
                    share.draft_version += 1
            on_canvas = body.get("onCanvas", True) is True
            if on_canvas != share.on_canvas:
                share.generation += 1
                share.on_canvas = on_canvas
            now = self.clock()
            viewing_chat = bool(share.open_thread) or body.get("chatOpen") is True
            if (on_canvas and not viewing_chat and share.frame and share.seq != share.sampled_seq
                    and not share.busy and now - share.last_sample >= SAMPLE_INTERVAL):
                share.busy = True
                share.last_sample = now
                share.sampled_seq = share.seq
                threading.Thread(target=self._sample, daemon=True,
                    args=(share, share.generation, now, share.frame, share.draft, share.question,
                          writing_context(body.get("writing")), profile)).start()
            return {"care": share.care if on_canvas and not viewing_chat and now - share.care_at <= 15 else None,
                    "family": family}

    def _sample(self, share, generation, at, frame, draft, question, writing, profile):
        try:
            result = observe(frame, draft, question, writing, profile)
            with self.frames:
                self._expire()
                if (self.share is not share or share.generation != generation or not share.on_canvas or share.open_thread
                        or self.clock() - at > 18 or profile != self.families.selected()
                        or result["source"] == "student" and draft != share.draft):
                    return
                self._record(share, at, result, profile)
        except (OSError, ValueError, KeyError, TypeError):
            # 观察失败没有产生可归因的状态；不将模型不可用记作“平稳”或负面。
            pass
        finally:
            with self.frames:
                share.busy = False
                self.frames.notify_all()

    def _record(self, share, at, result, profile):
        state, source = result["state"], result["source"]
        timestamp = int(time.time() * 1000)
        key = (share.exercise, profile["id"], state)
        offer = result["offer"] and self.clock() - self.cooldown.get(key, -float("inf")) >= CARE_COOLDOWN
        previous = self.entries[-1] if self.entries else None
        if (offer or not previous or (previous["state"], previous["source"], previous["exercise"])
                != (state, source, share.exercise)):
            record = {"id": uuid.uuid4().hex, "at": timestamp, "state": state, "source": source,
                      "evidence": result["evidence"], "exercise": share.exercise}
            self.entries.append(record)
        if offer:
            care = {"id": uuid.uuid4().hex, "text": result["message"], "family": profile["name"],
                    "familyId": profile["id"], "confirmedAt": timestamp,
                    "decisionMs": round(1000 * max(0, self.clock() - at))}
            record.update(careId=care["id"], text=care["text"], family=care["family"], opened=False)
            if len(share.cards) >= MAX_CARDS:
                del share.cards[next(iter(share.cards))]
            share.cards[care["id"]] = (care, record, result.get("noteSummary", ""))
            share.care, share.care_at = care, self.clock()
            self.cooldown[key] = share.care_at

    def opened(self, body):
        identity = identifier(body.get("conversationId"))
        opening = body.get("opened")
        if type(opening) is not bool:
            raise InputError("对话窗口状态无效。")
        with self.frames:
            share = self._get(identifier(body.get("shareId")))
            profile = self.families.selected()
            self._sync_family(share, profile)
            if not self._context(share, body):
                raise InputError("已切换练习，请重新打开对话。")
            thread = share.threads.get(identity)
            if opening:
                card_id = body.get("careId") or ""
                if card_id:
                    identifier(card_id)
                if thread and card_id and thread.care_id != card_id:
                    raise InputError("关心卡片已更换，请重新打开。")
                if thread is None:
                    card = share.cards.get(card_id)
                    if card_id and card is None:
                        raise InputError("这张关心卡片已结束，请重新打开家人对话。")
                    if len(share.threads) >= MAX_THREADS:
                        obsolete = next((key for key, item in share.threads.items()
                                         if not any(turn.pending for turn in item.turns.values())), None)
                        if obsolete is None:
                            raise InputError("家人正在回复消息，请稍后再打开。")
                        del share.threads[obsolete]
                    thread = FamilyThread(profile, card[0]["text"] if card else "", card[2] if card else "", card_id)
                    share.threads[identity] = thread
                    if card:
                        card[1]["opened"] = True
                if share.open_thread != identity:
                    share.generation += 1
                    share.open_thread = identity
                share.care = None
            elif share.open_thread == identity:
                share.open_thread = ""
            return {"family": profile["name"], "conversationId": identity}

    def feedback(self, body):
        care_id = identifier(body.get("careId"))
        feedback = body.get("feedback")
        if feedback not in ("continue", "okay"):
            raise InputError("没有这项反馈。")
        with self.frames:
            share = self._get(identifier(body.get("shareId")))
            card = share.cards.get(care_id)
            if card is None:
                raise InputError("这张关心卡片已结束。")
            card[1]["feedback"] = feedback
            if share.care and share.care["id"] == care_id:
                share.care = None
            return {"ok": True}

    def chat(self, body):
        share_id = identifier(body.get("shareId"))
        identity, message_id = identifier(body.get("conversationId")), identifier(body.get("messageId"))
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise InputError("请填写消息，长度不超过两千字。")
        text = text.strip()
        with self.frames:
            share = self._get(share_id)
            self._sync_family(share, self.families.selected())
            if not self._context(share, body):
                raise InputError("已切换练习，请重新打开对话。")
            thread = share.threads.get(identity)
            if not thread or thread.profile != self.families.selected():
                raise InputError("家人对话已更换，请重新打开。")
            turn = thread.turns.get(message_id)
            if turn and turn.text != text:
                raise InputError("消息编号已用于其他内容。")
            if turn and turn.pending:
                self.frames.wait_for(lambda: not turn.pending or self.share is not share
                                     or share.threads.get(identity) is not thread, timeout=40)
                self._get(share_id)
                if share.threads.get(identity) is not thread or thread.profile != self.families.selected():
                    raise InputError("家人对话已更换。")
                if not turn.answer:
                    raise ModelUnavailable("家人陪伴暂时未能回复，请重试。")
            if turn and turn.answer:
                return {"text": turn.answer, "family": thread.profile["name"],
                        "messageId": message_id, "conversationId": identity}
            if any(other.pending for other in thread.turns.values()):
                raise InputError("正在回复上一条消息。")
            if turn and next(reversed(thread.turns)) != message_id:
                raise InputError("已有新的对话，请将这句话再次发送。")
            history = []
            for prior in list(thread.turns.values())[-7:]:
                if prior.answer:
                    history.extend([{"role": "user", "content": prior.text}, {"role": "assistant", "content": prior.answer}])
            turn = FamilyTurn(text)
            thread.turns[message_id] = turn
            question, draft = share.question, share.draft
        try:
            answer = reply(thread.profile, question, draft, thread.opening, thread.opening_note, history, text)
            with self.frames:
                self._get(share_id)
                if share.threads.get(identity) is not thread or thread.profile != self.families.selected():
                    raise InputError("家人对话已更换，请重新打开。")
                turn.answer = answer
                return {"text": answer, "family": thread.profile["name"],
                        "messageId": message_id, "conversationId": identity}
        except InputError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ModelUnavailable("本地家人陪伴暂时未能回复，请重试。") from exc
        finally:
            with self.frames:
                turn.pending = False
                self.frames.notify_all()
