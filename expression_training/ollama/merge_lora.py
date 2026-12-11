"""Merge the frozen classifier's projection LoRA into copies of its BF16 shards."""

import argparse
import hashlib
import json
import re
import shutil
import struct
import tempfile
from collections import defaultdict
from pathlib import Path

import torch
from safetensors import safe_open


PROJECTION = re.compile(r"(model\.language_model\.layers\.\d+\.self_attn\.[qv]_proj)\.lora_([AB])\.weight")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_header(path):
    with path.open("rb") as stream:
        length, = struct.unpack("<Q", stream.read(8))
        if length > 10_000_000:
            raise ValueError(f"Unexpected header size in {path.name}")
        return 8 + length, json.loads(stream.read(length))


def merge(base, bundle, output):
    adapter = bundle / "adapter"
    recipe = read_json(adapter / "recipe.json")
    manifest = read_json(bundle / "bundle.json")
    if base.name != recipe["revision"]:
        raise ValueError("The checkpoint directory must match the frozen revision")
    for path, expected in manifest["files"].items():
        if sha256(bundle / path) != expected:
            raise ValueError(f"Frozen bundle checksum mismatch: {path}")
    config = read_json(adapter / "adapter_config.json")
    if (config["peft_type"] != "LORA" or any(config.get(key) for key in (
        "alpha_pattern", "rank_pattern", "fan_in_fan_out", "use_dora", "use_rslora", "use_qalora",
        "modules_to_save", "lora_bias", "target_parameters",
    ))):
        raise ValueError("Unexpected adapter configuration")
    rank = config["r"]
    scale = config["lora_alpha"] / rank
    weights = read_json(base / "model.safetensors.index.json")["weight_map"]
    targets = defaultdict(dict)
    adapter_path = adapter / "adapter_model.safetensors"
    with safe_open(adapter_path, framework="pt", device="cpu") as source:
        for name in source.keys():
            parsed = PROJECTION.fullmatch(name.removeprefix("base_model.model."))
            if parsed is None:
                raise ValueError(f"Unexpected adapter key: {name}")
            target, part = parsed.groups()
            targets[target + ".weight"][part] = source.get_tensor(name).float()
    layers = read_json(base / "config.json")["text_config"]["num_hidden_layers"]
    expected_targets = {f"model.language_model.layers.{i}.self_attn.{kind}_proj.weight"
                        for i in range(layers) for kind in ("q", "v")}
    if set(targets) != expected_targets:
        raise ValueError("Adapter projection set does not match the base architecture")
    for path, expected in recipe["base_sha256"].items():
        if sha256(base / path) != expected:
            raise ValueError(f"Base checkpoint checksum mismatch: {path}")

    output.parent.mkdir(parents=True, exist_ok=True)
    stats = {}
    source_shards = set(weights.values())
    torch.set_num_threads(4)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="merge-") as temporary:
        staged = Path(temporary) / "merged"
        staged.mkdir()
        for path in recipe["base_sha256"]:
            shutil.copyfile(base / path, staged / path)
        for shard in sorted(source_shards):
            path = staged / shard
            position, header = read_header(path)
            with path.open("r+b") as stream, safe_open(base / shard, framework="pt", device="cpu") as source:
                for name, parts in sorted(targets.items()):
                    if weights[name] != shard:
                        continue
                    original = source.get_tensor(name)
                    entry = header[name]
                    start, end = entry["data_offsets"]
                    if entry["dtype"] != "BF16" or original.dtype != torch.bfloat16 or len(parts) != 2:
                        raise ValueError(f"Invalid tensor layout: {name}")
                    if parts["A"].shape != (rank, original.shape[1]) or parts["B"].shape != (original.shape[0], rank):
                        raise ValueError(f"LoRA tensor dimensions do not match: {name}")
                    delta = (parts["B"] @ parts["A"]) * scale
                    merged = (original.float() + delta).half().contiguous()
                    changed = torch.count_nonzero(original.half() != merged).item()
                    payload = merged.view(torch.uint8).numpy().tobytes()
                    if changed == 0 or not torch.isfinite(merged).all().item() or len(payload) != end - start:
                        raise ValueError(f"Missing or invalid LoRA update: {name}")
                    stream.seek(position + start)
                    stream.write(payload)
                    entry["dtype"] = "F16"
                    stats[name] = {"changed_fp16_values": changed, "values": original.numel(),
                                   "merged_tensor_sha256": hashlib.sha256(payload).hexdigest(),
                                   "max_absolute_delta_f32": delta.abs().max().item()}
                header_bytes = json.dumps(header, separators=(",", ":")).encode()
                if len(header_bytes) > position - 8:
                    raise ValueError("Converted header no longer fits the tensor offsets")
                stream.seek(8)
                stream.write(header_bytes.ljust(position - 8, b" "))
            with safe_open(path, framework="pt", device="cpu") as saved:
                for name in targets:
                    if weights[name] == shard:
                        tensor = saved.get_tensor(name)
                        payload = tensor.contiguous().view(torch.uint8).numpy().tobytes()
                        if tensor.dtype != torch.float16 or hashlib.sha256(payload).hexdigest() != stats[name]["merged_tensor_sha256"]:
                            raise ValueError(f"Merged tensor did not survive export: {name}")
            print(f"Merged {shard}", flush=True)
        merged_hashes = {name: sha256(staged / name) for name in sorted(source_shards)}
        (staged / "merge-audit.json").write_text(json.dumps({
            "revision": recipe["revision"], "source_adapter_sha256": sha256(adapter_path),
            "source_candidate_sha256": manifest["candidate_sha256"], "rank": rank, "scale": scale,
            "targets": stats, "merged_shard_sha256": merged_hashes,
        }, indent=2) + "\n", encoding="utf-8")
        staged.rename(output)
    print(f"Verified {len(stats)} updated language projection tensors", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("export output already exists")
    with torch.inference_mode():
        merge(args.base, args.bundle, args.output)


if __name__ == "__main__":
    main()
