"""Single-flight loopback inference for a frozen visible-action classifier."""

import argparse
import base64
import io
import json
import logging
import threading
import time
from collections import Counter, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from .bundle import load_json, verify_bundle, verify_release
from .model import Classifier, LABELS


DEADLINE_HEADER = "X-InkPulse-Deadline-Ms"
MODE_HEADER = "X-InkPulse-Mode"
MAX_BODY = 4_200_000
MAX_SECONDS = 2.5


def label_for(scores, threshold):
    label = max(LABELS, key=scores.__getitem__)
    if threshold is not None and scores[label] < threshold:
        return "unknown"
    return label


class InferenceServer(ThreadingHTTPServer):
    def __init__(self, address, classifier, metadata, mode):
        self.classifier = classifier
        self.metadata = metadata
        self.mode = mode
        self.slot = threading.Lock()
        self.metrics_lock = threading.Lock()
        self.counts = Counter()
        self.latencies = deque(maxlen=2048)
        super().__init__(address, Handler)

    def record(self, event, elapsed=None):
        with self.metrics_lock:
            self.counts[event] += 1
            if elapsed is not None:
                self.latencies.append(elapsed)

    def status(self):
        with self.metrics_lock:
            return {"model_version": self.metadata["model_version"], "mode": self.mode,
                    "candidate_sha256": self.metadata["candidate_sha256"], "counts": dict(self.counts),
                    "latency_seconds": list(self.latencies), "busy": self.slot.locked()}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(MAX_SECONDS)
        super().setup()

    def log_message(self, *args):
        return

    def _send(self, status, data):
        body = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header(MODE_HEADER, self.server.mode)
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.server.record("disconnected")

    def do_GET(self):
        if self.path == "/healthz" and self.headers.get("Origin") is None:
            self._send(200, self.server.status())
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self):
        if self.path != "/v1/expression" or self.headers.get("Origin") is not None:
            self._send(404, {"error": "not_found"})
            return
        start = time.monotonic()
        try:
            header = self.headers.get(DEADLINE_HEADER)
            remaining = MAX_SECONDS if header is None else (int(header) - time.time_ns() // 1_000_000) / 1000
            deadline = start + min(MAX_SECONDS, remaining)
        except (ValueError, OverflowError):
            self._send(400, {"error": "invalid_deadline"})
            return
        self.server.record("attempts")
        if time.monotonic() >= deadline:
            self.server.record("timeout")
            self._send(504, {"error": "deadline_exceeded"})
            return
        if not self.server.slot.acquire(blocking=False):
            self.server.record("busy")
            self._send(429, {"error": "busy"})
            return
        try:
            self._infer(start, deadline)
        finally:
            self.server.slot.release()

    def _read_payload(self, size, deadline):
        body = bytearray()
        while len(body) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Request body deadline")
            self.connection.settimeout(remaining)
            chunk = self.rfile.read1(size - len(body))
            if not chunk:
                raise ValueError("Incomplete body")
            body.extend(chunk)
        return json.loads(body)

    def _infer(self, start, deadline):
        try:
            size = int(self.headers.get("Content-Length", ""))
            if size > MAX_BODY:
                self._send(413, {"error": "image_too_large"})
                return
            if size < 1 or self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
                raise ValueError("Invalid body")
            payload = self._read_payload(size, deadline)
            if not isinstance(payload, dict) or set(payload) != {"image"} or not isinstance(payload["image"], str):
                raise ValueError("Expected JPEG only")
            binary = base64.b64decode(payload["image"], validate=True)
            with Image.open(io.BytesIO(binary), formats=("JPEG",)) as source:
                if source.width * source.height > 6_000_000:
                    raise ValueError("Image too large")
                image = source.copy()
        except TimeoutError:
            self.server.record("timeout")
            self._send(504, {"error": "deadline_exceeded"})
            return
        except (ValueError, OSError, RecursionError, Image.DecompressionBombError):
            self.server.record("invalid")
            self._send(400, {"error": "invalid_image"})
            return
        if time.monotonic() >= deadline:
            self.server.record("timeout")
            self._send(504, {"error": "deadline_exceeded"})
            return
        try:
            scores = self.server.classifier.scores(image)
        except Exception as exc:
            # A failed CUDA forward can leave queued work. Hold the slot until
            # that work drains, including when the client has disconnected.
            torch = self.server.classifier.torch
            try:
                torch.cuda.synchronize()
                if isinstance(exc, torch.cuda.OutOfMemoryError):
                    self.server.record("oom")
                    torch.cuda.empty_cache()
            except RuntimeError:
                pass
            logging.error("Classifier failed (%s)", type(exc).__name__)
            self.server.record("unavailable")
            self._send(503, {"error": "unavailable"})
            return
        elapsed = time.monotonic() - start
        if time.monotonic() >= deadline:
            self.server.record("timeout")
            self._send(504, {"error": "deadline_exceeded"})
            return
        label = label_for(scores, self.server.metadata["threshold"])
        self.server.record("fresh", elapsed)
        if label == "unknown":
            self.server.record("unknown")
        self._send(200, {"label": label, "model_version": self.server.metadata["model_version"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--port", type=int, default=17865)
    parser.add_argument("--mode", choices=["shadow", "release"], default="shadow")
    parser.add_argument("--audience")
    parser.add_argument("--coexistence", type=Path)
    args = parser.parse_args()
    metadata = verify_bundle(args.bundle)
    if args.mode == "release":
        if args.coexistence is None:
            parser.error("--mode release requires --coexistence and --audience")
        try:
            verify_release(args.bundle, metadata, args.coexistence, args.audience)
        except (OSError, ValueError, KeyError) as exc:
            parser.error(str(exc))
    adapter = args.bundle / "adapter"
    recipe = load_json(adapter / "recipe.json")
    classifier = Classifier(recipe["model"], recipe["revision"], config=recipe, adapter=adapter)
    with InferenceServer(("127.0.0.1", args.port), classifier, metadata, args.mode) as server:
        print(f"{args.mode} {metadata['model_version']} http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
