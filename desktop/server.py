"""笔迹脉搏教师端。网页管理和平板课堂消息分别使用两个回环端口。"""

import argparse
import json
import logging
import mimetypes
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from assessment import Assessment, SUBMISSION_BYTES
from classroom import Classroom
from companion import Companion
from connections import Connections
from dialogue import ChatRoom, ModelUnavailable
from expression_service import ExpressionObserver
from face_preview import preview_jpeg
from live_classroom import LiveClassroom
from profiles import InputError, ProfileStore, preview
from question_ocr import MAX_IMAGE_BASE64, QuestionRecognitionUnavailable, recognize_question


WEB = Path(__file__).resolve().parent / "web"
EXPRESSION_CANDIDATE = WEB.parent.joinpath("expression-candidate.txt").is_file()
WEB_PORT = 17863
DEVICE_PORT = 17864
# Base64 for two 3 MiB images plus question text, conversation text and JSON framing.
QUESTION_AND_DRAFT_BODY = 2 * MAX_IMAGE_BASE64 + 384 * 1024


def data_directory():
    profile = "教师端-表情实验" if EXPRESSION_CANDIDATE else "教师端"
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "笔迹脉搏" / profile
    return Path(os.environ.get("INKPULSE_DATA_DIR") or base)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # 普通请求不落盘，避免会话及事件编号出现在访问记录中。
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def send(self, code, body, mime="application/json; charset=utf-8"):
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.dispatch("POST")

    def do_GET(self):
        self.dispatch("GET")

    def dispatch(self, method):
        try:
            self.handle_route(method)
        except InputError as exc:
            self.send(400, {"error": str(exc)})
        except (ModelUnavailable, QuestionRecognitionUnavailable) as exc:
            self.send(503, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            logging.error("请求未完成（%s）", type(exc).__name__)
            self.send(500, {"error": "操作暂未完成。请检查本机模型和存储空间后重试。"})

    def handle_route(self, method):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host", "").lower() not in hosts or (
                origin and origin.lower() not in {"http://" + host for host in hosts}):
            return self.send(403, {"error": "请通过本机教师端或 USB 平板访问。"})

        url = urlsplit(self.path)
        path = url.path
        app = self.server.app
        if method == "GET" and path == "/api/health":
            return self.send(200, {"ok": True, "service": "inkpulse-device" if self.server.device else "inkpulse-teacher"})
        if path.startswith("/api/live/"):
            return self.handle_live(method, url, app.live)
        if path.startswith("/api/assessment/"):
            return self.handle_assessment(method, url, app.assessment)
        if self.server.device:
            if method == "POST" and path == "/api/questions/recognize":
                return self.send(200, recognize_question(self.read_body(MAX_IMAGE_BASE64 + 4096)))
            if method == "GET" and path == "/api/teachers":
                return self.send(200, {"selectedId": app.profiles.selected()["id"],
                    "teachers": [{"id": p["id"], "name": p["name"], "example": p["example"]} for p in app.profiles.all()]})
            if method == "POST" and path == "/api/hints":
                return self.send(200, app.classroom.request(self.read_body(QUESTION_AND_DRAFT_BODY)))
            if method == "POST" and path == "/api/chat":
                return self.send(200, app.chats.request(self.read_body(QUESTION_AND_DRAFT_BODY)))
            if method == "POST" and path == "/api/companion/start":
                body = self.read_body(4096)
                if "liveShareId" in body:
                    return self.send(200, app.live.start_care(body.get("sessionId"), body.get("liveShareId")))
                return self.send(200, app.companion.start(body.get("sessionId")))
            if method == "POST" and path == "/api/companion/stop":
                app.companion.stop(self.read_body(4096).get("shareId"))
                return self.send(200, {"ok": True})
            if method == "POST" and path == "/api/companion/frame":
                return self.receive_camera(app.companion, url)
            if method == "POST" and path == "/api/companion/tick":
                return self.send(200, app.companion.tick(self.read_body(5 * 1024 * 1024)))
            if method == "POST" and path == "/api/companion/opened":
                return self.send(200, app.companion.opened(self.read_body(128 * 1024)))
            if method == "POST" and path == "/api/companion/feedback":
                return self.send(200, app.companion.feedback(self.read_body(4096)))
            if method == "POST" and path == "/api/companion/chat":
                return self.send(200, app.companion.chat(self.read_body(64 * 1024)))
        elif method == "GET":
            if path == "/api/state":
                return self.send(200, {**app.connections.status, "profiles": app.profiles.all(),
                                       "teacher": app.profiles.selected(), "events": app.classroom.feed(),
                                       "chats": app.chats.feed(), "families": app.families.all(),
                                       "companion": app.companion.public(), "live": app.live.public(include_records=True),
                                       "expression": app.expression.public()})
            if path == "/api/expression/stats":
                return self.send(200, app.expression.stats())
            if path == "/api/companion/live":
                return self.stream_camera(app.companion, parse_qs(url.query).get("shareId", [""])[0])
            if path == "/api/companion/draft":
                data, mime = app.companion.draft(parse_qs(url.query).get("shareId", [""])[0])
                if data:
                    return self.send(200, data, mime)
            if path == "/api/image":
                params = parse_qs(url.query)
                data, mime = app.classroom.image(params.get("sessionId", [""])[0], params.get("eventId", [""])[0])
                if data:
                    return self.send(200, data, mime)
            elif not path.startswith("/api/"):
                local = (WEB / unquote(path).lstrip("/")).resolve()
                if local == WEB:
                    local = WEB / "index.html"
                if local.is_relative_to(WEB) and local.is_file():
                    mime = mimetypes.guess_type(local)[0] or "application/octet-stream"
                    if mime.startswith("text/") or local.suffix == ".js":
                        mime += "; charset=utf-8"
                    return self.send(200, local.read_bytes(), mime)
        elif method == "POST":
            body = self.read_body(100 * 1024)
            if path == "/api/check":
                return self.send(200, app.connections.check())
            if path in ("/api/profiles/preview", "/api/families/preview"):
                try:
                    draft = preview(body.get("name"), body.get("materials"), family=path.startswith("/api/families/"))
                except InputError:
                    raise
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    logging.warning("画像生成未完成（%s）", type(exc).__name__)
                    return self.send(503, {"error": "画像生成暂未完成。请检查 Ollama 是否运行，补充典型原话后重试。"})
                return self.send(200, draft)
            if path == "/api/profiles/save":
                return self.send(200, {"profile": app.profiles.save(body)})
            if path == "/api/profiles/select":
                return self.send(200, {"teacher": app.profiles.select(body.get("id"))})
            if path == "/api/families/save":
                return self.send(200, {"profile": app.families.save(body)})
            if path == "/api/families/select":
                return self.send(200, {"teacher": app.families.select(body.get("id"))})
        self.send(404, {"error": "没有找到这项内容。"})

    def handle_assessment(self, method, url, assessment):
        action = url.path.removeprefix("/api/assessment/")
        if self.server.device:
            if method == "GET" and action == "inbox":
                return self.send(200, assessment.inbox())
            if method == "POST" and action == "submit":
                return self.send(200, assessment.submit(self.read_body(SUBMISSION_BYTES)))
        elif method == "GET":
            if action == "state":
                return self.send(200, assessment.state())
            if action == "report":
                return self.send(200, assessment.report(parse_qs(url.query).get("id", [""])[0]))
        elif method == "POST":
            if action in ("student", "goal"):
                table = "students" if action == "student" else "goals"
                return self.send(200, assessment.create_profile(table, self.read_body(4096)))
            actions = {"select": assessment.select, "task": assessment.task, "classify": assessment.classify,
                       "preview": assessment.preview, "grade": assessment.grade}
            if action in actions:
                return self.send(202 if action == "grade" else 200, actions[action](self.read_body(192 * 1024)))
        return self.send(404, {"error": "该端口不提供此学习评测操作。"})

    def handle_live(self, method, url, live):
        path = url.path
        if self.server.device and method == "POST":
            if path == "/api/live/start":
                return self.send(200, live.start(self.read_body(100 * 1024)))
            if path == "/api/live/ink":
                # A full recovery snapshot can contain 160,000 pairs of fractional coordinates.
                return self.send(200, live.ink(self.read_body(16 * 1024 * 1024)))
            if path == "/api/live/camera":
                return self.send(200, live.set_camera(self.read_body(4096)))
            if path == "/api/live/frame":
                return self.receive_camera(live, url)
            if path == "/api/live/stop":
                live.stop(self.read_body(4096).get("shareId"))
                return self.send(200, {"ok": True})
        if not self.server.device and method == "GET":
            if path == "/api/live/question-image":
                query = parse_qs(url.query)
                photo = live.question_photo(query.get("shareId", [""])[0], query.get("v", [""])[0])
                return self.send(200, photo, "image/jpeg") if photo else self.send(404, {"error": "当前题图已更新或课堂已结束。"})
            if path == "/api/live/events":
                return self.stream_events(live)
            if path == "/api/live/camera":
                return self.stream_camera(live, parse_qs(url.query).get("shareId", [""])[0])
        return self.send(404, {"error": "没有找到这项内容。"})

    def receive_camera(self, source, url):
        if self.headers.get_content_type() != "image/jpeg":
            raise InputError("请选择前摄 JPEG 画面。")
        frame = self.read_bytes(1024 * 1024)
        stamp = self.headers.get("X-Captured-At", "")
        captured_at = int(stamp) if stamp.isascii() and stamp.isdigit() and len(stamp) <= 15 else 0
        source.put_frame(parse_qs(url.query).get("shareId", [""])[0], frame, captured_at)
        return self.send(200, {"ok": True})

    def stream_events(self, live):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Connection", "close")
        self.end_headers()
        previous = None
        try:
            self.wfile.write(b"retry: 1000\n\n")
            while (item := live.next_event(previous)) is not None:
                previous, body = item
                if body:
                    self.wfile.write(f"id: {previous}\nevent: live\ndata: ".encode() + body + b"\n\n")
                else:
                    self.wfile.write(b": heartbeat\n\n")
                self.wfile.flush()
        except OSError:
            pass

    def stream_camera(self, companion, identity):
        current = companion.next_frame(identity, -1)
        if not current:
            return self.send(404, {"error": "当前没有共享画面。"})
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=inkpulse")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        try:
            while current:
                seq, frame = current
                care = self.server.app.companion
                consent = care.preview_session(identity)
                if consent:
                    # Annotate this display copy outside all class/camera locks. Discard
                    # it if the observing session ended or restarted during detection.
                    annotated = preview_jpeg(frame)
                    if consent == care.preview_session(identity):
                        frame = annotated
                    else:
                        current = companion.next_frame(identity, -1)
                        if not current:
                            break
                        seq, frame = current
                self.wfile.write(f"--inkpulse\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n".encode())
                self.wfile.write(frame)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
                current = companion.next_frame(identity, seq)
            self.wfile.write(b"--inkpulse--\r\n")
        except OSError:
            pass

    def read_bytes(self, maximum):
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 1 <= length <= maximum:
                raise ValueError
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError
            return data
        except (ValueError, OSError):
            raise InputError("收到的内容不完整或过大，请重试。") from None

    def read_body(self, maximum):
        if self.headers.get_content_type() != "application/json":
            raise InputError("请使用应用提供的表单提交。")
        try:
            data = json.loads(self.read_bytes(maximum).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, OSError):
            raise InputError("收到的内容不完整或过大，请重试。") from None


