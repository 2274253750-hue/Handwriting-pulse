"""Qwen3-VL NF4 training and the shared five-code inference path."""

import argparse
import gc
import hashlib
import importlib.metadata
import json
import math
import random
import re
import tempfile
import time
from functools import lru_cache
from pathlib import Path


BASE_MODEL = "Qwen/Qwen3-VL-4B-Instruct"
BASE_REVISION = "ebb281ec70b05090aa6165b016eac8ec08e71b17"
LABELS = ("neutral", "smile", "brow_furrow", "surprise", "unknown")
CODES = dict(zip(LABELS, "ABCDE"))
PROMPT = (
    "根据整张图中可见的脸部动作，只输出一个字母 A、B、C、D 或 E。"
    "先判断画面是否足以看清唯一一张脸的眉、眼和嘴。"
    "A：未见明显目标动作，低头书写、自然嘴形或单独张口说话也可归入此类。"
    "B：嘴角明显上提，露齿本身不足。C：眉头明显向内靠拢或压低，阴影本身不足。"
    "D：明显睁眼并张口，单独张口、打哈欠或抬眉不足。"
    "E：无法判断，包括无脸、多人、关键区域被遮挡、严重模糊或多种目标动作并存。"
)
TARGET_MODULE = r".*\.language_model\.layers\.\d+\.self_attn\.(q_proj|v_proj)"
BACKEND = "transformers-bnb-nf4-double-bf16-sdpa-v1"
BACKEND_PACKAGES = ("torch", "torchvision", "transformers", "peft", "accelerate", "bitsandbytes", "Pillow", "tokenizers")


def json_write(path, value):
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as f:
            temporary = Path(f.name)
            json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def file_sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def packages():
    return sorted(f"{dist.metadata['Name']}=={dist.version}" for dist in importlib.metadata.distributions())


def snapshot(model, revision, *, download=False):
    if model != BASE_MODEL or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError(f"Expected {BASE_MODEL} at a full pinned revision")
    from huggingface_hub import snapshot_download

    path = Path(snapshot_download(model, revision=revision, local_files_only=not download,
                                  allow_patterns=["*.json", "*.txt", "*.jinja", "*.safetensors"]))
    index = path / "model.safetensors.index.json"
    shards = set(json.loads(index.read_text(encoding="utf-8"))["weight_map"].values())
    if not shards or not all((path / name).is_file() for name in shards):
        raise FileNotFoundError(f"Incomplete model snapshot at {path}; run model download first")
    return path


@lru_cache(maxsize=4)
def snapshot_hashes(path):
    return {file.name: file_sha(file) for file in sorted(path.iterdir())
            if file.is_file() and file.suffix in {".json", ".safetensors", ".txt", ".jinja"}}


def check_cuda(*, backward=False):
    import torch
    from bitsandbytes.nn import Linear4bit

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError("A CUDA GPU with BF16 and the pinned CUDA PyTorch build is required")
    if backward:
        linear = Linear4bit(64, 64, bias=False, compute_dtype=torch.bfloat16,
                           quant_type="nf4", compress_statistics=True).to("cuda:0")
        inputs = torch.ones((1, 64), device="cuda:0", dtype=torch.bfloat16, requires_grad=True)
        linear(inputs).float().mean().backward()
        torch.cuda.synchronize()
        if inputs.grad is None or not torch.isfinite(inputs.grad).all().item():
            raise RuntimeError("CUDA NF4 backward preflight failed")
    properties = torch.cuda.get_device_properties(0)
    return {"name": properties.name, "total_bytes": properties.total_memory,
            "capability": list(torch.cuda.get_device_capability(0)), "cuda": torch.version.cuda}


def decode_image(path, expected_hash=None):
    from PIL import Image

    if expected_hash is not None and file_sha(path) != expected_hash:
        raise ValueError(f"Image does not match its manifest hash: {path.name}")
    with Image.open(path) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("Image exceeds the resolution limit")
        return image.copy()


def row_image(root, row):
    root = Path(root).resolve()
    path = (root / row["image"]).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Image path is outside the data root")
    return decode_image(path, row.get("sha256"))


