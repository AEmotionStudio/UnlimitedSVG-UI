"""Generate harder benchmark images with a local ComfyUI (Qwen Image 2.1 + turbo LoRA).

    python3 bench/make_generated.py            # all prompts
    python3 bench/make_generated.py --only logo

Needs ComfyUI running on 127.0.0.1:8188 with the models named below. Writes
bench/images/<category>/gen_<name>.png. Existing files are kept, so a run can
be resumed. These images have no source SVG: they test looks and structure,
not text recall. Standard library only.
"""

import argparse
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

BENCH = Path(__file__).resolve().parent
SERVER = "http://127.0.0.1:8188"
UNET = "qwen_image_2.1_int8_convrot.safetensors"
TURBO_LORA = "Qwen2.1/qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors"
TEXT_ENCODER = "qwen3vl_8b_int8_convrot.safetensors"
VAE = "qwen_image_2.1_vae_bf16.safetensors"
STEPS = 8

# (category, name, prompt). Chosen to be harder than the seed set: photographed
# whiteboards and paper, slide screenshots, textured logos, dense icon sheets.
PROMPTS = [
    ("diagrams", "whiteboard_flow",
     "A photo of an office whiteboard with a hand-drawn flowchart in blue and red marker: boxes labelled "
     "\"Idea\", \"Prototype\", \"Test\", \"Launch\" connected by arrows, a diamond labelled \"Works?\" with "
     "\"yes\" and \"no\" branches. Slight glare, slightly angled view, marker tray at the bottom."),
    ("diagrams", "slide_process",
     "A clean presentation slide screenshot titled \"Onboarding process\" showing five rounded coloured boxes "
     "in a row connected by arrows, labelled \"Sign up\", \"Verify email\", \"Create profile\", \"Invite team\", "
     "\"Start project\". White background, sans-serif font, small footer text \"Confidential\"."),
    ("diagrams", "paper_network",
     "A phone photo of a network diagram drawn in black pen on lined notebook paper: a cloud labelled "
     "\"Internet\", a box labelled \"Router\", a box labelled \"Switch\", and three small computers labelled "
     "\"PC 1\", \"PC 2\", \"Printer\", joined by straight lines. Soft shadow across the page."),
    ("diagrams", "cloud_architecture",
     "A technical architecture diagram on a white background: icons and labelled boxes for \"Users\", "
     "\"Load balancer\", \"Web servers\", \"Cache\", \"Database\", \"Object storage\", grouped inside a dashed "
     "rectangle labelled \"Region A\", with arrows between them. Flat colours, crisp lines."),
    ("charts", "infographic_bars",
     "A flat infographic bar chart titled \"Coffee consumption by country\" with six horizontal bars in "
     "different colours, country names on the left (\"Finland\", \"Norway\", \"Iceland\", \"Denmark\", "
     "\"Netherlands\", \"Sweden\") and a value at the end of each bar. Light beige background."),
    ("charts", "slide_line",
     "A screenshot of a dashboard card with a line chart titled \"Weekly active users\": two smooth lines, "
     "one teal and one orange, a light grid, x-axis labels \"Mon\" to \"Sun\", y-axis from 0 to 500, and a "
     "legend reading \"2025\" and \"2026\". White card on a pale grey background."),
    ("charts", "donut",
     "A flat donut chart infographic titled \"Budget split\" with four segments in blue, green, yellow and "
     "red, each with a percentage label, and a legend on the right listing \"Rent\", \"Food\", \"Travel\", "
     "\"Savings\". White background."),
    ("logos", "coffee",
     "A logo for a coffee shop called \"Blue Heron Coffee\": a stylised heron in two shades of blue inside a "
     "circle, with the name in bold serif lettering below. Flat vector style, white background."),
    ("logos", "startup",
     "A modern tech startup logo: an abstract orange and purple orbit shape made of two overlapping rings "
     "next to the word \"Orbit Labs\" in a clean geometric sans-serif. Flat colours, white background."),
    ("logos", "vintage_badge",
     "A vintage round badge logo for \"North Ridge Brewing Co.\" with mountains, hops, a banner reading "
     "\"Since 1994\", in dark green and cream, with a subtle distressed print texture."),
    ("icons", "icon_sheet",
     "A sheet of nine flat line icons in a three by three grid on a white background: camera, calendar, "
     "bell, heart, map pin, shopping cart, lock, cloud, user. Consistent thick dark outlines, rounded corners."),
    ("icons", "app_icon",
     "A single mobile app icon: a rounded square with a blue to violet gradient and a white paper plane "
     "symbol in the centre, with a soft drop shadow, on a light grey background."),
    ("illustrations", "city_flat",
     "A flat vector illustration of a city skyline at sunset: simple geometric buildings in navy and purple, "
     "an orange sun, a few clouds, a bridge and a river in the foreground. Limited palette, no outlines."),
    ("illustrations", "isometric_desk",
     "An isometric vector illustration of a home office desk: a laptop, a desk lamp, a potted plant, a mug "
     "and a stack of books, in pastel colours on a plain light background."),
    ("illustrations", "fox_sticker",
     "A cute cartoon fox sticker with a thick white border and bold black outlines, flat orange and cream "
     "colours, sitting and waving, on a pale blue background."),
    ("sketches", "pencil_bicycle",
     "A pencil sketch of a bicycle on slightly textured white paper, loose confident lines with light "
     "shading, photographed from above."),
    ("sketches", "napkin_wireframe",
     "A rough ballpoint pen sketch of a mobile app wireframe on a paper napkin: a phone outline with a header "
     "bar, a search box, three list rows with small squares, and a round button, with scribbled labels."),
]


