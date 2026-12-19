# Models

The conversion model lives here: in `unlimited-svg/` for vLLM, or in
`unlimited-svg-gguf/` for llama.cpp. Nothing but this page is committed. `./start.sh` asks to download it when it is missing.

## For vLLM

The original weights come from
[our mirror](https://huggingface.co/AEmotionStudio/Unlimited-SVG), an unmodified
copy of [baidu/Unlimited-SVG](https://huggingface.co/baidu/Unlimited-SVG) at
revision `b639846504cd82058351bd2db65da17c4a848b6c`. By hand:

```sh
.venv-vllm/bin/hf download AEmotionStudio/Unlimited-SVG \
  --revision de8e4f693ec8ba851175cccee33ecf83150e51b9 \
  --local-dir models/unlimited-svg
```

Files you put there yourself are used as they are.

## For llama.cpp

Two files converted from those same weights, from
[AEmotionStudio/Unlimited-SVG-GGUF](https://huggingface.co/AEmotionStudio/Unlimited-SVG-GGUF):
the decoder in 8-bit (3.1 GB) and the image encoder in 16-bit (0.9 GB). Their
checksums are in `src/unlimitedsvg_ui/runner.py`. They need
[our build of llama.cpp](https://github.com/AEmotionStudio/llama.cpp-unlimited-svg);
the official one cannot run this model yet. They contain no code.

A 4-bit decoder was tried and dropped: it broke three of four dense diagrams
and still needed more than a 6 GB card has.

## Baidu's code

UnlimitedSVG-UI needs only the weights. Baidu's code repository is useful for reading
how the model is meant to be run, and is not needed to run it:

```sh
git clone https://github.com/baidu/Unlimited-SVG third_party/unlimited-svg/repo
git -C third_party/unlimited-svg/repo checkout ce85aa4c17bd2f2fa52a6f0e1d862223bbe407cb
```

Loading the model executes the Python files in `unlimited-svg/`
(`trust_remote_code`). They were read at the revision above. Read them again
before moving the pin.

Do not call the model's `infer()` with `save_results=True`: that path runs
`eval()` on model output.
