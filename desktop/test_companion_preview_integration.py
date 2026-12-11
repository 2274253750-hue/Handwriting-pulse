import base64
import io
import json
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import patch

from PIL import Image, ImageDraw

from face_preview import preview_jpeg
from server import App
from test_face_preview import camera_frame
from test_live_classroom import http_port, request


OPENING = '慢慢来呀，咱们歇口气再写。'
TURNS = [('这道题让我心里有点乱。', '好几件事挤在脑子里，确实容易乱。咱们先只看眼前这一行。'),
         ('我怕做错。', '原来你担心写错呀。纸上随时能改，先试一笔也行。'),
         ('现在想继续写了。', '好呀，我陪着你。你挑个有把握的地方接着写。')]


def note_image():
    image = Image.new('RGB', (240, 96), 'white')
    ImageDraw.Draw(image).text((20, 25), 'x + 1 = 2', fill='black', font_size=26)
    output = io.BytesIO()
    image.save(output, 'JPEG')
    return output.getvalue()


class CompanionPreviewIntegrationTest(unittest.TestCase):
    def json_request(self, port, path, body=None, content_type='application/json'):
        with request(port, path, body, content_type) as response:
            value = json.load(response)
            self.assertEqual(response.status, 200, (path, value))
            return value

    def read_preview(self, stream):
        self.assertEqual(stream.readline(), b'--inkpulse\r\n')
        self.assertEqual(stream.readline(), b'Content-Type: image/jpeg\r\n')
        length = int(stream.readline().split(b':', 1)[1].strip())
        self.assertEqual(stream.readline(), b'\r\n')
        body = stream.read(length)
        self.assertEqual(stream.readline(), b'\r\n')
        return body

    def run_lesson(self, preview, frame, draft):
        assessment = {'state': '可能紧张', 'source': 'model', 'evidence': '正在书写等式。',
                      'selfReport': '', 'noteSummary': 'x + 1 = 2', 'offer': True, 'message': OPENING}
        calls = []
        responses = iter(answer for _, answer in TURNS)

        def model(messages, **options):
            calls.append((deepcopy(messages), options))
            return (json.dumps(assessment, ensure_ascii=False) if 'output_format' in options
                    else next(responses))

        with tempfile.TemporaryDirectory() as directory, ExitStack() as contexts:
            app = App(directory, 0)
            app.live.clock = app.companion.clock = lambda: 100.0
            contexts.callback(app.companion.close)
            contexts.callback(app.live.close)
            web = contexts.enter_context(http_port(app, False))
            device = contexts.enter_context(http_port(app, True))
            contexts.enter_context(patch('family_inference.call_model', side_effect=model))
            annotate = contexts.enter_context(patch('server.preview_jpeg', wraps=preview_jpeg))

            def post(path, body):
                return self.json_request(device, '/api/' + path, body)

            def records():
                return self.json_request(web, '/api/state')['live']['companionRecords']

            room = post('live/start', {'sessionId': 'learner', 'question': '解方程'})['shareId']
            camera = post('live/camera', {'shareId': room, 'active': True})['cameraId']
            share = post('companion/start', {'sessionId': 'learner', 'liveShareId': room})['shareId']
            frame_path = '/api/live/frame?shareId=' + camera
            self.json_request(device, frame_path, frame, 'image/jpeg')
            if preview:
                stream = contexts.enter_context(request(web, '/api/live/camera?shareId=' + camera))
                self.assertNotEqual(self.read_preview(stream), frame)

            tick = {'shareId': share, 'exercise': 1, 'question': '解方程', 'onCanvas': True}
            post('companion/tick', {**tick, 'image': base64.b64encode(draft).decode(), 'draftVersion': 1,
                                     'writing': {'started': True, 'pauseMs': 1000}})
            with app.companion.frames:
                finished = app.companion.frames.wait_for(lambda: not app.companion.share.busy, timeout=3)
            self.assertTrue(finished, '模型观察没有及时完成')
            first = post('companion/tick', tick)['care']
            self.assertIsNotNone(first)
            self.assertEqual(first['text'], OPENING)
            # The first image arriving at the model must be byte-for-byte identical to USB input.
            observation = calls[0][0][-1]
            self.assertEqual([base64.b64decode(value) for value in observation['images']], [frame, draft])
            initial_records = records()
            self.assertEqual(len(initial_records), 1)
            self.assertEqual(initial_records[0]['careId'], first['id'])
            self.assertFalse(initial_records[0]['opened'])

            dialog = {**tick, 'conversationId': 'family-conversation', 'careId': first['id']}
            opened = post('companion/opened', {**dialog, 'opened': True})
            self.assertEqual(records()[0]['opened'], True)
            answers = []
            for index, (text, expected) in enumerate(TURNS):
                response = post('companion/chat', {**dialog, 'messageId': 'm' + str(index), 'text': text})
                self.assertEqual(response['text'], expected)
                answers.append(response)
                messages = calls[-1][0]
                self.assertIn(OPENING, messages[0]['content'])
                self.assertIn(assessment['noteSummary'], messages[0]['content'])
                expected_history = []
                for question, answer in TURNS[:index]:
                    expected_history.extend(({'role': 'user', 'content': question},
                                             {'role': 'assistant', 'content': answer}))
                self.assertEqual(messages[1:-1], expected_history)
                self.assertEqual(messages[-1]['role'], 'user')
                self.assertIn(text, messages[-1]['content'].splitlines()[0])
                if index:
                    self.assertIn(TURNS[index-1][0], messages[-1]['content'])
                self.assertEqual([base64.b64decode(value) for value in messages[-1]['images']], [draft])
            post('companion/opened', {**dialog, 'opened': False})
            post('companion/feedback', {**dialog, 'feedback': 'okay'})
            final_records = records()
            entry = final_records[0]
            self.assertEqual(len(final_records), 1)
            self.assertEqual((entry['text'], entry['family'], entry['feedback'], entry['opened']),
                             (first['text'], opened['family'], 'okay', True))
            post('companion/stop', {'shareId': share})
            self.assertEqual(records(), final_records)
            self.json_request(device, frame_path, frame, 'image/jpeg')
            if preview:
                self.assertEqual(self.read_preview(stream), frame)
            self.assertEqual(annotate.call_count, int(preview))
            post('live/stop', {'shareId': room})
            self.assertEqual(records(), [])
            self.assertEqual(app.companion.records(room)['records'], [])
            self.assertEqual(len(calls), 4)

            # Actual message IDs and cross-record links were checked within each session.
            card = {key: first[key] for key in ('text', 'family', 'familyId')}
            record = {key: value for key, value in entry.items() if key not in ('at', 'careId', 'id')}
            return card, opened, answers, record, calls

    def test_preview_is_independent_of_the_complete_companion_session(self):
        frame = camera_frame(positions=[(80, 70)])
        draft = note_image()
        without_preview = self.run_lesson(False, frame, draft)
        with_preview = self.run_lesson(True, frame, draft)
        self.assertEqual(without_preview, with_preview)


if __name__ == '__main__':
    unittest.main()
