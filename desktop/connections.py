"""检查本机模型与唯一一台 USB 平板，重连时恢复教师服务的端口转发。"""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from teaching import COMPANION_MODEL, LOCAL_HTTP, MODEL, OLLAMA


def adb_path():
    candidates = [os.environ.get("INKPULSE_ADB"), shutil.which("adb")]
    for sdk in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT")):
        if sdk:
            candidates.append(Path(sdk) / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb"))
    return next((str(path) for path in candidates if path and Path(path).is_file()), None)


def run_adb(binary, *args):
    return subprocess.run([binary, "-d", *args], capture_output=True, encoding="utf-8", errors="replace",
                          timeout=6, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def usb_status(port):
    binary = adb_path()
    if not binary:
        return {"ok": False, "message": "没有找到 USB 调试工具。请配置 Android 平台工具，再点「重新检测」。"}
    result = run_adb(binary, "get-state")
    if result.returncode != 0 or result.stdout.strip() != "device":
        detail = (result.stderr + result.stdout).lower()
        if "unauthorized" in detail:
            message = "请解锁平板，在平板上点「允许 USB 调试」。"
        elif "more than one" in detail:
            message = "请只保留本次上课使用的一台 USB 平板。"
        else:
            message = "请用数据线连接平板，并打开平板的 USB 调试。"
        return {"ok": False, "message": message}
    target = f"tcp:{port}"
    listing = run_adb(binary, "reverse", "--list")
    mapped = any(line.split()[-2:] == [target, target] for line in listing.stdout.splitlines())
    if not mapped and run_adb(binary, "reverse", target, target).returncode:
        return {"ok": False, "message": "未能建立 USB 连接。请重新插线，再点「重新检测」。"}
    model = run_adb(binary, "shell", "getprop", "ro.product.model")
    name = model.stdout.strip() if not model.returncode else ""
    return {"ok": True, "message": f"已通过 USB 连接{name or '平板'}", "_remapped": not mapped}


def model_status():
    try:
        with LOCAL_HTTP.open(OLLAMA + "/api/tags", timeout=3) as response:
            names = {item.get("name") for item in json.load(response).get("models", [])}
    except (OSError, ValueError, KeyError):
        names = None
    def status(model):
        if names is None:
            return {"ok": False, "model": model, "message": "请在电脑上启动 Ollama，然后点「重新检测」。"}
        return {"ok": model in names, "model": model, "message": "模型已就绪" if model in names
                else "请在 Ollama 安装此模型，然后点「重新检测」。"}
    return {**status(MODEL), "companion": status(COMPANION_MODEL)}


class Connections:
    def __init__(self, port):
        self.port = port
        self.lock = threading.Lock()
        self.status = {"usb": {"ok": False, "message": "正在检测 USB 平板…"},
                       "ollama": {"ok": False, "model": MODEL, "message": "正在检测本机模型…",
                                  "companion": {"ok": False, "model": COMPANION_MODEL,
                                                "message": "正在检测陪伴模型…"}}}
        self.usb_session = None
        self.stopped = threading.Event()

    def check(self):
        with self.lock:
            try:
                usb = usb_status(self.port)
            except (subprocess.SubprocessError, OSError):
                usb = {"ok": False, "message": "USB 调试工具暂未响应，请检查数据线后点「重新检测」。"}
            remapped = usb.pop("_remapped", False)
            if not usb["ok"]:
                self.usb_session = None
            elif self.usb_session is None or remapped or self.usb_session[0] != usb["message"]:
                self.usb_session = (usb["message"], time.monotonic())
            self.status = {**self.status, "usb": usb}
            self.status = {"usb": usb, "ollama": model_status()}
            return self.status

    def monitor(self):
        while not self.stopped.is_set():
            self.check()
            self.stopped.wait(6)
