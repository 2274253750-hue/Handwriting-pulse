"""Local single-face boxes on the teacher's display copy of a camera frame."""

import io
import threading
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


YUNET = Path(__file__).resolve().parent / 'vendor' / 'yunet' / 'face_detection_yunet_2023mar.onnx'
MULTIPLE = '多人入镜，请保持单人入镜'
UNAVAILABLE = '人脸定位暂不可用'
_worker = threading.local()


def _image(jpeg):
    with Image.open(io.BytesIO(jpeg), formats=('JPEG',)) as image:
        if image.width * image.height > 4096 * 3072:
            raise ValueError('画面尺寸过大')
        return image.convert('RGB')


def _boxes(image):
    import cv2
    import numpy as np

    # Each preview stream or observer owns its detector. setInputSize mutates it.
    detector = getattr(_worker, 'detector', None)
    scale = min(1, 480 / max(image.size))
    width, height = (max(1, round(edge * scale)) for edge in image.size)
    reduced = image if image.size == (width, height) else image.resize((width, height), Image.Resampling.BILINEAR)
    try:
        if detector is None:
            detector = cv2.FaceDetectorYN.create('onnx', YUNET.read_bytes(), b'', (320, 320), 0.85, 0.3, 500)
            _worker.detector = detector
        detector.setInputSize(reduced.size)
        _, faces = detector.detect(cv2.cvtColor(np.asarray(reduced), cv2.COLOR_RGB2BGR))
    except cv2.error as exc:
        raise RuntimeError('无法定位画面中的脸部') from exc
    if faces is None:
        return []
    sx, sy = image.width / width, image.height / height
    boxes = []
    for x, y, w, h in faces[:, :4]:
        left, top = max(0, round(x * sx)), max(0, round(y * sy))
        right, bottom = min(image.width - 1, round((x+w) * sx)), min(image.height - 1, round((y+h) * sy))
        if left < right and top < bottom:
            boxes.append((left, top, right, bottom))
    return boxes


@lru_cache(maxsize=6)
def _banner_font(size):
    for filename in ('msyh.ttc', 'simsun.ttc', 'NotoSansCJK-Regular.ttc'):
        try:
            return ImageFont.truetype(filename, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _banner(draw, size, text):
    font = _banner_font(max(12, min(24, size[0] // 27)))
    bounds = draw.textbbox((12, 9), text, font=font, anchor='lt')
    draw.rectangle((5, 4, bounds[2] + 7, bounds[3] + 6), fill='#173832')
    draw.text((12, 9), text, font=font, fill='white', anchor='lt')


def preview_jpeg(jpeg):
    try:
        image = _image(jpeg)
    except (OSError, ValueError, Image.DecompressionBombError):
        return jpeg
    try:
        boxes = _boxes(image)
    except (ImportError, OSError, ValueError, RuntimeError):
        boxes = None
    if boxes == []:
        return jpeg
    draw = ImageDraw.Draw(image)
    if boxes is not None and len(boxes) == 1:
        width = max(2, min(5, round(min(image.size) / 135)))
        draw.rectangle(boxes[0], outline='#124339', width=width + 1)
        draw.rectangle(boxes[0], outline='#68f0c0', width=width)
    else:
        _banner(draw, image.size, UNAVAILABLE if boxes is None else MULTIPLE)
    output = io.BytesIO()
    image.save(output, format='JPEG', quality=85)
    return output.getvalue()
