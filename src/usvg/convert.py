"""Convert one image to SVG: generate, watch for loops, repair, score, retry, clean."""

import time
from dataclasses import dataclass, field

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
    status: str               # ok, looped, truncated, invalid or cancelled
    seconds: float
    tokens: int | None
    repaired: bool = False
    ssim: float | None = None
    flagged: int | None = None        # number of areas that differ from the input
    svg: str | None = None            # this attempt's SVG, padding trimmed, not yet cleaned
    score: Score | None = None

    def summary(self):
        """Plain data for JSON output (no SVG, no images)."""
        return {"temperature": self.temperature, "status": self.status, "seconds": self.seconds,
                "tokens": self.tokens, "repaired": self.repaired, "ssim": self.ssim, "flagged": self.flagged}


@dataclass
class Result:
    svg: str | None
    ssim: float | None = None
    flagged: list = field(default_factory=list)
    attempts: list = field(default_factory=list)
    chosen: int | None = None         # index into attempts of the one the SVG comes from
    notes: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    score: Score | None = None
    image_size: tuple | None = None
    cancelled: bool = False

    @property
    def ok(self):
        return self.svg is not None

    def summary(self):
        """Plain data for JSON output (no images)."""
        return {
            "ok": self.ok, "ssim": self.ssim, "flagged_cells": self.flagged,
            "attempts": [attempt.summary() for attempt in self.attempts], "chosen": self.chosen,
            "notes": self.notes, "warnings": self.warnings,
        }


def _generate(engine, image, temperature, max_tokens, on_text, should_stop=None):
    """Run one generation. Returns (raw text, status, tokens, seconds)."""
    pieces, status = [], "ok"
    started = time.perf_counter()
    stream = engine.stream(image, temperature=temperature, max_tokens=max_tokens)
    try:
        for count, piece in enumerate(stream, 1):
            pieces.append(piece)
            if should_stop and should_stop():
                status = "cancelled"
                break
            if on_text and count % 8 == 0:
                on_text("".join(pieces))
            if count % LOOP_CHECK_EVERY == 0 and looping("".join(pieces)):
                status = "looped"
                break
    finally:
        stream.close()   # ends generation on the server when we stop early
    raw = "".join(pieces)
    if on_text and status != "cancelled":
        on_text(raw)
    tokens = engine.last_tokens
    if status == "ok" and tokens is not None and tokens >= max_tokens:
        status = "truncated"
    return raw, status, tokens, round(time.perf_counter() - started, 2)


def run_attempt(engine, image, temperature, max_tokens=MAX_TOKENS, on_text=None, should_stop=None):
    """Generate once and score the outcome. Returns an Attempt carrying its SVG, if it has one."""
    raw, status, tokens, seconds = _generate(engine, image, temperature, max_tokens, on_text, should_stop)
    if status == "cancelled":
        return Attempt(temperature, status, seconds, tokens)
    svg, repaired = recover(raw)
    if svg is None or (repaired and status == "ok"):
        status = "invalid"   # nothing usable, or it finished normally but was not well-formed
    attempt = Attempt(temperature, status, seconds, tokens, repaired=bool(svg) and repaired)
    if svg is not None:
        attempt.svg, _ = crop_to_content(svg, *image.size)
        attempt.score = compare(attempt.svg, image)
        attempt.ssim, attempt.flagged = attempt.score.ssim, len(attempt.score.flagged)
    return attempt


def rank(status, flagged, ssim):
    """Sort key for attempts that have an SVG; the lowest is best.

    Intact beats repaired; then fewest differing areas; then highest similarity.
    """
    return (status != "ok", flagged, -ssim)


def pick_best(attempts):
    """Index of the best attempt that has an SVG, or None. Works on Attempts or their summaries."""
    def field_of(attempt, name):
        return attempt[name] if isinstance(attempt, dict) else getattr(attempt, name)

    usable = [index for index, attempt in enumerate(attempts) if field_of(attempt, "ssim") is not None]
    if not usable:
        return None
    return min(usable, key=lambda index: rank(*(field_of(attempts[index], name) for name in ("status", "flagged", "ssim"))))


def acceptable(attempt):
    """True if an attempt is good enough that no retry is needed."""
    return attempt.status == "ok" and attempt.ssim is not None and attempt.ssim >= ACCEPT and attempt.flagged <= MINOR


def warnings_for(status, ssim, flagged):
    """What the user should be told about a chosen attempt. flagged is a count."""
    warnings = []
    if status != "ok":
        what = {"looped": "got stuck in a loop", "truncated": "ran out of room", "invalid": "was not a valid SVG"}
        warnings.append(f"The attempt in use {what.get(status, status)} and was repaired; parts may be missing.")
    if flagged:
        warnings.append(f"{flagged} of {GRID * GRID} areas differ from the input; "
                        "check for missing or added elements.")
    elif ssim < CHECK:
        warnings.append(f"Similarity to the input is {ssim:.2f}; check the result.")
    return warnings


def choose(result, index, clean=True):
    """Make attempt `index` the result: its SVG (cleaned unless clean is False), score and warnings."""
    attempt = result.attempts[index]
    if attempt.svg is None:
        raise ValueError("That attempt produced no SVG.")
    result.chosen, result.svg, result.score = index, attempt.svg, attempt.score
    result.ssim, result.flagged = attempt.score.ssim, attempt.score.flagged
    result.warnings = warnings_for(attempt.status, attempt.ssim, attempt.flagged)
    result.notes = []
    if clean:
        result.svg, result.notes = clean_svg(result.svg)
    return result


def convert(source, engine, temperatures=TEMPERATURES, clean=True, max_tokens=MAX_TOKENS,
            on_text=None, on_attempt=None, should_stop=None):
    """Convert an image (a path or a PIL image) to SVG.

    on_text receives the raw text so far, for live preview. on_attempt receives
    each finished Attempt. should_stop is polled while generating; when it
    returns true the conversion ends and whatever finished earlier is kept. An
    attempt that finishes intact and matches the input is accepted at once;
    otherwise the next temperature is tried and the best attempt wins. Every
    attempt stays on the result, so another can be chosen later with choose().
    """
    image = source if isinstance(source, Image.Image) else load(source)
    result = Result(svg=None, image_size=image.size)

    for temperature in temperatures:
        attempt = run_attempt(engine, image, temperature, max_tokens, on_text, should_stop)
        if attempt.status == "cancelled":
            result.cancelled = True
            break
        result.attempts.append(attempt)
        if on_attempt:
            on_attempt(attempt)
        if acceptable(attempt):
            break

    best = pick_best(result.attempts)
    if best is None:
        result.warnings.append("The conversion was cancelled." if result.cancelled
                               else "The model did not produce a usable SVG in any attempt.")
        return result
    return choose(result, best, clean=clean)
