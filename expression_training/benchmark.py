"""Replay synthetic inputs beside the existing local teacher/OCR/companion models."""

import argparse
import base64
import http.client
import io
import json
import math
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

from PIL import Image, ImageDraw

from .bundle import verify_bundle
from .model import file_sha, json_write


REPLAY_ROUNDS = 3
CADENCE = 2.8
MIN_FRESH = .80
SCENARIOS = ("standalone", "teaching_ocr", "companion")
FOREGROUND_TASKS = {"teaching_ocr": {"teaching", "ocr"}, "companion": {"companion"}}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values) * fraction) - 1] if values else None


def summarize(attempts):
    durations = [entry["seconds"] for entry in attempts if entry["outcome"] == "success"]
    count = len(attempts)
    rates = {name + "_rate": sum(item["outcome"] == name for item in attempts) / count if count else None
             for name in ("success", "busy", "timeout", "unavailable")}
    return {"attempts": count, "successful": len(durations), "p50_seconds": percentile(durations, .5),
            "p95_seconds": percentile(durations, .95), **rates}


def fresh_passes(summary):
    latency = summary["p95_seconds"]
    return (summary["attempts"] >= REPLAY_ROUNDS * 3 and latency is not None and latency <= 2
            and summary["success_rate"] >= MIN_FRESH)


def coexistence_gate(report):
    if (report.get("schema") != 1 or report.get("rounds", 0) < REPLAY_ROUNDS or
            report.get("oom_events") != 0 or not report.get("restart_outputs_match") or
            not report.get("offline_outputs_match") or not report.get("rollback", {}).get("service_stopped") or
            not report.get("gpu_peak_mib")):
        return False
    for name in SCENARIOS:
        case = report["scenarios"][name]
        if not fresh_passes(case["classification"]):
            return False
        if name == "standalone":
            continue
        if (set(case["foreground"]) != FOREGROUND_TASKS[name] or
                set(case.get("classification_by_foreground", {})) != FOREGROUND_TASKS[name] or
                set(report["baseline"][name]) != FOREGROUND_TASKS[name]):
            return False
        for task, treatment in case["foreground"].items():
            baseline = report["baseline"][name][task]
            if (not fresh_passes(case["classification_by_foreground"][task]) or
                    case.get("foreground_overlap", {}).get(task, 0) < REPLAY_ROUNDS or
                    baseline["attempts"] != treatment["attempts"] or baseline["attempts"] < REPLAY_ROUNDS or
                    not baseline["p95_seconds"] or not treatment["p95_seconds"] or
                    baseline["success_rate"] != 1 or treatment["success_rate"] < baseline["success_rate"] or
                    treatment["p95_seconds"] / baseline["p95_seconds"] > 1.10 or
                    not report["rollback"]["foreground"].get(task)):
                return False
    return True


def request(port):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2.5)
    try:
        connection.request("GET", "/healthz")
        with connection.getresponse() as response:
            return response.status, json.loads(response.read())
    finally:
        connection.close()


def classify(port, jpeg):
    from expression_service import classify as classify_frame

    start = time.perf_counter()
    response = classify_frame(("127.0.0.1", port), jpeg)
    outcome = "success" if response.status == "ok" else response.status
    result = None
    if outcome == "success":
        result = {"label": response.label, "model_version": response.model_version}
    return {"outcome": outcome, "start": start, "seconds": time.perf_counter() - start}, result


def teacher_tasks(frame):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
    from question_ocr import recognize_question
    from teaching import COMPANION_MODEL, call_model, quality_hint

    sheet = Image.new("RGB", (640, 300), "white")
    ImageDraw.Draw(sheet).text((50, 45), "1. Solve: 2x + 5 = 17", fill="black", font_size=34)
    buffer = io.BytesIO()
    sheet.save(buffer, "JPEG", quality=91)
    form = {"image": base64.b64encode(buffer.getvalue()).decode()}

    def teaching():
        return quality_hint(call_model([{"role": "user", "content":
            "为 2x + 5 = 17 写一句中文解题提示。只提示等式两边做同样的运算，不解出 x。"}], tokens=96))

    def ocr():
        return "17" in recognize_question(form)["text"]

    def companion():
        return bool(call_model([{"role": "user", "content": "一句话描述图中能看清的内容。", "images": [frame]}],
                               model=COMPANION_MODEL, priority=2, tokens=96))

    return {"teaching_ocr": {"teaching": teaching, "ocr": ocr}, "companion": {"companion": companion}}


def ollama_models():
    from teaching import LOCAL_HTTP, OLLAMA

    with LOCAL_HTTP.open(OLLAMA + "/api/ps", timeout=5) as response:
        return {entry["name"] for entry in json.load(response)["models"]}


