"""Protocol and concurrency checks without loading model weights."""

import base64
import http.client
import io
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from .benchmark import coexistence_gate, summarize
from .bundle import package, verify_bundle, verify_release
from .experiment import artifact_sha256
from .model import LABELS, json_write
from .service import DEADLINE_HEADER, InferenceServer, MODE_HEADER


class ControlledClassifier:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()

    def scores(self, image):
        self.started.set()
        self.release.wait(3)
        return dict(zip(LABELS, (.60, .10, .10, .10, .10)))


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.model = ControlledClassifier()
        self.server = InferenceServer(("127.0.0.1", 0), self.model, {
            "model_version": "test-v1", "candidate_sha256": "test", "threshold": .65,
        }, "shadow")
        self.loop = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.loop.start()
        image = io.BytesIO()
        Image.new("RGB", (32, 32)).save(image, "JPEG")
        self.payload = {"image": base64.b64encode(image.getvalue()).decode()}

    def tearDown(self):
        self.model.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.loop.join()

    def send(self, payload=None, deadline=None):
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            client.request("POST", "/v1/expression", json.dumps(payload if payload is not None else self.payload),
                           {"Content-Type": "application/json", DEADLINE_HEADER: str(deadline or self.now() + 2000)})
            with client.getresponse() as response:
                return response.status, json.loads(response.read()), response.getheader(MODE_HEADER)
        finally:
            client.close()

    @staticmethod
    def now():
        return time.time_ns() // 1_000_000

    def test_invalid_extra_field_and_expired_deadline_never_infer(self):
        self.assertEqual(400, self.send({**self.payload, "student": "unused"})[0])
        self.assertEqual(504, self.send(deadline=self.now() - 100)[0])
        self.assertFalse(self.model.started.is_set())

    def test_holds_single_slot_until_expired_forward_finishes(self):
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.send, deadline=self.now() + 350)
            self.assertTrue(self.model.started.wait(2))
            self.assertEqual(429, self.send()[0])
            time.sleep(.4)
            self.assertEqual(429, self.send()[0])
            self.model.release.set()
            self.assertEqual(504, first.result()[0])
        self.assertEqual((200, {"label": "unknown", "model_version": "test-v1"}, "shadow"), self.send())
        self.assertEqual(1, self.server.status()["counts"]["unknown"])


class DeploymentTests(unittest.TestCase):
    def test_frozen_bundle_detects_changes_and_requires_real_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run = root / "run"
            source = run / "adapters" / "winner"
            source.mkdir(parents=True)
            json_write(source / "recipe.json", {})
            json_write(run / "frozen.json", {"winners": {"C": {
                "adapter": "adapters/winner", "artifact_sha256": artifact_sha256(source),
                "model_version": "fixture", "threshold": .75,
            }}})
            candidate = root / "candidate"
            metadata = package(run, "C", candidate)
            self.assertEqual(metadata, verify_bundle(candidate))
            with self.assertRaisesRegex(ValueError, "sealed real-tablet evaluation"):
                verify_release(candidate, metadata, root / "coexistence.json", "student")
            json_write(candidate / "adapter" / "recipe.json", {"changed": True})
            with self.assertRaises(ValueError):
                verify_bundle(candidate)

    def test_coexistence_requires_measurements_for_each_original_task(self):
        hot = summarize([{"outcome": "success", "seconds": .4}] * 9)
        task_sets = {"teaching_ocr": ("teaching", "ocr"), "companion": ("companion",)}
        task_metrics = {case: {task: hot for task in tasks} for case, tasks in task_sets.items()}
        report = {"schema": 1, "rounds": 3, "oom_events": 0, "restart_outputs_match": True,
                  "offline_outputs_match": True, "gpu_peak_mib": 5900, "baseline": task_metrics,
                  "rollback": {"service_stopped": True, "foreground": {"teaching": True, "ocr": True,
                                                                        "companion": True}},
                  "scenarios": {"standalone": {"classification": hot}}}
        for case, tasks in task_sets.items():
            report["scenarios"][case] = {"classification": hot, "foreground": task_metrics[case].copy(),
                                         "classification_by_foreground": task_metrics[case].copy(),
                                         "foreground_overlap": dict.fromkeys(tasks, 9)}
        self.assertTrue(coexistence_gate(report))
        del report["scenarios"]["teaching_ocr"]["foreground"]["ocr"]
        self.assertFalse(coexistence_gate(report))


if __name__ == "__main__":
    unittest.main()
