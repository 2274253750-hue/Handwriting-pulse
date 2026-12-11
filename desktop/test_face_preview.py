import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import face_preview
from companion import Companion
from server import Handler


# Public-domain NASA astronaut image, cropped from skimage.data.astronaut().
# https://scikit-image.org/docs/stable/api/skimage.data.html#skimage.data.astronaut
PORTRAIT = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'astronaut-face.jpg'


def camera_frame(size=(640, 480), positions=()):
    image = Image.new('RGB', size, '#9fa6ad')
    with Image.open(PORTRAIT) as portrait:
        for point in positions:
            image.paste(portrait, point)
    out = io.BytesIO()
    image.save(out, format='JPEG', quality=80)
    return out.getvalue()


class FacePreviewTest(unittest.TestCase):
    def test_real_detector_enters_moves_and_leaves_in_both_orientations(self):
        for size in ((640, 480), (480, 640)):
            for x in (None, 0, 160, 295, None):
                with self.subTest(size=size, x=x):
                    raw = camera_frame(size, [] if x is None else [(x, 70)])
                    output = face_preview.preview_jpeg(raw)
                    if x is None:
                        self.assertEqual(output, raw)
                        continue
                    with Image.open(io.BytesIO(output)) as image:
                        self.assertEqual(image.size, size)
                        # Look for the rendered mint outline on the actual output frame.
                        colors = image.crop((x + 18, 83, x + 130, 213)).convert('RGB')
                        mask = [g > 170 and g-r > 65 and g-b > 10 for r, g, b in colors.get_flattened_data()]
                        self.assertGreater(sum(mask), 400)

    def test_two_faces_show_chinese_notice_then_clear(self):
        raw = camera_frame(positions=[(0, 70), (270, 70)])
        with patch('face_preview._banner', wraps=face_preview._banner) as banner:
            self.assertNotEqual(face_preview.preview_jpeg(raw), raw)
            self.assertEqual(banner.call_args.args[-1], face_preview.MULTIPLE)
        blank = camera_frame()
        self.assertIs(face_preview.preview_jpeg(blank), blank)

    def test_invalid_bytes_do_not_break_preview(self):
        self.assertEqual(face_preview.preview_jpeg(b'broken'), b'broken')


class PreviewConsentTest(unittest.TestCase):
    def setUp(self):
        family = Mock()
        family.selected.return_value = {'id': 'demo', 'name': '家人'}
        self.care = Companion(family)
        self.addCleanup(self.care.close)
        self.raw = camera_frame(positions=[(0, 70)])

    def render(self, camera, annotate):
        handler = Mock()
        handler.server.app = SimpleNamespace(companion=self.care)
        handler.wfile = io.BytesIO()
        source = Mock()
        source.next_frame.side_effect = lambda identity, previous: (1, self.raw) if previous == -1 else None
        with patch('server.preview_jpeg', side_effect=annotate):
            Handler.stream_camera(handler, source, camera)
        header, payload = handler.wfile.getvalue().split(b'\r\n\r\n', 1)
        length = int(header.split(b'Content-Length: ')[1])
        return payload[:length]

    def test_consent_is_bound_to_camera_and_legacy_share(self):
        camera = 'camera-one'
        self.assertEqual(self.render(camera, self.fail), self.raw)
        share = self.care.start('student', live_camera_id=camera)['shareId']
        self.assertEqual(self.render('other-camera', self.fail), self.raw)
        self.assertNotEqual(self.render(camera, face_preview.preview_jpeg), self.raw)
        self.care.stop(share)
        self.assertEqual(self.render(camera, self.fail), self.raw)
        legacy = self.care.start('student')['shareId']
        self.assertNotEqual(self.render(legacy, face_preview.preview_jpeg), self.raw)

    def test_stop_and_reopen_while_detecting_discards_old_box(self):
        camera = 'camera-one'
        share = self.care.start('student', live_camera_id=camera)['shareId']

        def restart_during_inference(_):
            self.care.stop(share)
            self.care.start('student', live_camera_id=camera)
            return b'stale box'

        self.assertEqual(self.render(camera, restart_during_inference), self.raw)


if __name__ == '__main__':
    unittest.main()
