"""Benchmark worker for the transformers path. Run with .venv-svg-hf:

    .venv-svg-hf/bin/python bench/run_hf.py --out bench/out/hf

Loads the model once, converts every image under bench/images/<category>/, and
records time, tokens and GPU memory per image in <out>/metrics.json. Images
already in metrics.json are skipped, so an interrupted run can be resumed.
"""

import argparse
import sys
import tempfile
import time
from pathlib import Path

import torch
from accelerate import init_empty_weights
from safetensors.torch import load_file
from transformers import AutoConfig, AutoTokenizer, StoppingCriteria, StoppingCriteriaList
from transformers.dynamic_module_utils import get_class_from_dynamic_module

from common import MODEL_SIZE, PROMPT, Results, classify, list_images, prepare, save_output, tail_period

ROOT = Path(__file__).resolve().parent.parent
LOOP_CHECK_EVERY = 64
LOOP_WINDOW = 4000


class Probe(StoppingCriteria):
    """Times the first token and stops generation when the output starts repeating."""

    def reset(self, prompt_len):
        self.prompt_len = prompt_len
        self.first_token_at = None
        self.steps = 0
        self.looped = False
        self.tokens = 0

    def __call__(self, input_ids, scores, **kwargs):
        if self.first_token_at is None:
            self.first_token_at = time.perf_counter()
        self.steps += 1
        if self.steps % LOOP_CHECK_EVERY == 0:
            generated = input_ids[0, self.prompt_len:][-LOOP_WINDOW:].tolist()
            self.looped = tail_period(generated) is not None
        return torch.full((input_ids.shape[0],), self.looped, dtype=torch.bool, device=input_ids.device)


def load_model(model_dir):
    """Load tokenizer and model from a local directory, with the weights going straight to the GPU.

    Baidu's infer_hf.py is not used as written: the weights file has no metadata, so
    its fallback builds the model in 32-bit floats in RAM (about 13 GB) on top of a
    full copy of the weights (about 7 GB). That exhausted system memory here. This
    builds the model without allocating weights, then reads the file onto the GPU.
    """
    tokenizer = AutoTokenizer.from_pretrained(model_dir, trust_remote_code=True)
    config = AutoConfig.from_pretrained(model_dir, trust_remote_code=True)
    config._attn_implementation = "eager"
    model_class = get_class_from_dynamic_module(config.auto_map["AutoModel"], model_dir)
    with init_empty_weights():
        model = model_class(config)
    weights = sorted(Path(model_dir).glob("model*.safetensors"))
    state = {}
    for shard in weights:
        state.update(load_file(shard, device="cuda"))
    problems = model.load_state_dict(state, strict=False, assign=True)
    del state
    # position_ids is a fixed index table the model builds itself; it is not in the file.
    missing = [key for key in problems.missing_keys if not key.endswith("position_ids")]
    if missing or problems.unexpected_keys:
        raise RuntimeError(f"weights do not match the model: missing {missing}, "
                           f"unexpected {problems.unexpected_keys}")
    return tokenizer, model.eval().cuda()