class Classifier:
    def __init__(self, model, revision, *, config, adapter=None, training=False):
        import torch
        from peft import LoraConfig, PeftModel, get_peft_model
        from transformers import AutoProcessor, BitsAndBytesConfig, Qwen3VLForConditionalGeneration

        self.torch = torch
        self.backend_versions = {name: importlib.metadata.version(name) for name in BACKEND_PACKAGES}
        self.size = int(config.get("size", 256))
        if self.size % 32 or not 128 <= self.size <= 512:
            raise ValueError("Use a square input size from 128 to 512, divisible by 32")
        self.gpu = check_cuda()
        self.base_path = snapshot(model, revision)
        self.parent = None
        processor_path = self.base_path
        if adapter is not None:
            adapter = Path(adapter)
            self.parent = json.loads((adapter / "recipe.json").read_text(encoding="utf-8"))
            expected = {"model": model, "revision": revision, "size": self.size,
                        "backend": BACKEND, "backend_versions": self.backend_versions, "prompt": PROMPT, "codes": CODES}
            if any(self.parent.get(key) != value for key, value in expected.items()):
                raise ValueError("Adapter recipe differs from the requested inference recipe")
            if self.parent["base_sha256"] != snapshot_hashes(self.base_path):
                raise ValueError("Cached base snapshot does not match the adapter recipe")
            processor_path = adapter / "processor"

        self.processor = AutoProcessor.from_pretrained(processor_path, local_files_only=True, use_fast=True)
        quantization = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                                          bnb_4bit_use_double_quant=True,
                                          bnb_4bit_compute_dtype=torch.bfloat16)
        base = Qwen3VLForConditionalGeneration.from_pretrained(
            self.base_path, local_files_only=True, use_safetensors=True, quantization_config=quantization,
            device_map={"": 0}, dtype=torch.bfloat16, attn_implementation="sdpa",
        )
        if not base.is_loaded_in_4bit:
            raise RuntimeError("The base did not load with 4-bit weights")
        base.requires_grad_(False)
        self.model = base
        if adapter is not None:
            self.model = PeftModel.from_pretrained(base, adapter, is_trainable=training)
        elif training:
            self.model = get_peft_model(base, LoraConfig(
                r=config.get("lora_rank", 8), lora_alpha=config.get("lora_alpha", 16),
                lora_dropout=config.get("lora_dropout", .05), bias="none",
                task_type="CAUSAL_LM", target_modules=TARGET_MODULE,
            ))
        self.trainable = {name: param for name, param in self.model.named_parameters() if param.requires_grad}
        if training:
            expected_count = 4 * base.config.text_config.num_hidden_layers
            if (len(self.trainable) != expected_count or any(not re.fullmatch(
                TARGET_MODULE + r"\.lora_[AB]\.default\.weight", name
            ) for name in self.trainable)):
                raise RuntimeError(f"Unexpected trainable parameters: {list(self.trainable)}")
            self.model.train()
            self.model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
            # The frozen vision modules have no train-time behavior or recomputation requirements.
            base.model.visual.eval()
        else:
            self.model.eval()
        self.token_ids = None
        self.input_audit = None

    def _prepare(self, image):
        from PIL import Image, ImageOps

        image = ImageOps.exif_transpose(image).convert("RGB")
        # Retain the entire frame so a second face or missing region stays visible.
        image = ImageOps.contain(image, (self.size, self.size), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (self.size, self.size), (124, 124, 124))
        canvas.paste(image, ((self.size - image.width) // 2, (self.size - image.height) // 2))
        return canvas

    def _encode(self, image):
        canvas = self._prepare(image)
        messages = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": PROMPT}]}]
        prefix = self.processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        inputs = self.processor(text=[prefix], images=[canvas], return_tensors="pt", do_resize=False)
        token_id = self.processor.tokenizer.convert_tokens_to_ids(self.processor.image_token)
        count = int((inputs.input_ids == token_id).sum())
        grid = inputs.image_grid_thw
        if (grid.shape != (1, 3) or count <= 0 or count != int(grid.prod()) //
                self.processor.image_processor.merge_size ** 2):
            raise RuntimeError("Image placeholders do not match the processed visual grid")
        if self.token_ids is None:
            self._verify_codes(messages, canvas, inputs, count, token_id)
        return inputs.to("cuda:0")

    def _verify_codes(self, messages, image, prefix, count, image_token):
        ids = prefix.input_ids[0].tolist()
        tokens = {}
        for label, code in CODES.items():
            full_messages = messages + [{"role": "assistant", "content": code}]
            text = self.processor.apply_chat_template(full_messages, tokenize=False, add_generation_prompt=False)
            full = self.processor(text=[text], images=[image], return_tensors="pt", do_resize=False)
            answer = full.input_ids[0].tolist()
            if (answer[:len(ids)] != ids or len(answer) <= len(ids) or answer.count(image_token) != count
                    or not self.torch.equal(full.image_grid_thw, prefix.image_grid_thw)):
                raise RuntimeError(f"Prompt and answer context mismatch for {label}")
            first = answer[len(ids)]
            if self.processor.tokenizer.decode([first], clean_up_tokenization_spaces=False) != code:
                raise RuntimeError(f"Code {code} is not one token at the answer position")
            tokens[label] = first
        if len(set(tokens.values())) != len(LABELS):
            raise RuntimeError("Duplicate answer token IDs")
        if self.parent and tokens != self.parent["token_ids"]:
            raise RuntimeError("Token IDs differ from the saved adapter")
        self.token_ids = tokens
        self.input_audit = {"input_size": [self.size, self.size], "visual_grid_thw": prefix.image_grid_thw[0].tolist(),
                            "visual_tokens": count, "prompt_tokens": len(ids), "supervised_tokens_per_image": 1,
                            "answer_token_ids": tokens}

    def _logits(self, image):
        return self.model(**self._encode(image), use_cache=False, logits_to_keep=1).logits[:, -1, :].float()

    def loss(self, image, label):
        # The last prompt position predicts the first answer token. All earlier
        # prompt/image positions and the template's trailing EOS are ignored.
        logits = self._logits(image)
        target = self.torch.tensor([self.token_ids[label]], device=logits.device)
        return self.torch.nn.functional.cross_entropy(logits, target)

    def scores(self, image):
        with self.torch.inference_mode():
            logits = self._logits(image)
            tokens = [self.token_ids[label] for label in LABELS]
            scores = logits[0, tokens].softmax(dim=-1).tolist()
        if not all(math.isfinite(score) for score in scores):
            raise RuntimeError("Non-finite class scores")
        return dict(zip(LABELS, scores))


def _trainable_hash(parameters):
    digest = hashlib.sha256()
    for name, tensor in sorted(parameters.items()):
        digest.update(name.encode())
        digest.update(tensor.detach().float().cpu().contiguous().numpy().tobytes())
    return digest.hexdigest()


def _train(records, data_root, output_dir, *, model, revision, seed, parent, config, stage):
    import torch
    from transformers import set_seed

    if output_dir.exists():
        raise FileExistsError(output_dir)
    if not records or any(row.get("split") != "train" or row.get("qc") != "pass"
                          or row.get("verified_label") not in LABELS for row in records):
        raise ValueError("Training only accepts verified train rows")
    grad_accum = int(config.get("grad_accum", 8))
    fixed_steps = config.get("optimizer_steps")
    if grad_accum < 1 or (fixed_steps is not None and int(fixed_steps) < 1):
        raise ValueError("Accumulation and optimization steps must be positive")
    exposures = len(records) if fixed_steps is None else int(fixed_steps) * grad_accum
    steps = math.ceil(exposures / grad_accum)
    set_seed(seed)
    stage[0] = "nf4-backward-preflight"
    check_cuda(backward=True)
    stage[0] = "load-nf4"
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats(0)
    load_start = time.perf_counter()
    classifier = Classifier(model, revision, config=config, adapter=parent, training=True)
    base_hash = snapshot_hashes(classifier.base_path)
    load_seconds = time.perf_counter() - load_start
    before = _trainable_hash(classifier.trainable)
    print(json.dumps({"trainable_parameters": {name: p.numel() for name, p in classifier.trainable.items()}}), flush=True)
    optimizer = torch.optim.AdamW(classifier.trainable.values(), lr=float(config.get("learning_rate", 1e-4)))
    warmup_steps = math.ceil(0.05 * steps)

    def lr_multiplier(step):
        if step < warmup_steps:
            return (step + 1) / warmup_steps
        return (steps - step) / max(1, steps - warmup_steps)

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_multiplier)
    frozen = [(param, param._version) for param in classifier.model.parameters() if not param.requires_grad]
    rng = random.Random(seed)
    order = []
    while len(order) < exposures:
        epoch = list(range(len(records)))
        rng.shuffle(epoch)
        order.extend(epoch[:exposures - len(order)])
    stage[0] = "encode-and-first-backward"
    start = time.perf_counter()
    active_start = torch.cuda.Event(enable_timing=True)
    active_end = torch.cuda.Event(enable_timing=True)
    active_start.record()
    loss_log = []
    for step, offset in enumerate(range(0, exposures, grad_accum), start=1):
        batch = order[offset:offset + grad_accum]
        optimizer.zero_grad(set_to_none=True)
        batch_loss = torch.zeros((), device="cuda:0")
        for index in batch:
            row = records[index]
            loss = classifier.loss(row_image(data_root, row), row["verified_label"])
            (loss / len(batch)).backward()
            if stage[0] == "encode-and-first-backward":
                if not any(param.grad is not None and torch.count_nonzero(param.grad).item()
                           for param in classifier.trainable.values()):
                    raise RuntimeError("No LoRA gradient reached the first supervised token")
                print(json.dumps(classifier.input_audit), flush=True)
                stage[0] = "optimize"
            batch_loss += loss.detach()
        torch.nn.utils.clip_grad_norm_(classifier.trainable.values(), 1.0, error_if_nonfinite=True)
        optimizer.step()
        scheduler.step()
        loss_log.append((batch_loss / len(batch)).item())
        if step == 1 or step == steps or step % 10 == 0:
            print(f"step {step}/{steps}: loss={loss_log[-1]:.5f}", flush=True)
    active_end.record()
    torch.cuda.synchronize()
    seconds = time.perf_counter() - start
    after = _trainable_hash(classifier.trainable)
    if before == after or any(param.grad is not None or param._version != version for param, version in frozen):
        raise RuntimeError("Expected adapter updates with all frozen parameters unchanged")
    stats = {"optimizer_steps": steps, "sample_exposures": exposures, "gpu_seconds": active_start.elapsed_time(active_end) / 1000,
             "wall_seconds": seconds, "load_seconds": load_seconds, "images_per_second": exposures / seconds,
             "peak_allocated_bytes": torch.cuda.max_memory_allocated(0), "peak_reserved_bytes": torch.cuda.max_memory_reserved(0),
             "gpu": classifier.gpu, "unique_training_rows": len({row['id'] for row in records}),
             "seed": seed, "loss_by_step": loss_log,
             "adapter_before_sha256": before, "adapter_after_sha256": after, "frozen_parameters_unchanged": True,
             "trainable_parameters": {name: param.numel() for name, param in classifier.trainable.items()},
             "input_audit": classifier.input_audit}
    recipe = {"schema": 1, "model": model, "revision": revision, "size": classifier.size, "backend": BACKEND,
              "prompt": PROMPT, "codes": CODES, "token_ids": classifier.token_ids, "base_sha256": base_hash,
              "backend_versions": classifier.backend_versions,
              "parent_weights_sha256": file_sha(Path(parent) / "adapter_model.safetensors") if parent else None}
    stage[0] = "save-adapter"
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_dir.parent) as folder:
        staged = Path(folder) / "adapter"
        classifier.model.save_pretrained(staged, safe_serialization=True, save_embedding_layers=False)
        classifier.processor.save_pretrained(staged / "processor")
        json_write(staged / "recipe.json", recipe)
        json_write(staged / "training.json", stats)
        (staged / "runtime-lock.txt").write_text("\n".join(packages()) + "\n", encoding="utf-8")
        staged.rename(output_dir)
    return stats


