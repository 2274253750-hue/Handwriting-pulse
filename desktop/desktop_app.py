"""Windows desktop entry point for the local InkPulse classroom."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import queue
import re
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from server import EXPRESSION_CANDIDATE, WEB_PORT, data_directory, serve


TITLE = "笔迹脉搏 · 教师端 · 表情实验" if EXPRESSION_CANDIDATE else "笔迹脉搏 · 教师端"
ROOT = Path(__file__).resolve().parent
MUTEX = r"Local\InkPulse.Teacher.Desktop"


class ReportExport:
    def __init__(self):
        self._window = None

    def save_assessment_report(self, job_id, kind):
        import webview
        origin = f"127.0.0.1:{WEB_PORT}"
        url = urlsplit(self._window.get_current_url() or "")
        if url.scheme != "http" or url.netloc != origin or kind not in ("md", "json"):
            raise ValueError("请从教师端的学习评测页面导出报告。")
        if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id):
            raise ValueError("报告编号无效。")
        http = build_opener(ProxyHandler({}))
        with http.open(f"http://{origin}/api/assessment/report?id={job_id}", timeout=20) as response:
            item = json.load(response)
        if item.get("status") != "completed":
            raise ValueError("报告尚未完成。")
        content = item["markdown"] if kind == "md" else json.dumps(item["report"], ensure_ascii=False, indent=2)
        chosen = self._window.create_file_dialog(webview.FileDialog.SAVE,
            save_filename=f"学习成长报告-{job_id[:8]}.{kind}", file_types=(f"{kind.upper()} (*.{kind})",))
        if not chosen:
            return {"saved": False}
        path = Path(chosen if isinstance(chosen, str) else chosen[0])
        temp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as out:
                temp = Path(out.name)
                out.write(content)
            temp.replace(path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return {"saved": True, "path": str(path)}


def single_instance():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel.CreateMutexW(None, False, MUTEX)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    duplicate = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    if duplicate:
        user = ctypes.windll.user32
        user.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user.FindWindowW.restype = wintypes.HWND
        user.IsIconic.argtypes = (wintypes.HWND,)
        user.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
        user.SetForegroundWindow.argtypes = (wintypes.HWND,)
        for _ in range(50):
            window = user.FindWindowW(None, TITLE)
            if window:
                if user.IsIconic(window):
                    user.ShowWindow(window, 9)  # SW_RESTORE
                user.SetForegroundWindow(window)
                break
            time.sleep(0.1)
    return handle, duplicate


def main():
    handle, duplicate = single_instance()
    try:
        if duplicate:
            return 0
        return run_window()
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), TITLE, 0x10)
        return 1
    finally:
        ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))


def run_window():
    import webview

    directory = data_directory()
    adb = ROOT / "platform-tools" / "adb.exe"
    if adb.exists():
        os.environ.setdefault("INKPULSE_ADB", str(adb))

    ready, stopped = threading.Event(), threading.Event()
    errors = queue.SimpleQueue()

    def run_service():
        try:
            serve(directory, stop_event=stopped, ready_event=ready)
        except OSError as error:
            errors.put(f"课堂服务启动失败，请检查本机端口 17863 和 17864 是否已被占用。\n{error}")
        except Exception as error:
            errors.put(f"课堂服务启动失败。\n{error}")
        finally:
            ready.set()

    thread = threading.Thread(target=run_service, name="InkPulseClassroom", daemon=True)
    thread.start()
    try:
        if not ready.wait(15):
            raise RuntimeError("等待课堂服务启动超时。")
        if not errors.empty():
            raise RuntimeError(errors.get())
        export = ReportExport()
        export._window = webview.create_window(TITLE, f"http://127.0.0.1:{WEB_PORT}/", width=1200, height=820,
                                               min_size=(800, 590), text_select=True, js_api=export)
        webview.start(gui="edgechromium", private_mode=True,
                      storage_path=str(directory / "WebView2"))
    finally:
        stopped.set()
        thread.join(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
