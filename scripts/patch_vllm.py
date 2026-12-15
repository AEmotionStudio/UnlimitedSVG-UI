"""Set vLLM's DeepSeek-OCR image processor to 2048 x 2048 without tiling, as Unlimited-SVG needs.

Run it with the vLLM environment's own Python, once after installing vLLM and again after any reinstall:

    ~/.local/share/usvg/venv-svg-vllm/bin/python scripts/patch_vllm.py

Taken from Baidu's Unlimited-SVG README (MIT licence, Copyright (c) 2026 Baidu).
"""

import re
import sysconfig
from pathlib import Path

path = Path(sysconfig.get_path("purelib")) / "vllm/transformers_utils/processors/deepseek_ocr.py"
if not path.exists():
    raise SystemExit(f"vLLM is not installed in this Python ({path} is missing). Run this with the vLLM environment's python.")
source = path.read_text()
for name, value in {"BASE_SIZE": 2048, "IMAGE_SIZE": 2048, "CROP_MODE": False}.items():
    source, count = re.subn(rf"^{name} = .+$", f"{name} = {value}", source, flags=re.M)
    if count != 1:
        raise SystemExit(f"Cannot configure {name} in {path}; this vLLM version is not the pinned one.")
temporary = path.with_suffix(".py.tmp")
temporary.write_text(source)
temporary.replace(path)
print(f"Patched {path}")