def unload_replay_models(original_models):
    from teaching import COMPANION_MODEL, LOCAL_HTTP, MODEL, OLLAMA

    loaded_by_replay = (ollama_models() & {MODEL, COMPANION_MODEL}) - original_models
    for model in sorted(loaded_by_replay):
        request = Request(OLLAMA + "/api/generate", json.dumps({"model": model, "keep_alive": 0}).encode(),
                          headers={"Content-Type": "application/json"})
        with LOCAL_HTTP.open(request, timeout=15) as response:
            response.read()


def task_failure(error):
    name = type(error).__name__
    while error is not None:
        if isinstance(error, TimeoutError):
            return "timeout", "timeout"
        detail = str(error)
        if isinstance(error, HTTPError):
            with error:
                try:
                    detail += error.read(2048).decode(errors="replace")
                except OSError:
                    pass
        if "out of memory" in detail.lower() or "cuda malloc" in detail.lower():
            return "unavailable", "oom"
        error = error.__cause__
    return "unavailable", name


def run_task(task):
    start = time.perf_counter()
    try:
        outcome, reason = ("success", None) if task() else ("unavailable", "invalid_result")
    except Exception as exc:
        outcome, reason = task_failure(exc)
    return {"outcome": outcome, "start": start, "seconds": time.perf_counter() - start,
            "reason": reason}


