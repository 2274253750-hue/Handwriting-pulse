"""仅在配置明确启用时向本机分类器发送一帧，不保存图片或预测。"""

import base64
import http.client
import json
import math
import os
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from companion import SAMPLE_INTERVAL


DEFAULT_URL = "http://127.0.0.1:17865/v1/expression"
CONFIG_NAME = "expression-service.json"
LABELS = {
    "neutral": "未见明显目标动作", "smile": "嘴角上提", "brow_furrow": "眉部收紧",
    "surprise": "睁眼并张口", "unknown": "无法判断",
}
TIMEOUT = 2.5
MAX_REPLY = 2048
RESULT_TTL = SAMPLE_INTERVAL + TIMEOUT


@dataclass(frozen=True)
class Configuration:
    endpoint: tuple[str, int]
    shadow: bool
    modified_at: int | None


@dataclass(frozen=True)
class Outcome:
    status: str
    mode: str | None = None
    label: str | None = None
    model_version: str | None = None


def configuration(directory):
    """本地文件优先。仅由环境变量开启时以旁路模式运行。"""
    url = os.environ.get("INKPULSE_EXPRESSION_URL")
    shadow = True
    modified_at = None
    if directory is not None:
        try:
            with (Path(directory) / CONFIG_NAME).open("rb") as file:
                raw = file.read(4097)
                modified_at = os.fstat(file.fileno()).st_mtime_ns
            if len(raw) > 4096:
                return None
            config = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(config, dict) or config.get("enabled") is not True:
                return None
            url = config.get("url", DEFAULT_URL)
            shadow = config.get("shadow", False)
            if type(shadow) is not bool:
                return None
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            return None
    if not isinstance(url, str) or not url:
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "::1") or
                parts.path != "/v1/expression" or parts.query or parts.fragment or
                parts.username is not None or parts.password is not None or parts.port == 0):
            return None
        return Configuration((parts.hostname, parts.port or 80), shadow, modified_at)
    except ValueError:
        return None


def classify(endpoint, jpeg):
    """直接连接回环地址；不读取代理设置，不跟随 HTTP 重定向。"""
    host, port = endpoint
    connection = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
    mode = None
    try:
        body = json.dumps({"image": base64.b64encode(jpeg).decode("ascii")}, separators=(",", ":"))
        headers = {"Content-Type": "application/json",
                   "X-InkPulse-Deadline-Ms": str(int((time.time() + TIMEOUT) * 1000))}
        connection.request("POST", "/v1/expression", body=body, headers=headers)
        with connection.getresponse() as response:
            mode = response.getheader("X-InkPulse-Mode")
            if response.status == 429:
                return Outcome("busy", mode)
            if response.status == 504:
                return Outcome("timeout", mode)
            if response.status != 200:
                return Outcome("unavailable", mode)
            raw = response.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY or mode not in ("shadow", "release"):
            return Outcome("unavailable", mode)
        result = json.loads(raw.decode("utf-8"))
        if not isinstance(result, dict) or set(result) != {"label", "model_version"}:
            return Outcome("unavailable", mode)
        label, version = result.get("label"), result.get("model_version")
        if (not isinstance(label, str) or label not in LABELS or not isinstance(version, str) or
                not 1 <= len(version) <= 100 or not version.strip() or not version.isprintable()):
            return Outcome("unavailable", mode)
        return Outcome("ok", mode, label, version.strip())
    except TimeoutError:
        return Outcome("timeout", mode)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return Outcome("unavailable", mode)
    finally:
        connection.close()


class ExpressionObserver:
    """由独立线程抽取一帧，当前会话只保留一项短时结果。"""

    def __init__(self, directory, live, connections):
        self.directory = directory
        self.live = live
        self.connections = connections
        self.lock = threading.Lock()
        self.scope = None
        self.generation = 0
        self.result = None
        self.last_seq = -1
        self.next_at = 0.0
        self.in_flight = False
        self.counts = Counter()
        self.latencies = deque(maxlen=2048)

    def _current(self):
        config = configuration(self.directory)
        usb = self.connections.usb_session
        frame = self.live.expression_frame() if config and usb else None
        if frame and frame[2] >= usb[1]:
            identity, seq, at, jpeg = frame
            scope = (config, usb, identity)
        else:
            scope, seq, at, jpeg = None, -1, 0.0, b""
        if self.scope != scope:
            self.scope = scope
            self.generation += 1
            self.result = None
            self.last_seq = -1
            self.next_at = 0.0
        return scope, seq, at, jpeg

    def sample(self):
        with self.lock:
            scope, seq, at, jpeg = self._current()
            start = time.monotonic()
            if not scope or seq == self.last_seq or self.in_flight or start < self.next_at:
                return
            self.last_seq = seq
            self.next_at = start + SAMPLE_INTERVAL
            self.in_flight = True
            generation = self.generation
            self.counts["attempts"] += 1

        config, _, _ = scope
        outcome = classify(config.endpoint, jpeg)
        done = time.monotonic()
        if done - start > TIMEOUT:
            outcome = Outcome("timeout", outcome.mode)

        with self.lock:
            self._current()
            self.in_flight = False
            self.latencies.append(round((done - start) * 1000))
            if self.generation != generation or done - at >= RESULT_TTL:
                self.counts["discarded"] += 1
                return
            self.counts[outcome.status] += 1
            if outcome.label == "unknown":
                self.counts["unknown"] += 1
            self.result = outcome, at + RESULT_TTL

    def run(self, stopped):
        while not stopped.is_set():
            self.sample()
            wait = self.next_at - time.monotonic()
            stopped.wait(min(0.25, wait) if wait > 0 else 0.25)

    def public(self):
        with self.lock:
            scope, _, _, _ = self._current()
            if not scope or scope[0].shadow or not self.result:
                return None
            outcome, expiry = self.result
            remaining = expiry - time.monotonic()
            if remaining <= 0:
                self.result = None
                return None
            if outcome.mode == "shadow":
                return None
            live, camera, companion = scope[2]
            value = {"shareId": live, "cameraId": camera, "companionShareId": companion,
                     "expiresAt": int((time.time() + remaining) * 1000)}
            if outcome.status == "ok" and outcome.mode == "release":
                return {**value, "display": LABELS[outcome.label], "label": outcome.label,
                        "model_version": outcome.model_version}
            return {**value, "display": "暂不可用"}

    def stats(self):
        with self.lock:
            counts, ms = self.counts.copy(), sorted(self.latencies)
            in_flight = self.in_flight

        def percentile(fraction):
            return ms[math.ceil(len(ms) * fraction) - 1] if ms else None

        attempted = counts["attempts"]
        return {"attempts": attempted, "fresh": counts["ok"], "unknown": counts["unknown"],
                "busy": counts["busy"], "timeout": counts["timeout"],
                "unavailable": counts["unavailable"], "discarded": counts["discarded"],
                "inFlight": in_flight, "freshRate": counts["ok"] / attempted if attempted else None,
                "latencySamples": len(ms), "p50Ms": percentile(0.5), "p95Ms": percentile(0.95)}
