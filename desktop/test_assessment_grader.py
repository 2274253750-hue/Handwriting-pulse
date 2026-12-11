import base64
import io
import json
import unittest
from unittest.mock import patch

from PIL import Image
import assessment_grader as grader


class AssessmentGraderTests(unittest.TestCase):
    def setUp(self):
        grader.reset()
        self.addCleanup(grader.reset)
        self.case = {"学生": "虚构", "目标": "计算乘积", "指标": ["K3"], "作答": [
            {"编号": "A", "证据": [{"编号": "A-1", "来源": "最终草稿", "内容": "见图片"}]}]}

    def test_one_image_bound_to_evidence_and_validated_report(self):
        stream = io.BytesIO()
        Image.new("RGB", (16, 16), "white").save(stream, "PNG")
        report = {"学生": "虚构", "证据索引": {"A-1": "空白草稿"}, "当次": [
            {"作答": "A", "指标": "K3", "判定": "U", "帮助": "?", "证据": ["A-1"], "理由": "无可辨数字。"}],
            "跨次": [{"指标": "K3", "结论": "不可比较", "比较作答": ["A"], "证据": ["A-1"], "理由": "仅一次。", "后续验证": "无"}],
            "感受自述": [], "复核": []}
        with patch.object(grader, "Codex") as factory:
            client = factory.return_value.__enter__.return_value
            client.account.return_value = {"登录方式": "ChatGPT"}
            client.grade.return_value = (json.dumps(report), {"协商模型": grader.MODEL, "用量": {"totalTokens": 42}})
            actual, receipt, markdown = grader.grade(self.case, {"A-1": base64.b64encode(stream.getvalue()).decode()})
            self.assertEqual(actual, report)
            self.assertEqual(receipt["图片数"], 1)
            self.assertEqual(receipt["评分卡SHA256"], grader.rubric_hash())
            self.assertIn("证据索引", markdown)
            _, inputs, _ = client.grade.call_args.args
            self.assertIn("A-1", inputs[1]["text"])
            self.assertTrue(inputs[2]["url"].startswith("data:image/jpeg;base64,"))

    def test_reject_unknown_attachment_and_stop_before_request(self):
        with patch.object(grader, "Codex") as factory:
            with self.assertRaisesRegex(ValueError, "编号"):
                grader.grade(self.case, {"另一个学生": ""})
            grader.stop_all()
            with self.assertRaisesRegex(grader.BenchError, "关闭"):
                grader.grade(self.case, {})
            factory.assert_not_called()
