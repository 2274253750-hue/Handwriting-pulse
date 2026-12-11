"""Astra adapter for immutable classroom assessment cases. No inference at import time."""

import base64
import hashlib
import io
import json
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageOps
from learning_bench.astra import BenchError, Codex, MODEL
from learning_bench.judging import validate_case, validate_report
from learning_bench.reporting import render_markdown, report_schema


RUBRIC = Path(__file__).resolve().parent / "learning_bench/评分卡.txt"
_lock = threading.Lock()
_active = set()
_stopped = False


def rubric_hash():
    return hashlib.sha256(RUBRIC.read_bytes()).hexdigest()


def reset():
    global _stopped
    with _lock:
        _stopped = False


def stop_all():
    global _stopped
    with _lock:
        _stopped = True
        for event in _active:
            event.set()


def _image_url(encoded):
    # Only classroom images named in the preview enter the model input. Reencode
    # pixels so metadata and local paths cannot accompany a student artifact.
    try:
        binary = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(binary), formats=("JPEG", "PNG")) as source:
            if source.width * source.height > 16_000_000:
                raise ValueError("作答图片超过 1600 万像素。")
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            stream = io.BytesIO()
            image.save(stream, "JPEG", quality=90)
        return "data:image/jpeg;base64," + base64.b64encode(stream.getvalue()).decode("ascii")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("评测证据中的图片无法读取。") from exc


def grade(case, images):
    cancel = threading.Event()
    with _lock:
        if _stopped:
            raise BenchError("教师端正在关闭，本次评判中断。")
        _active.add(cancel)
    try:
        validate_case(case)
        evidence = {e["编号"] for a in case["作答"] for e in a["证据"]}
        if set(images) - evidence:
            raise ValueError("图片与作答证据编号不一致。")
        inputs = [{"type": "text", "text": "【待评材料】\n" + json.dumps(case, ensure_ascii=False) +
                   "\n【材料结束】\n请仅按评分卡判断。比较作答必须引用真实编号，复核用简短文本。"}]
        for evidence_id, image in images.items():
            inputs.extend([{"type": "text", "text": f"下一张图片对应作答证据 {evidence_id}。"},
                           {"type": "image", "url": _image_url(image)}])
        with tempfile.TemporaryDirectory(prefix="inkpulse-grade-") as work, Codex(work, cancelled=cancel) as codex:
            account = codex.account()
            raw, receipt = codex.grade(RUBRIC.read_text(encoding="utf-8-sig"), inputs, report_schema(case))
        report = json.loads(raw)
        validate_report(case, report)
        receipt = {**account, **receipt, "请求模型": MODEL, "评分卡SHA256": rubric_hash(),
                   "作答数": len(case["作答"]), "图片数": len(images), "结果校验": "通过"}
        return report, receipt, render_markdown(report, receipt)
    finally:
        with _lock:
            _active.discard(cancel)
