"""Benchmark worker for the vLLM path. Start the server first (see bench/README.md), then:

    .venv-vllm/bin/python bench/run_vllm.py --out bench/out/vllm

Sends every image under bench/images/<category>/ to the local vLLM server and
records time, tokens and GPU memory per image in <out>/metrics.json. Images
already in metrics.json are skipped, so an interrupted run can be resumed.
"""

import argparse
import base64
import io
import subprocess
import time
from pathlib import Path

from openai import OpenAI

from common import LLAMA_PROMPT, PROMPT, Results, classify, list_images, looping, prepare, save_output

ROOT = Path(__file__).resolve().parent.parent
LOOP_CHECK_EVERY = 64
LOOP_WINDOW = 16000


def gpu_used_mb():
    """Whole-GPU memory in use, from nvidia-smi. vLLM reserves its share up front."""
    try:
        text = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout
        return int(text.splitlines()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def data_url(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def generate(client, model, url, temperature, max_tokens, prompt=PROMPT):
    """Stream one completion. Returns text, token count, time of first token, looped flag."""
    pieces, chunks, tokens, first, looped = [], 0, None, None, False
    with client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": url}},
            {"type": "text", "text": prompt},
        ]}],
        temperature=temperature, top_p=1, max_tokens=max_tokens, stream=True,
        stream_options={"include_usage": True},
        extra_body={"top_k": 0, "min_p": 0, "repetition_penalty": 1},
    ) as stream:
        for chunk in stream:
            if chunk.usage:
                tokens = chunk.usage.completion_tokens
            if not chunk.choices or not chunk.choices[0].delta.content:
                continue
            if first is None:
                first = time.perf_counter()
            pieces.append(chunk.choices[0].delta.content)
            chunks += 1
            if chunks % LOOP_CHECK_EVERY == 0:
                if looping("".join(pieces[-LOOP_WINDOW:])):
                    looped = True
                    break  # leaving the block closes the stream, which stops generation
    return "".join(pieces), tokens if tokens is not None else chunks, first, looped


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:10000/v1")
    parser.add_argument("--model", default="Unlimited-SVG")
    parser.add_argument("--images", default=ROOT / "bench/images")
    parser.add_argument("--out", required=True)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=30000)
    parser.add_argument("--only", help="run only images whose category/name contains this text")
    parser.add_argument("--llama", action="store_true", help="the server is llama.cpp's llama-server, not vLLM")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = Results(out_dir, {
        "path": "llama.cpp" if args.llama else "vllm", "temperature": args.temperature, "max_new_tokens": args.max_tokens,
    })
    client = OpenAI(base_url=args.base_url, api_key="EMPTY", timeout=6000)

    for category, path in list_images(args.images):
        key = f"{category}/{path.name}"
        if results.done(key) or (args.only and args.only not in key):
            continue
        url = data_url(prepare(path))
        begin = time.perf_counter()
        raw, tokens, first, looped = generate(client, args.model, url, args.temperature, args.max_tokens,
                                              LLAMA_PROMPT if args.llama else PROMPT)
        end = time.perf_counter()
        decode_seconds = end - first if first else 0
        record = {
            "image": key,
            "status": classify(raw, tokens, args.max_tokens, looped),
            "seconds": round(end - begin, 2),
            "first_token_seconds": round(first - begin, 2) if first else None,
            "tokens": tokens,
            "tokens_per_second": round((tokens - 1) / decode_seconds, 1) if decode_seconds > 0 else None,
            "peak_gpu_mb": gpu_used_mb(),
        }
        save_output(out_dir, category, path.stem, raw)
        results.add(record)
        print(record, flush=True)


if __name__ == "__main__":
    main()
