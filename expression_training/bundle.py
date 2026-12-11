"""Package a frozen experimental candidate and validate deployment evidence."""

import argparse
import hashlib
import json
import math
import shutil
import tempfile
from pathlib import Path

from .model import BACKEND, file_sha, json_write


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def file_index(root):
    return {file.relative_to(root).as_posix(): file_sha(file) for file in sorted(root.rglob("*"))
            if file.is_file() and file != root / "bundle.json"}


def identity(files, model_version, threshold):
    payload = json.dumps([files, model_version, threshold], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def package(run, arm, output):
    from .experiment import artifact_sha256, check_quarantine

    check_quarantine(run)
    frozen = run / "frozen.json"
    frozen_hash = file_sha(frozen)
    winner = load_json(frozen)["winners"][arm]
    adapter = (run / winner["adapter"]).resolve()
    if not adapter.is_relative_to(run.resolve()) or not (adapter / "recipe.json").is_file():
        raise ValueError("The frozen candidate adapter is unavailable")
    if artifact_sha256(adapter) != winner["artifact_sha256"]:
        raise ValueError("The adapter differs from the experiment freeze")
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        stage = Path(folder) / "bundle"
        shutil.copytree(adapter, stage / "adapter")
        shutil.copyfile(frozen, stage / "frozen.json")
        reports = {}
        for report in sorted(run.glob("evaluation-*.json")):
            if load_json(report).get("frozen_sha256") != frozen_hash:
                raise ValueError(f"Evaluation does not match this freeze: {report.name}")
            shutil.copyfile(report, stage / report.name)
            reports[report.name] = file_sha(report)
        files = file_index(stage)
        version = winner["model_version"]
        threshold = winner["threshold"]
        metadata = {"schema": 1, "arm": arm, "model_version": version, "threshold": threshold,
                    "backend": BACKEND, "frozen_sha256": frozen_hash, "reports": reports, "files": files,
                    "candidate_sha256": identity(files, version, threshold)}
        json_write(stage / "bundle.json", metadata)
        verify_bundle(stage)
        stage.rename(output)
    return metadata


def verify_bundle(root):
    from .experiment import artifact_sha256

    data = load_json(root / "bundle.json")
    if data["schema"] != 1 or data["backend"] != BACKEND:
        raise ValueError("Unsupported classifier bundle")
    if data["files"] != file_index(root):
        raise ValueError("Candidate files do not match their checksums")
    if data["candidate_sha256"] != identity(data["files"], data["model_version"], data["threshold"]):
        raise ValueError("Candidate identity checksum does not match")
    freeze = root / "frozen.json"
    if file_sha(freeze) != data["frozen_sha256"]:
        raise ValueError("Candidate freeze checksum does not match")
    winner = load_json(freeze)["winners"][data["arm"]]
    if (winner["model_version"] != data["model_version"] or winner["threshold"] != data["threshold"] or
            winner["artifact_sha256"] != artifact_sha256(root / "adapter")):
        raise ValueError("Version or threshold differs from the freeze")
    threshold = data["threshold"]
    if threshold is not None and (not isinstance(threshold, (int, float)) or not math.isfinite(threshold)
                                  or not 0 <= threshold <= 1):
        raise ValueError("Invalid confidence threshold")
    return data


def verify_release(root, metadata, coexistence, audience):
    if not audience:
        raise ValueError("Release requires the evaluated target cohort")
    if metadata["threshold"] is None:
        raise ValueError("Release requires a frozen feasible calibration threshold")
    report_path = root / "evaluation-real.json"
    if not report_path.is_file():
        raise ValueError("The candidate bundle does not contain a sealed real-tablet evaluation")
    report = load_json(report_path)
    if (report["frozen_sha256"] != metadata["frozen_sha256"] or
            not report.get("cohorts", {}).get(audience, {}).get("release_gate", {})
            .get(metadata["arm"], {}).get("passed")):
        raise ValueError("Real-tablet evaluation has not passed for the target cohort and candidate")
    benchmark = load_json(coexistence)
    from .benchmark import coexistence_gate

    if (benchmark["candidate_sha256"] != metadata["candidate_sha256"] or
            benchmark.get("passed") is not True or not coexistence_gate(benchmark)):
        raise ValueError("The candidate has no passing single-GPU coexistence result")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--arm", choices=["B", "C"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(package(args.run_dir, args.arm, args.output), indent=2))


if __name__ == "__main__":
    main()
