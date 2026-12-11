import base64
import io
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from PIL import Image

from assessment import Assessment
from profiles import InputError
from test_live_classroom import http_port, request


class Grader:
    def __init__(self):
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.fail = False

    def rubric_hash(self):
        return "mock-rubric-v1"

    def grade(self, case, images):
        self.calls += 1
        self.started.set()
        if not self.release.wait(4):
            raise RuntimeError("测试未释放评分器")
        if self.fail:
            raise RuntimeError("模拟账号不可用")
        return {"学生": case["学生"]}, {"协商模型": "测试替身"}, "模拟报告"

    def stop_all(self):
        self.release.set()


def eventually(check):
    until = time.monotonic() + 3
    while time.monotonic() < until:
        if result := check():
            return result
        time.sleep(.01)
    raise AssertionError("任务未在限定时间内到达预期状态")


class AssessmentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.fake = Grader()
        self.a = Assessment(self.directory, self.fake)
        self.addCleanup(self.a.close)
        self.student = self.a.create_profile("students", {"name": "学生甲"})["id"]
        self.goal = self.a.create_profile("goals", {"name": "比较基数"})["id"]
        self.labels = {"goalId": self.goal, "criteria": "列出两个基数", "metrics": ["K1", "M2", "R2"],
                       "phase": "前测", "unseen": True, "comparable": None}
        self.task = self.a.task({**self.labels, "studentId": self.student, "question": "两种折扣可以合并吗？", "mode": "assisted"})
        self.site = self.a.inbox()["siteId"]
        memory = io.BytesIO()
        Image.new("RGB", (5, 5), "red").save(memory, "JPEG")
        self.photo = base64.b64encode(memory.getvalue()).decode()

    def packet(self, aid="a", **changes):
        return {"attemptId": aid, "siteId": self.site, "studentId": self.student, "taskId": self.task["id"],
                "mode": "assisted", "question": "两种折扣可以合并吗？", "startedAt": 1000, "submittedAt": 2000,
                "method": "", "reflection": "", "helpComplete": True, "finalImage": "", "events": [], **changes}

    def test_submission_identity_membership_replay_and_immutable_receipt(self):
        body = self.packet(question="修正错字后的同一题")
        with ThreadPoolExecutor(max_workers=5) as pool:
            receipts = list(pool.map(self.a.submit, [body] * 6))
        self.assertTrue(all(r == {"attemptId": "a", "status": "received"} for r in receipts))
        self.assertEqual(len(self.a.state()["attempts"]), 1)
        self.assertEqual(self.a.inbox()["tasks"], [])
        self.assertEqual(self.a.state()["attempts"][0]["taskId"], self.task["id"])
        with self.assertRaises(InputError):
            self.a.submit({**body, "question": "变更已签收的作答"})
        other = self.a.create_profile("students", {"name": "学生乙"})["id"]
        self.a.select({"studentId": other})
        for wrong in (self.packet("b", siteId="wrong"), self.packet("b", studentId="unknown"),
                      self.packet("b", studentId=other)):
            with self.subTest(wrong=wrong), self.assertRaises(InputError):
                self.a.submit(wrong)
        self.a.submit(self.packet("sealed", taskId=None))
        old = next(r for r in self.a.state()["attempts"] if r["id"] == "sealed")
        self.assertEqual(old["studentId"], self.student)
        self.assertEqual(self.a.submit(body), receipts[0])
        self.a.select({"studentId": self.student})
        self.assertEqual(self.a.submit(body), receipts[0])

    def test_independent_attempt_missing_evidence_and_classification(self):
        self.a.submit(self.packet(taskId=None, question="", questionImage=self.photo, mode="independent", helpComplete=False))
        with self.assertRaises(InputError):
            self.a.preview({"attemptIds": ["a"]})
        self.a.classify({**self.labels, "attemptId": "a"})
        result = self.a.preview({"attemptIds": ["a"]})
        row = result["case"]["作答"][0]
        self.assertIn("未知", row["帮助条件"])
        self.assertEqual(row["与同目标任务等值"], "未知")
        self.assertEqual(row["是否未见新题"], "是")
        self.assertEqual(row["证据"][0]["来源"], "题目原图")
        self.assertEqual(result["images"][row["证据"][0]["编号"]], self.photo)
        other_goal = self.a.create_profile("goals", {"name": "另一个目标"})["id"]
        self.a.submit(self.packet("b"))
        self.a.classify({**self.labels, "attemptId": "b", "goalId": other_goal})
        with self.assertRaisesRegex(InputError, "同一"):
            self.a.preview({"attemptIds": ["a", "b"]})

    def test_actual_order_images_and_allowlisted_sources(self):
        packet = self.packet(events=[{"seq": 1, "kind": "hint", "source": "本地提示 · 展示前草稿",
                                      "text": "先看基数", "image": self.photo},
                                     {"seq": 2, "kind": "question", "source": "学生", "text": "基数是什么？"}],
                             finalImage=self.photo, method="用240元打八折", reflection="仍不确定",
                             familyChat="不应保存的家庭聊天", cameraFrame="不应保存的前摄")
        self.a.submit(packet)
        result = self.a.preview({"attemptIds": ["a"]})
        refs = result["case"]["作答"][0]["证据"]
        self.assertEqual([i["编号"] for i in refs], ["a-E1-IMG", "a-E1", "a-E2", "a-FINAL", "a-METHOD", "a-REFLECT"])
        self.assertEqual(result["images"], {"a-E1-IMG": self.photo, "a-FINAL": self.photo})
        self.assertNotIn("家庭聊天", json.dumps(result, ensure_ascii=False))
        with self.a.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assets").fetchone()[0], 1)
            self.assertNotIn("不应保存", db.execute("SELECT data FROM attempts").fetchone()[0])
        self.assertTrue(self.a.submit(self.packet("a2", events=[], mode="independent", taskId=None)))
        self.a.classify({**self.labels, "attemptId": "a2"})
        independent = self.a.preview({"attemptIds": ["a2"]})["case"]["作答"][0]
        self.assertEqual(independent["证据"], [])
        self.assertIn("独立测验", independent["帮助条件"])

    def test_reject_invalid_images_without_partial_inserts(self):
        with self.assertRaises(InputError):
            self.a.submit(self.packet(finalImage=self.photo, events=[
                {"seq": 1, "kind": "hint", "text": "提示", "image": "AA=="}]))
        with self.a.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assets").fetchone()[0], 0)
        self.assertEqual(self.a.state()["attempts"], [])

    def test_preview_fingerprint_duplicate_grades_snapshot_and_forced_retry(self):
        self.a.submit(self.packet())
        params = {"attemptIds": ["a"]}
        preview = self.a.preview(params)
        self.a.classify({**self.labels, "attemptId": "a", "phase": "即时后测"})
        with self.assertRaisesRegex(InputError, "重新预览"):
            self.a.grade({**params, "fingerprint": preview["fingerprint"]})
        with self.assertRaisesRegex(InputError, "重新预览"):
            self.a.grade(params)
        params["fingerprint"] = self.a.preview(params)["fingerprint"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs = list(pool.map(self.a.grade, [params] * 8))
        self.assertEqual(len({j["id"] for j in jobs}), 1)
        job = jobs[0]["id"]
        self.assertTrue(self.fake.started.wait(1))
        self.assertEqual(self.a.grade({**params, "force": True})["id"], job)
        self.fake.fail = True
        self.fake.release.set()
        eventually(lambda: self.a.report(job)["status"] == "failed")
        self.assertEqual(self.a.grade(params)["id"], job)
        self.fake.fail = False
        new_id = self.a.grade({**params, "force": True})["id"]
        eventually(lambda: self.a.report(new_id)["status"] == "completed")
        self.assertEqual(self.a.grade(params)["id"], new_id)
        self.assertEqual(self.fake.calls, 2)
        self.fake.fail = True
        failed_again = self.a.grade({**params, "force": True})["id"]
        eventually(lambda: self.a.report(failed_again)["status"] == "failed")
        self.assertEqual(self.a.grade(params)["id"], new_id)
        self.a.classify({**self.labels, "attemptId": "a", "phase": "延时测验"})
        self.assertEqual(self.a.report(new_id)["case"]["作答"][0]["阶段"], "即时后测")
        self.assertEqual(self.a.report(new_id)["markdown"], "模拟报告")
        reloaded = Assessment(self.directory, Grader())
        self.assertEqual(reloaded.report(new_id)["status"], "completed")
        self.assertEqual(reloaded.inbox()["siteId"], self.site)

    def test_shutdown_and_crash_do_not_resubmit_or_overwrite_reports(self):
        self.a.submit(self.packet())
        params = {"attemptIds": ["a"]}
        params["fingerprint"] = self.a.preview(params)["fingerprint"]
        job = self.a.grade(params)["id"]
        self.assertTrue(self.fake.started.wait(1))
        self.a.close()
        self.assertEqual(self.a.report(job)["status"], "interrupted")
        with self.a.connection() as db:
            db.execute("UPDATE jobs SET status='queued' WHERE id=?", (job,))
        fresh = Assessment(self.directory, Grader())
        self.assertEqual(fresh.report(job)["status"], "interrupted")
        self.assertEqual(fresh.grade(params)["id"], job)
        self.assertEqual(fresh.grader.calls, 0)

    def test_http_ports_and_full_submission_to_teacher_preview(self):
        app = SimpleNamespace(assessment=self.a)
        with http_port(app, True) as tablet, http_port(app, False) as web:
            for port, route, body in ((tablet, "state", None), (tablet, "grade", {"attemptIds": []}),
                                       (tablet, "report?id=a", None), (web, "submit", self.packet()), (web, "inbox", None)):
                with request(port, "/api/assessment/" + route, body) as http:
                    self.assertEqual(http.status, 404)
            with request(tablet, "/api/assessment/inbox") as http:
                self.assertEqual(json.load(http)["student"]["name"], "学生甲")
            with request(tablet, "/api/assessment/submit", self.packet(finalImage=self.photo)) as http:
                self.assertEqual(json.load(http)["status"], "received")
            with request(web, "/api/assessment/preview", {"attemptIds": ["a"]}) as http:
                preview = json.load(http)
                self.assertEqual(preview["images"]["a-FINAL"], self.photo)
            with request(web, "/api/assessment/grade", {"attemptIds": ["a"], "fingerprint": preview["fingerprint"]}) as http:
                self.assertEqual(http.status, 202)
                job = json.load(http)["id"]
            self.fake.release.set()
            eventually(lambda: self.a.report(job)["status"] == "completed")
            with request(web, "/api/assessment/report?id=" + job) as http:
                self.assertEqual(json.load(http)["report"]["学生"], "学生甲")


if __name__ == "__main__":
    unittest.main()
