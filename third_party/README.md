# Third-party code and weights

Nothing in `unlimited-svg/` is committed. Fetch it at the pinned revisions:

```sh
git clone https://github.com/baidu/Unlimited-SVG third_party/unlimited-svg/repo
git -C third_party/unlimited-svg/repo checkout ce85aa4c17bd2f2fa52a6f0e1d862223bbe407cb

uvx --from huggingface_hub hf download baidu/Unlimited-SVG \
  --revision b639846504cd82058351bd2db65da17c4a848b6c \
  --exclude "assets/*" --local-dir third_party/unlimited-svg/model
```

Loading the model executes the Python files in `unlimited-svg/model/`
(`trust_remote_code`). They were read at the revision above. Read them again
before moving the pin.

Do not call the model's `infer()` with `save_results=True`: that path runs
`eval()` on model output.
