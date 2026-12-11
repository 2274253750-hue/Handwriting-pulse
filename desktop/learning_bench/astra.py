"""Use the official Codex app-server over stdio with the current ChatGPT login."""

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path


MODEL = "gpt-6.2-astra"


class BenchError(Exception):
    pass


def codex_executable():
    path = shutil.which("codex")
    if path or os.name != "nt":
        return path
    # Explorer-launched apps do not necessarily inherit the CLI directory.
    powershell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
            "[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); "
            "(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    root = result.stdout.strip()
    if root and result.returncode == 0:
        candidate = Path(root) / "app/resources/codex.exe"
        if candidate.is_file():
            return str(candidate)
    return None


class Codex:
    def __init__(self, cwd, timeout=420, cancelled=None):
        self.cwd = str(Path(cwd).resolve())
        self.timeout = timeout
        self.messages = queue.Queue()
        self.pending = []
        self.serial = 0
        self.proc = None
        self.cancelled = cancelled

    def __enter__(self):
        exe = codex_executable()
        if not exe:
            raise BenchError("未找到官方 codex 命令。请安装 Codex CLI，并用本账号执行 codex login。")
        env = dict(os.environ)
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_THREAD_ID", "OPENAI_BASE_URL"):
            env.pop(key, None)
        self._check_cancelled()
        self.proc = subprocess.Popen(
            [exe, "app-server", "--stdio"], cwd=self.cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self._check_cancelled()
            self.call("initialize", {"clientInfo": {"name": "inkpulse_bench", "version": "1.0"},
                                     "capabilities": {"experimentalApi": True}})
            self.send({"method": "initialized", "params": {}})
            return self
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.messages.put(json.loads(line))
        except (ValueError, OSError):
            pass
        finally:
            self.messages.put(None)

    def close(self):
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.reader.join(timeout=1)
        self.proc.stdout.close()

    def __exit__(self, *exc):
        self.close()

    def send(self, message):
        self._check_cancelled()
        try:
            self.proc.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            self.proc.stdin.flush()
        except OSError as exc:
            raise BenchError("Codex 连接已关闭。请确认当前用户可运行 codex app-server。") from exc

    def _check_cancelled(self):
        if self.cancelled is not None and self.cancelled.is_set():
            raise BenchError("教师端已停止，本次评判中断。")

    def next(self, deadline):
        while True:
            self._check_cancelled()
            try:
                remaining = max(0, deadline - time.monotonic())
                msg = self.messages.get(timeout=min(0.5, remaining) if self.cancelled is not None else remaining)
            except queue.Empty as exc:
                if time.monotonic() < deadline:
                    continue
                raise BenchError("等待 Codex 超时，请检查网络、账号额度或调整 --timeout。") from exc
            if msg is None:
                raise BenchError("Codex app-server 提前退出。请检查 Codex 登录、运行权限和版本。")
            if "id" in msg and "method" in msg:
                self.send({"id": msg["id"], "error": {"code": -32601, "message": "评分客户端未提供此操作"}})
                continue
            return msg

    def call(self, method, params):
        self.serial += 1
        self.send({"id": self.serial, "method": method, "params": params})
        limit = time.monotonic() + min(90, self.timeout)
        while True:
            msg = self.next(limit)
            if msg.get("id") == self.serial:
                if "error" in msg:
                    raise BenchError(f"{method} 失败：{msg['error'].get('message', '服务错误')}")
                return msg["result"]
            if "method" in msg:
                self.pending.append(msg)

    def account(self):
        info = self.call("account/read", {"refreshToken": False}).get("account") or {}
        if info.get("type") != "chatgpt":
            raise BenchError("当前 Codex 未使用 ChatGPT 账号登录。请运行 codex login 并选择 ChatGPT 登录。")
        cursor = None
        while True:
            page = self.call("model/list", {"cursor": cursor, "limit": 100, "includeHidden": True})
            if any(item.get("model") == MODEL for item in page["data"]):
                return {"登录方式": "ChatGPT", "模型目录": MODEL}
            cursor = page.get("nextCursor")
            if not cursor:
                raise BenchError(f"当前 Codex 模型目录中没有 {MODEL}，请核对账号、模型权限及 CLI 版本。")

    def grade(self, rubric, inputs, schema):
        thread = self.call("thread/start", {
            "cwd": self.cwd, "model": MODEL, "modelProvider": "openai",
            "allowProviderModelFallback": False, "ephemeral": True, "environments": [],
            "sandbox": "read-only", "approvalPolicy": "never", "dynamicTools": [],
            "baseInstructions": "你是学习评估阅卷员。仅使用随本次请求给出的材料，不调用任何工具，不访问文件或网络。",
            "developerInstructions": rubric,
        })
        thread_id = thread["thread"]["id"]
        if thread.get("model") != MODEL or thread.get("modelProvider") != "openai":
            raise BenchError("Codex 建立的会话与指定的 OpenAI Astra 模型不一致。")
        reply = self.call("turn/start", {"threadId": thread_id, "model": MODEL,
                                        "input": inputs, "outputSchema": schema})
        turn_id = reply["turn"]["id"]
        deadline = time.monotonic() + self.timeout
        final = ""
        usage = None
        while True:
            msg = self.pending.pop(0) if self.pending else self.next(deadline)
            method, param = msg.get("method"), msg.get("params", {})
            if param.get("threadId") != thread_id:
                continue
            if param.get("turnId") not in (None, turn_id):
                continue
            if method == "model/rerouted" and param.get("toModel") != MODEL:
                raise BenchError(f"服务报告模型改派为 {param.get('toModel')}，本次未计入 Astra 评测。")
            if method == "thread/tokenUsage/updated":
                usage = param.get("tokenUsage", {}).get("total")
            if method in ("item/started", "item/completed"):
                kind = param.get("item", {}).get("type")
                if kind in {"commandExecution", "fileChange", "mcpToolCall", "dynamicToolCall",
                            "collabAgentToolCall", "webSearch", "imageView", "imageGeneration"}:
                    raise BenchError(f"本轮出现额外工具操作 {kind}，已排除该评判。")
            if method == "item/completed":
                item = param.get("item", {})
                if item.get("type") == "agentMessage":
                    final = item.get("text", "")
            if method == "turn/completed" and param["turn"]["id"] == turn_id:
                turn = param["turn"]
                if turn.get("status") != "completed":
                    detail = (turn.get("error") or {}).get("message", turn.get("status"))
                    raise BenchError(f"Astra 评判未完成：{detail}")
                if not final:
                    raise BenchError("Astra 已结束，但没有返回评分文本。")
                return final, {"协商模型": thread["model"], "提供方": thread["modelProvider"],
                               "会话": thread_id, "轮次": turn_id, "状态": turn["status"],
                               "模型改派": False, "用量": usage}
