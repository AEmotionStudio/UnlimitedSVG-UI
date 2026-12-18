# Models

The conversion model lives here, in `unlimited-svg/`. Nothing but this page is
committed. `./start.sh` asks to download it when it is missing. It comes from
[our mirror](https://huggingface.co/AEmotionStudio/Unlimited-SVG), an unmodified
copy of [baidu/Unlimited-SVG](https://huggingface.co/baidu/Unlimited-SVG) at
revision `b639846504cd82058351bd2db65da17c4a848b6c`. By hand:

```sh
.venv-vllm/bin/hf download AEmotionStudio/Unlimited-SVG \
  --revision de8e4f693ec8ba851175cccee33ecf83150e51b9 \
  --local-dir models/unlimited-svg
```

Files you put there yourself are used as they are.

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
