"""Image preparation, matching Baidu's reference scripts. Standard library and Pillow only."""

import base64
import io

from PIL import Image, ImageOps

MODEL_SIZE = 2048          # the model sees one padded square of this size
CANVAS = 1024              # the model draws on a square canvas of this size
PAD_GRAY = (127, 127, 127)
PROMPT = "<image> SVG:"
LLAMA_PROMPT = " SVG:"     # the same for llama.cpp, which puts the image in front of the text itself


def flatten_alpha(image):
    """Composite transparent pixels onto white so they do not turn black."""
    if image.mode not in ("RGBA", "LA", "PA") and "transparency" not in image.info:
        return image.convert("RGB")
    rgba = image.convert("RGBA")
    white = Image.new("RGB", rgba.size, (255, 255, 255))
    white.paste(rgba, mask=rgba.getchannel("A"))
    return white


def load(path):
    """Open an image upright and opaque."""
    with Image.open(path) as image:
        return flatten_alpha(ImageOps.exif_transpose(image))


def pad(image, size=MODEL_SIZE):
    """Scale an image to fit a gray square, as the model expects."""
    return ImageOps.pad(image, (size, size), method=Image.Resampling.BICUBIC, color=PAD_GRAY)


def prepare(path, size=MODEL_SIZE):
    """Load and pad in one step."""
    return pad(load(path), size)


def content_box(width, height, canvas=CANVAS):
    """Where a width x height image sits inside the padded square canvas: (x, y, w, h)."""
    scale = canvas / max(width, height)
    box_w, box_h = width * scale, height * scale
    return ((canvas - box_w) / 2, (canvas - box_h) / 2, box_w, box_h)


def data_url(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
