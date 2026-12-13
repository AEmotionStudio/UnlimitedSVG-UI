"""Convert one image to SVG: generate, watch for loops, repair, score, retry, clean."""

import time
from dataclasses import asdict, dataclass, field

from PIL import Image

from .clean import clean as clean_svg
from .clean import crop_to_content
from .engine import MAX_TOKENS
from .loops import looping
from .prepare import load
from .repair import recover
from .score import GRID, Score, compare

# First attempt is greedy, as Baidu recommends for diagrams and charts. Retries
# raise the temperature, which is what gets the model out of a loop.
TEMPERATURES = (0.0, 0.5, 0.7)
ACCEPT = 0.75        # below this similarity an intact result is still retried
MINOR = 2            # an intact result with at most this many differing areas is accepted at once
CHECK = 0.90         # below this similarity the result is returned with a warning
LOOP_CHECK_EVERY = 48


@dataclass
class Attempt:
    temperature: float
    status: str               # ok, looped, truncated or invalid
    seconds: float
    tokens: int | None
    repaired: bool = False
    ssim: float | None = None


@dataclass
class Result:
    svg: str | None
    ssim: float | None = None
    flagged: list = field(default_factory=list)
    attempts: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    score: Score | None = None
    image_size: tuple | None = None

    @property
    def ok(self):
        return self.svg is not None

    def summary(self):
        """Plain data for JSON output (no images)."""
        return {
            "ok": self.ok, "ssim": self.ssim, "flagged_cells": self.flagged,
            "attempts": [asdict(attempt) for attempt in self.attempts],
            "notes": self.notes, "warnings": self.warnings,
        }


def _generate(engine, image, temperature, max_tokens, on_text):
    """Run one generation. Returns (raw text, status, tokens, seconds)."""
    pieces, looped = [], False
    started = time.perf_counter()
    stream = engine.stream(image, temperature=temperature, max_tokens=max_tokens)
    try:
        for count, piece in enumerate(stream, 1):
            pieces.append(piece)
            if on_text and count % 8 == 0:
                on_text("".join(pieces))
            if count % LOOP_CHECK_EVERY == 0 and looping("".join(pieces)):
                looped = True
                break
    finally:
        stream.close()   # ends generation on the server when we stop early
    raw = "".join(pieces)
    if on_text:
        on_text(raw)
    tokens = engine.last_tokens
    if looped:
        status = "looped"
    elif tokens is not None and tokens >= max_tokens:
        status = "truncated"
    else:
        status = "ok"
    return raw, status, tokens, round(time.perf_counter() - started, 2)


def convert(source, engine, temperatures=TEMPERATURES, clean=True, max_tokens=MAX_TOKENS,
            on_text=None, on_attempt=None):
    """Convert an image (a path or a PIL image) to SVG.

    on_text receives the raw text so far, for live preview. on_attempt receives
    each finished Attempt. An attempt that finishes intact and matches the input
    is accepted at once; otherwise the next temperature is tried and the best
    attempt wins.
    """
    image = source if isinstance(source, Image.Image) else load(source)
    result = Result(svg=None, image_size=image.size)
    candidates = []   # (rank, svg, score, attempt); the lowest rank wins

    for temperature in temperatures:
        raw, status, tokens, seconds = _generate(engine, image, temperature, max_tokens, on_text)
        svg, repaired = recover(raw)
        if svg is None or (repaired and status == "ok"):
            status = "invalid"   # nothing usable, or it finished normally but was not well-formed
        attempt = Attempt(temperature, status, seconds, tokens, repaired=bool(svg) and repaired)
        accepted = False
        if svg is not None:
            svg, _ = crop_to_content(svg, *image.size)
            score = compare(svg, image)
            attempt.ssim = score.ssim
            # Intact beats repaired; then fewest differing areas; then highest similarity.
            candidates.append(((status != "ok", len(score.flagged), -score.ssim), svg, score, attempt))
            accepted = status == "ok" and score.ssim >= ACCEPT and len(score.flagged) <= MINOR
        result.attempts.append(attempt)
        if on_attempt:
            on_attempt(attempt)
        if accepted:
            break

    if not candidates:
        result.warnings.append("The model did not produce a usable SVG in any attempt.")
        return result

    _, result.svg, result.score, chosen = min(candidates, key=lambda candidate: candidate[0])
    result.ssim, result.flagged = result.score.ssim, result.score.flagged
    if chosen.status != "ok":
        result.warnings.append(f"Best attempt was {chosen.status} and has been repaired; parts may be missing.")
    if result.flagged:
        result.warnings.append(f"{len(result.flagged)} of {GRID * GRID} areas differ from the input; "
                               "check for missing or added elements.")
    elif result.ssim < CHECK:
        result.warnings.append(f"Similarity to the input is {result.ssim:.2f}; check the result.")
    if clean:
        result.svg, result.notes = clean_svg(result.svg)
    return result