def read_gpu_mib():
    try:
        process = subprocess.run(["nvidia-smi", "--id=0", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, check=True, timeout=3, creationflags=NO_WINDOW)
        return int(process.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def sample_gpu(stop, readings):
    while not stop.is_set():
        used = read_gpu_mib()
        if used is not None:
            readings.append(used)
        stop.wait(.4)


def start_server(bundle, port, log):
    command = [sys.executable, "-m", "expression_training.service", "--bundle", str(bundle), "--port", str(port)]
    return subprocess.Popen(command, stdout=log, stderr=log, creationflags=NO_WINDOW)


def await_ready(process, port, candidate):
    start = time.perf_counter()
    while process.poll() is None and time.perf_counter() - start < 180:
        try:
            status, health = request(port)
            if status == 200 and health.get("candidate_sha256") == candidate and health.get("mode") == "shadow":
                return time.perf_counter() - start
        except (OSError, ValueError, http.client.HTTPException):
            pass
        time.sleep(.25)
    raise RuntimeError("The shadow classifier did not start; see the service log")


def stop_server(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def await_idle(port):
    until = time.monotonic() + 30
    while time.monotonic() < until:
        _, health = request(port)
        if not health["busy"]:
            return
        time.sleep(.2)


def replay_classification(port, frames, rounds):
    attempts = []
    for index, frame in enumerate(frames * rounds):
        start = time.perf_counter()
        attempt, _ = classify(port, frame)
        attempts.append(attempt)
        if index + 1 < len(frames) * rounds:
            time.sleep(max(0, CADENCE - (time.perf_counter() - start)))
    return attempts


def replay_foreground(tasks, count, interval=0):
    results = {name: [] for name in tasks}
    for index in range(count):
        start = time.monotonic()
        for name, task in tasks.items():
            results[name].append(run_task(task))
        if interval and index + 1 < count:
            time.sleep(max(0, interval - (time.monotonic() - start)))
    return results


def summarize_foreground(tasks):
    return {name: summarize(attempts) for name, attempts in tasks.items()}


def overlap_count(classifications, tasks):
    foreground = [(entry["start"], entry["start"] + entry["seconds"]) for rows in tasks.values() for entry in rows]
    return sum(any(begin < attempt["start"] + attempt["seconds"] and attempt["start"] < end
                   for begin, end in foreground) for attempt in classifications)


def baseline_only(frame, count, output):
    results = {}
    for name, tasks in teacher_tasks(frame).items():
        warmup = replay_foreground(tasks, 1)
        replay = replay_foreground(tasks, count)
        results[name] = {"warmup": summarize_foreground(warmup), "hot": summarize_foreground(replay),
                         "failure_reasons": [item["reason"] for rows in replay.values() for item in rows
                                             if item["reason"] is not None]}
    output.parent.mkdir(parents=True, exist_ok=True)
    json_write(output, {"schema": 1, "scenarios": results})
    return results


def offline_expected(bundle, images, version, threshold):
    from .bundle import load_json
    from .model import predict
    from .service import label_for

    adapter = bundle / "adapter"
    recipe = load_json(adapter / "recipe.json")
    # A common root keeps evaluation paths relative and includes the JPEG bytes
    # supplied to the HTTP service, with the same classifier preprocessing.
    common_root = Path(os.path.commonpath([str(path.resolve().parent) for path in images]))
    rows = [{"image": path.resolve().relative_to(common_root).as_posix()} for path in images]
    probabilities = predict(rows, common_root, model=recipe["model"], revision=recipe["revision"],
                            adapter=adapter, config=recipe)
    return [{"label": label_for(score, threshold), "model_version": version} for score in probabilities]


def benchmark(bundle, images, port, output):
    metadata = verify_bundle(bundle)
    frames = [path.read_bytes() for path in images]
    workloads = teacher_tasks(base64.b64encode(frames[0]).decode())
    original_models = ollama_models()
    count = len(frames) * REPLAY_ROUNDS
    output.parent.mkdir(parents=True, exist_ok=True)
    baseline = {}
    scenarios = {}
    readings = []
    sample_stop = threading.Event()
    sample = threading.Thread(target=sample_gpu, args=(sample_stop, readings), daemon=True)
    sample.start()
    try:
        expected = offline_expected(bundle, images, metadata["model_version"], metadata["threshold"])
        for name, tasks in workloads.items():
            replay_foreground(tasks, 1)
            baseline[name] = replay_foreground(tasks, count)
        unload_replay_models(original_models)
        with output.with_suffix(".service.log").open("w", encoding="utf-8") as log:
            process = start_server(bundle, port, log)
            try:
                cold_start = await_ready(process, port, metadata["candidate_sha256"])
                cold_request, first_output = classify(port, frames[0])
                await_idle(port)
                reference_outputs = [classify(port, frame)[1] for frame in frames]
                if first_output is None:
                    first_output = reference_outputs[0]
                for name in SCENARIOS:
                    tasks = workloads.get(name, {})
                    samples_start = len(readings)
                    results = {}
                    attempts = []
                    overlap = {}
                    per_task = {}
                    if not tasks:
                        attempts = replay_classification(port, frames, REPLAY_ROUNDS)
                    for task, action in tasks.items():
                        replay_foreground({task: action}, 1)
                        with ThreadPoolExecutor(1) as executor:
                            foreground = executor.submit(replay_foreground, {task: action}, count, CADENCE)
                            time.sleep(.05)
                            subset = replay_classification(port, frames, REPLAY_ROUNDS)
                            task_result = foreground.result()
                        overlap[task] = overlap_count(subset, task_result)
                        per_task[task] = summarize(subset)
                        results.update(task_result)
                        attempts.extend(subset)
                    scenarios[name] = {"classification": summarize(attempts),
                                       "foreground": summarize_foreground(results),
                                       "foreground_overlap": overlap,
                                       "classification_by_foreground": per_task,
                                       "gpu_peak_mib": max(readings[samples_start:], default=None),
                                       "foreground_attempts": results}
                _, health = request(port)
            finally:
                stop_server(process)
            unload_replay_models(original_models)
            restart = start_server(bundle, port, log)
            try:
                await_ready(restart, port, metadata["candidate_sha256"])
                _, restarted_output = classify(port, frames[0])
                if restarted_output is None:
                    await_idle(port)
                    _, restarted_output = classify(port, frames[0])
                memory_before_stop = read_gpu_mib()
            finally:
                stop_server(restart)
            memory_after_stop = read_gpu_mib()
        try:
            request(port)
            stopped = False
        except OSError:
            stopped = True
        rollback = {"service_stopped": stopped, "gpu_used_before_stop_mib": memory_before_stop,
                    "gpu_used_after_stop_mib": memory_after_stop, "foreground": {
            task: run_task(fn)["outcome"] == "success" for tasks in workloads.values() for task, fn in tasks.items()
        }}
    finally:
        sample_stop.set()
        sample.join(timeout=4)
        try:
            unload_replay_models(original_models)
        except (OSError, ValueError):
            pass
    oom = health["counts"].get("oom", 0)
    for result in scenarios.values():
        oom += sum(item["reason"] == "oom" for rows in result["foreground_attempts"].values() for item in rows)
    report = {"schema": 1, "candidate_sha256": metadata["candidate_sha256"], "rounds": REPLAY_ROUNDS,
              "cadence_seconds": CADENCE, "cold_start_seconds": cold_start, "cold_request": cold_request,
              "frames_sha256": [file_sha(image) for image in images],
              "gpu_peak_mib": max(readings, default=None), "oom_events": oom, "server_counts": health["counts"],
              "restart_outputs_match": first_output is not None and first_output == restarted_output,
              "offline_outputs_match": reference_outputs == expected,
              "baseline": {scenario: summarize_foreground(tasks) for scenario, tasks in baseline.items()},
              "scenarios": scenarios, "rollback": rollback}
    report["passed"] = coexistence_gate(report)
    json_write(output, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--bundle", type=Path)
    mode.add_argument("--baseline-only", action="store_true")
    parser.add_argument("--images", type=Path, nargs="+", required=True)
    parser.add_argument("--port", type=int, default=17866)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.baseline_only:
        result = baseline_only(base64.b64encode(args.images[0].read_bytes()).decode(), REPLAY_ROUNDS, args.output)
        print(json.dumps(result, indent=2))
        return
    if len(set(path.resolve() for path in args.images)) < 3:
        parser.error("Provide at least three distinct synthetic JPEG replay fixtures")
    result = benchmark(args.bundle, args.images, args.port, args.output)
    print(json.dumps({"passed": result["passed"], "output": str(args.output)}))


if __name__ == "__main__":
    main()