def patch_vision_attention(model, rows_per_chunk=8):
    """Make the vision encoder's global attention fit in 12 GB of GPU memory.

    At 2048 x 2048 the encoder attends over 16,384 patches, and the model's own
    code builds the full 12 x 16,384 x 16,384 position-bias table at once (about
    6.4 GB, plus as much again for the attention itself). This computes the same
    attention a few image rows at a time. The arithmetic is unchanged; only the
    peak memory differs. Windowed blocks are small and are left alone.
    """
    attention_class = next(
        type(module) for module in model.modules()
        if type(module).__name__ == "Attention" and hasattr(module, "rel_pos_h")
    )
    encoder_module = sys.modules[attention_class.__module__]
    original = attention_class.forward

    def forward(self, x):
        batch, height, width, _ = x.shape
        count = height * width
        if not self.use_rel_pos or count <= 4096:
            return original(self, x)
        heads = self.num_heads
        qkv = self.qkv(x).reshape(batch, count, 3, heads, -1).permute(2, 0, 3, 1, 4)
        q, k, v = qkv.reshape(3, batch * heads, count, -1).unbind(0)
        rel_h_table = encoder_module.get_rel_pos(height, height, self.rel_pos_h)
        rel_w_table = encoder_module.get_rel_pos(width, width, self.rel_pos_w)
        k = k.view(batch, heads, count, -1)
        v = v.view(batch, heads, count, -1)
        pieces = []
        step = rows_per_chunk * width
        for start in range(0, count, step):
            index = torch.arange(start, min(start + step, count), device=x.device)
            q_part = q[:, start:start + step]
            rel_h = torch.einsum("bqc,qkc->bqk", q_part, rel_h_table[index // width])
            rel_w = torch.einsum("bqc,qkc->bqk", q_part, rel_w_table[index % width])
            bias = (rel_h.unsqueeze(-1) + rel_w.unsqueeze(-2)).view(batch, heads, len(index), count)
            pieces.append(torch.nn.functional.scaled_dot_product_attention(
                q_part.reshape(batch, heads, len(index), -1), k, v, attn_mask=bias))
            del bias, rel_h, rel_w
        out = torch.cat(pieces, dim=2)
        out = out.view(batch, heads, height, width, -1).permute(0, 2, 3, 1, 4).reshape(batch, height, width, -1)
        return self.proj(out)

    attention_class.forward = forward
    return attention_class, original


def install_generate(model, probe, temperature, max_new_tokens):
    """Replace the settings hard-coded in the model's infer() with ours."""
    original = model.generate

    def generate(*args, **kwargs):
        kwargs.pop("temperature", None)
        kwargs.update(
            max_new_tokens=max_new_tokens, no_repeat_ngram_size=0, repetition_penalty=1,
            do_sample=temperature > 0, stopping_criteria=StoppingCriteriaList([probe]),
        )
        if temperature > 0:
            kwargs["temperature"] = temperature
        probe.reset(args[0].shape[1])
        output = original(*args, **kwargs)
        probe.tokens = output.shape[1] - args[0].shape[1]
        return output

    model.generate = generate


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model-dir", default=ROOT / "third_party/unlimited-svg/model")
    parser.add_argument("--images", default=ROOT / "bench/images")
    parser.add_argument("--out", required=True)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-new-tokens", type=int, default=30000)
    parser.add_argument("--only", help="run only images whose category/name contains this text")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = Results(out_dir, {
        "path": "transformers", "temperature": args.temperature,
        "max_new_tokens": args.max_new_tokens, "gpu": torch.cuda.get_device_name(0),
    })

    started = time.perf_counter()
    tokenizer, model = load_model(str(args.model_dir))
    patch_vision_attention(model)
    probe = Probe()
    install_generate(model, probe, args.temperature, args.max_new_tokens)
    weights_mb = torch.cuda.memory_allocated() / 2**20
    print(f"model loaded in {time.perf_counter() - started:.1f}s, {weights_mb:.0f} MiB on GPU", flush=True)

    for category, path in list_images(args.images):
        key = f"{category}/{path.name}"
        if results.done(key) or (args.only and args.only not in key):
            continue
        torch.cuda.reset_peak_memory_stats()
        with tempfile.TemporaryDirectory() as work:
            prepared = Path(work) / "input.png"
            prepare(path).save(prepared)
            begin = time.perf_counter()
            with torch.inference_mode():
                # eval_mode=True returns the text and skips the model's save_results path.
                raw = model.infer(
                    tokenizer, prompt=PROMPT, image_file=str(prepared), output_path=work,
                    base_size=MODEL_SIZE, image_size=MODEL_SIZE, crop_mode=False, eval_mode=True,
                )
            torch.cuda.synchronize()
            end = time.perf_counter()

        decode_seconds = end - probe.first_token_at
        record = {
            "image": key,
            "status": classify(raw, probe.tokens, args.max_new_tokens, probe.looped),
            "seconds": round(end - begin, 2),
            "first_token_seconds": round(probe.first_token_at - begin, 2),
            "tokens": probe.tokens,
            "tokens_per_second": round((probe.tokens - 1) / decode_seconds, 1) if decode_seconds > 0 else None,
            "peak_gpu_mb": round(torch.cuda.max_memory_allocated() / 2**20),
            "peak_gpu_reserved_mb": round(torch.cuda.max_memory_reserved() / 2**20),
        }
        save_output(out_dir, category, path.stem, raw)
        results.add(record)
        print(record, flush=True)


if __name__ == "__main__":
    main()
