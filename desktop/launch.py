"""Windows 教师端的双击入口。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parent
URL = "http://127.0.0.1:17863"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ready():
    try:
        with HTTP.open(URL + "/api/health", timeout=0.6) as response:
            return json.load(response).get("service") == "inkpulse-teacher"
    except (OSError, ValueError):
        return False


def main():
    if sys.version_info < (3, 10):
        print("请安装 Python 3.10 或更高版本，再重新打开启动器。")
        return 1
    open_browser = "--no-browser" not in sys.argv
    if ready():
        if open_browser:
            webbrowser.open(URL)
        print("教师端已在运行。电脑上可打开 " + URL)
        return 0
    env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    config = ROOT / "本机配置.json"
    if config.is_file() and not env.get("INKPULSE_ADB"):
        try:
            adb = json.loads(config.read_text(encoding="utf-8-sig")).get("adb")
            if adb and Path(adb).is_file():
                env["INKPULSE_ADB"] = adb
        except (OSError, ValueError, TypeError):
            print("本机 USB 工具配置无法读取，正在尝试系统中的 Android 平台工具。")
    print("正在启动笔迹脉搏教师端…", flush=True)
    process = subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(ROOT / "server.py")],
                               cwd=ROOT, env=env)
    try:
        for _ in range(60):
            if ready():
                if open_browser:
                    webbrowser.open(URL)
                print("上课期间请保持此窗口打开。下课后按 Ctrl+C 或关闭此窗口即可退出。", flush=True)
                return process.wait()
            if process.poll() is not None:
                if ready():
                    if open_browser:
                        webbrowser.open(URL)
                    return 0
                print("教师端启动失败，请确认本机端口 17863 和 17864 可用。")
                return 1
            time.sleep(0.2)
        print("教师端未就绪，请检查本机存储权限和端口占用后重试。")
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
