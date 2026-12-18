# Third-party code and weights

Nothing in `unlimited-svg/` is committed. `./install.sh` downloads the weights
at the pinned revision into `unlimited-svg/model/`. By hand:

```sh
.venv-vllm/bin/hf download baidu/Unlimited-SVG \
  --revision b639846504cd82058351bd2db65da17c4a848b6c \
  --exclude "assets/*" --local-dir third_party/unlimited-svg/model
```

UnlimitedSVG-UI needs only the weights. Baidu's code repository is useful for reading
how the model is meant to be run, and is not needed to run it:

```sh
git clone https://github.com/baidu/Unlimited-SVG third_party/unlimited-svg/repo
git -C third_party/unlimited-svg/repo checkout ce85aa4c17bd2f2fa52a6f0e1d862223bbe407cb
```

Loading the model executes the Python files in `unlimited-svg/model/`
(`trust_remote_code`). They were read at the revision above. Read them again
before moving the pin.

Do not call the model's `infer()` with `save_results=True`: that path runs
`eval()` on model output.
