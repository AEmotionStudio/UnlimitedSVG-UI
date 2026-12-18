"""Turn clean digital images into editable SVG with Baidu's Unlimited-SVG model."""

import os

# ONNX Runtime, which reads text in images for the text check, reports its use to Microsoft unless told not to
# before it loads. Nothing here may leave the machine. This also keeps its device id out of ~/.cache.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

__version__ = "0.1.0"