class App:
    def __init__(self, directory, port):
        self.profiles = ProfileStore(directory)
        self.families = ProfileStore(Path(directory) / "家人", family=True)
        self.chats = ChatRoom(self.profiles)
        self.companion = Companion(self.families)
        self.live = LiveClassroom(self.companion)
        self.classroom = Classroom(self.profiles)
        self.connections = Connections(port)
        self.expression = ExpressionObserver(directory, self.live, self.connections)
        self.assessment = Assessment(directory)

    def expire_sharing(self):
        while not self.connections.stopped.wait(0.5):
            self.live.expire()
            self.companion.expire()


def shut_down_when_requested(web, stopped, stop_event):
    while not stopped.wait(0.1):
        if stop_event.is_set():
            web.shutdown()
            return


def serve(directory, web_port=WEB_PORT, device_port=DEVICE_PORT, *, stop_event=None, ready_event=None):
    # 先占用两个端口，再启用数据文件，防止重复启动两个教师端。
    with ThreadingHTTPServer(("127.0.0.1", web_port), Handler) as web:
        with ThreadingHTTPServer(("127.0.0.1", device_port), Handler) as tablet:
            app = App(directory, tablet.server_port)
            web.app = tablet.app = app
            web.device = False
            tablet.device = True
            threading.Thread(target=app.connections.monitor, daemon=True).start()
            threading.Thread(target=app.expire_sharing, daemon=True).start()
            threading.Thread(target=app.expression.run, daemon=True, args=(app.connections.stopped,)).start()
            threading.Thread(target=tablet.serve_forever, daemon=True).start()
            if stop_event is not None:
                threading.Thread(target=shut_down_when_requested, daemon=True,
                                 args=(web, app.connections.stopped, stop_event)).start()
            if ready_event is not None:
                ready_event.set()
            print(f"教师端已启动。请在电脑浏览器打开 http://127.0.0.1:{web.server_port}", flush=True)
            try:
                web.serve_forever()
            finally:
                app.connections.stopped.set()
                app.live.close()
                app.companion.close()
                app.assessment.close()
                tablet.shutdown()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="笔迹脉搏本机教师服务")
    cli.add_argument("--web-port", type=int, default=WEB_PORT)
    cli.add_argument("--device-port", type=int, default=DEVICE_PORT)
    args = cli.parse_args()
    try:
        serve(data_directory(), args.web_port, args.device_port)
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        print("教师端未能启动，请检查存储权限或端口占用。", flush=True)
        logging.error("启动失败（%s）", type(exc).__name__)
        raise SystemExit(1)
