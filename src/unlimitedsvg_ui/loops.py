"""Detect model output that has got stuck. Standard library only.

Two kinds of loop were seen in the benchmark: output that repeats itself
exactly, and a run of numbers that counts up forever ("7 421 7 423 7 425").
"""

import re

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def tail_period(seq, max_period=400, min_repeats=8, min_span=200):
    """Return the period if the end of seq repeats itself exactly, else None.

    The tail must repeat at least min_repeats times and cover at least min_span
    items. Works on strings and on lists of token ids.
    """
    n = len(seq)
    for period in range(1, max_period + 1):
        span = max(period * min_repeats, min_span)
        if span + period > n:
            break
        if seq[n - span:] == seq[n - span - period: n - period]:
            return period
    return None


def drifting_numbers(text, window=6000, count=240, max_period=8):
    """True if the end of text is a run of numbers that just counts up or down.

    The last `count` numbers must each differ from the number `period` places
    back by an amount that itself repeats, with at least one of them moving.
    """
    numbers = [float(item) for item in _NUMBER_RE.findall(text[-window:])][-count:]
    if len(numbers) < count:
        return False
    for period in range(1, max_period + 1):
        steps = [numbers[i] - numbers[i - period] for i in range(period, len(numbers))]
        if any(steps) and all(steps[i] == steps[i - period] for i in range(period, len(steps))):
            return True
    return False


def looping(text):
    """True if the end of text is stuck: repeating exactly, or counting."""
    tail = text[-16000:]
    return tail_period(tail, max_period=1600, min_repeats=8, min_span=600) is not None or drifting_numbers(tail)


def trim_loop(text):
    """If the end of text repeats itself, keep one copy of the repeated part."""
    period = tail_period(text, max_period=1600, min_repeats=4, min_span=200)
    if period is None:
        return text
    end = len(text)
    while end >= 2 * period and text[end - 2 * period: end - period] == text[end - period: end]:
        end -= period
    return text[:end]
