"""Find dead air in a video and work out which parts to keep.

The functions here are pure (no ffmpeg calls): they read the text ffmpeg's
silencedetect filter prints and do the arithmetic on it. All times are
seconds from the start of the original video.
"""

from __future__ import annotations

import math
import re
from typing import List, Optional, Tuple

Span = Tuple[float, float]

DEFAULT_MIN_SILENCE = 0.8
DEFAULT_THRESHOLD = "-35dB"
DEFAULT_PADDING = 0.25

# Anything shorter than this is rounding noise, not a real piece of video.
_MIN_SPAN = 0.001

# Audio and picture rarely start and end at exactly the same moment, so a
# silence this close to the start or end counts as reaching it.
_EDGE_TOLERANCE = 0.1

_SILENCE_LINE = re.compile(r"silence_(start|end):\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)", re.IGNORECASE)


def parse_silencedetect(stderr_text: str) -> List[Span]:
    """Read (start, end) silences from ffmpeg's silencedetect output.

    A silence that runs to the end of the file may have no silence_end line;
    its end is returned as math.inf. ffmpeg can report a start slightly
    before zero, which is returned as 0.
    """
    silences: List[Span] = []
    start: Optional[float] = None
    for kind, value in _SILENCE_LINE.findall(stderr_text):
        seconds = max(0.0, float(value))
        if kind.lower() == "start":
            start = seconds
        elif start is not None:
            silences.append((start, seconds))
            start = None
    if start is not None:
        silences.append((start, math.inf))
    return silences


def _merge(spans: List[Span]) -> List[Span]:
    """Sort spans and join any that touch or overlap."""
    merged: List[Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + _MIN_SPAN:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _complement(spans: List[Span], start: float, end: float) -> List[Span]:
    """The parts of start–end not covered by spans (sorted, not overlapping)."""
    gaps: List[Span] = []
    position = start
    for span_start, span_end in spans:
        if span_start - position > _MIN_SPAN:
            gaps.append((position, span_start))
        position = max(position, span_end)
    if end - position > _MIN_SPAN:
        gaps.append((position, end))
    return gaps


def keep_segments(
    silences: List[Span],
    duration: float,
    min_silence: float = DEFAULT_MIN_SILENCE,
    padding: float = DEFAULT_PADDING,
    start: float = 0.0,
    end: Optional[float] = None,
) -> List[Span]:
    """The parts of the video to keep, in order.

    Each silence longer than min_silence is cut, except for `padding` seconds
    next to the speech on either side. Silence at the very start or end has
    speech on one side only, so only that side is padded. A silence too short
    to hold both paddings is left alone.

    start and end limit the result to that part of the original, dropping
    everything outside it whether silent or not.

    Returns an empty list if nothing but silence is left.
    """
    start = max(0.0, start)
    end = duration if end is None else min(end, duration)
    if end - start <= _MIN_SPAN:
        return []

    inside = [(max(s, start), min(e, end)) for s, e in silences if s < end and e > start]
    cuts: List[Span] = []
    for silence_start, silence_end in _merge(inside):
        if silence_end - silence_start <= min_silence:
            continue
        leading = silence_start - start <= _EDGE_TOLERANCE
        trailing = end - silence_end <= _EDGE_TOLERANCE
        cut_start = start if leading else silence_start + padding
        cut_end = end if trailing else silence_end - padding
        if cut_end - cut_start > _MIN_SPAN:
            cuts.append((cut_start, cut_end))
    return _complement(cuts, start, end)


def cut_segments(keep: List[Span], duration: float) -> List[Span]:
    """The parts of the original that are removed, for the report."""
    return _complement(keep, 0.0, duration)


def total_length(spans: List[Span]) -> float:
    return sum(end - start for start, end in spans)