def workflow(prompt, seed, prefix):
    """Minimal text-to-image graph in ComfyUI API format, without the prompt enhancer."""
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": UNET, "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly",
              "inputs": {"model": ["1", 0], "lora_name": TURBO_LORA, "strength_model": 1.0}},
        "3": {"class_type": "QwenImage21Cache", "inputs": {"model": ["2", 0], "device": "auto", "dtype": "default"}},
        "4": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": TEXT_ENCODER, "type": "qwen_image", "device": "default"}},
        "5": {"class_type": "TextEncodeQwenImage21",
              "inputs": {"clip": ["4", 0], "prompt": prompt, "negative_prompt": "", "resolution": 1024}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": VAE}},
        "7": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
        "8": {"class_type": "KSampler",
              "inputs": {"model": ["3", 0], "positive": ["5", 0], "negative": ["5", 1], "latent_image": ["7", 0],
                         "seed": seed, "steps": STEPS, "cfg": 1.0, "sampler_name": "euler",
                         "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["6", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": prefix}},
    }


def call(path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(SERVER + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def generate(prompt, seed, prefix, timeout=900):
    """Queue one image and return its bytes."""
    try:
        prompt_id = call("/prompt", {"prompt": workflow(prompt, seed, prefix)})["prompt_id"]
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"ComfyUI rejected the workflow: {error.read().decode()[:1500]}") from error
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        entry = call(f"/history/{prompt_id}").get(prompt_id)
        if entry:
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise RuntimeError(f"ComfyUI failed: {json.dumps(status.get('messages'))[-1500:]}")
            images = [image for output in entry.get("outputs", {}).values() for image in output.get("images", [])]
            if images:
                query = urllib.parse.urlencode({key: images[0][key] for key in ("filename", "subfolder", "type")})
                with urllib.request.urlopen(f"{SERVER}/view?{query}", timeout=60) as response:
                    return response.read()
        time.sleep(2)
    raise TimeoutError(f"no image after {timeout} s")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="generate only images whose category/name contains this text")
    parser.add_argument("--seed", type=int, default=20261213)
    args = parser.parse_args()

    for index, (category, name, prompt) in enumerate(PROMPTS):
        target = BENCH / "images" / category / f"gen_{name}.png"
        if target.exists() or (args.only and args.only not in f"{category}/{name}"):
            continue
        started = time.perf_counter()
        data = generate(prompt, args.seed + index, f"usvg_bench/{category}_{name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        print(f"{category}/gen_{name}.png  {time.perf_counter() - started:.0f} s", flush=True)


if __name__ == "__main__":
    main()