def train(records, data_root, output_dir, *, model, revision, seed, parent, config):
    import torch

    output_dir = Path(output_dir)
    stage = ["validate"]
    failure_path = output_dir.with_name(output_dir.name + ".failure.json")
    try:
        result = _train(records, data_root, output_dir, model=model, revision=revision, seed=seed,
                        parent=parent, config=config, stage=stage)
        failure_path.unlink(missing_ok=True)
        return result
    except Exception as exc:
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        json_write(failure_path, {
            "stage": stage[0], "error": type(exc).__name__, "message": str(exc), "size": config.get("size", 256),
            "peak_allocated_bytes": torch.cuda.max_memory_allocated(0) if torch.cuda.is_initialized() else None,
        })
        raise
    finally:
        gc.collect()
        torch.cuda.empty_cache()


def predict(records, data_root, *, model, revision, adapter, config):
    classifier = Classifier(model, revision, config=config, adapter=adapter)
    try:
        return [classifier.scores(row_image(data_root, row)) for row in records]
    finally:
        torch = classifier.torch
        del classifier
        gc.collect()
        torch.cuda.empty_cache()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default=BASE_REVISION)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("download")
    actions.add_parser("cuda-check")
    smoke = actions.add_parser("smoke")
    smoke.add_argument("--data-root", type=Path, required=True)
    smoke.add_argument("--output", type=Path, required=True)
    smoke.add_argument("--size", type=int, default=256)
    smoke.add_argument("--steps", type=int, choices=range(10, 21), default=10, metavar="10-20")
    probe = actions.add_parser("probe")
    probe.add_argument("--adapter", type=Path, required=True)
    probe.add_argument("--image", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "download":
        print(snapshot(BASE_MODEL, args.revision, download=True))
    elif args.action == "cuda-check":
        print(json.dumps(check_cuda(backward=True)))
    elif args.action == "smoke":
        from .data import load_manifest

        rows = load_manifest(args.data_root / "initial" / "train.jsonl")[:64]
        if len(rows) != 64:
            raise ValueError("The smoke run requires at least 64 verified training images")
        train(rows, args.data_root, args.output, model=BASE_MODEL, revision=args.revision,
              seed=4217, parent=None, config={"size": args.size, "optimizer_steps": args.steps})
    else:
        recipe = json.loads((args.adapter / "recipe.json").read_text(encoding="utf-8"))
        classifier = Classifier(BASE_MODEL, args.revision, config=recipe, adapter=args.adapter)
        print(json.dumps(classifier.scores(decode_image(args.image))))


if __name__ == "__main__":
    main()
