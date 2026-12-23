"""Find dead air in a video and work out which parts to keep.

The first half is pure (no ffmpeg calls): it reads the text ffmpeg's
silencedetect filter prints and does the arithmetic on it. plan_trim and
trim_video, at the end, call ffmpeg. All times are seconds from the start of
the original video.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import List, Optional, Tuple

from .video_processing import _run_ffmpeg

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


def parse_time(text: str) -> float:
    """Seconds from '135', '2:15' or '1:02:15' (decimals allowed)."""
    match = re.fullmatch(r"(?:(?:(\d+):)?(\d+):)?(\d+(?:\.\d+)?)", text.strip())
    if not match:
        raise ValueError(f"'{text}' is not a time. Use minutes:seconds, for example 2:15.")
    hours, minutes, seconds = match.groups()
    return int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds)


def format_time(seconds: float) -> str:
    """'2:15.3', or '1:02:15.3' from one hour up."""
    tenths = round(seconds * 10)
    minutes, tenths = divmod(tenths, 600)
    hours, minutes = divmod(minutes, 60)
    tail = f"{tenths // 10:02d}.{tenths % 10}"
    return f"{hours}:{minutes:02d}:{tail}" if hours else f"{minutes}:{tail}"


def normalize_threshold(text: str) -> str:
    """'-35dB' from '-35dB' or '-35'."""
    match = re.fullmatch(r"(-\d+(?:\.\d+)?)\s*(?:db)?", text.strip(), re.IGNORECASE)
    if not match:
        raise ValueError(f"'{text}' is not a valid threshold. Use a negative number, for example -35dB.")
    return f"{match.group(1)}dB"


# ── ffmpeg ───────────────────────────────────────────────────────────────

# Put both streams on one clock that starts at 0 and has no gaps, so the
# silence times and the cuts agree even for uneven live-stream recordings.
_AUDIO_CLOCK = "aresample=async=1:first_pts=0"


@dataclass
class TrimPlan:
    duration: float
    frame_rate: Fraction
    pixels: int
    keep: List[Span]
    cuts: List[Span]

    @property
    def new_duration(self) -> float:
        return total_length(self.keep)

    def new_position(self, time: float) -> float:
        """Where a moment in the original falls in the trimmed video."""
        return total_length([(s, min(e, time)) for s, e in self.keep if s < time])


def _probe(video: Path) -> Tuple[float, Fraction, int]:
    """(duration, frame rate, pixels per frame). Raises if it can't be trimmed."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,width,height,r_frame_rate,avg_frame_rate",
         "-of", "json", str(video)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Can't read {video} as a video: {result.stderr.strip()}")
    info = json.loads(result.stdout)
    streams = info.get("streams", [])
    pictures = [s for s in streams if s.get("codec_type") == "video"]
    if not pictures:
        raise RuntimeError(f"{video} has no picture, so there is no video to trim.")
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise RuntimeError(
            f"{video} has no audio track. Trimming listens for quiet stretches, so it needs sound."
        )
    try:
        duration = float(info["format"]["duration"])
    except (KeyError, ValueError):
        raise RuntimeError(f"Can't tell how long {video} is. The file may be damaged or incomplete.")

    def rate(name: str) -> Fraction:
        try:
            return Fraction(pictures[0].get(name, "0"))
        except (ValueError, ZeroDivisionError):
            return Fraction(0)

    # Uneven recordings can report an absurd nominal rate; use the average then.
    nominal, average = rate("r_frame_rate"), rate("avg_frame_rate")
    frame_rate = nominal if 0 < nominal <= 120 else average
    if frame_rate <= 0:
        raise RuntimeError(f"Can't tell the frame rate of {video}. The file may be damaged.")
    return duration, frame_rate, pictures[0].get("width", 0) * pictures[0].get("height", 0)


def plan_trim(
    video: Path,
    min_silence: float = DEFAULT_MIN_SILENCE,
    threshold: str = DEFAULT_THRESHOLD,
    padding: float = DEFAULT_PADDING,
    start: float = 0.0,
    end: Optional[float] = None,
) -> TrimPlan:
    """Listen to the video and decide what to cut. Writes nothing."""
    if not video.is_file():
        raise FileNotFoundError(f"Video file not found: {video}")
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise EnvironmentError("ffmpeg is required but was not found on PATH")
    threshold = normalize_threshold(threshold)
    duration, frame_rate, pixels = _probe(video)
    if start >= duration:
        raise ValueError(f"--start is past the end of the video ({format_time(duration)}).")
    if end is not None and end <= start:
        raise ValueError("--end must be later than --start.")

    output = _run_ffmpeg([
        "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(video),
        "-map", "0:a:0", "-af", f"{_AUDIO_CLOCK},silencedetect=noise={threshold}:d={min_silence}",
        "-f", "null", "-",
    ])
    keep = keep_segments(parse_silencedetect(output), duration, min_silence, padding, start, end)
    if not keep:
        raise ValueError(
            "The whole video counts as silence at this threshold, so nothing would be left. "
            "Try a lower one, for example --threshold -45dB."
        )
    return TrimPlan(duration, frame_rate, pixels, keep, cut_segments(keep, duration))


def build_filter(keep: List[Span], frame_rate: Fraction) -> str:
    """The ffmpeg filter graph that keeps only these segments.

    Each cut is moved to the nearest frame, so picture and sound pieces are
    the same length and can't drift apart over many cuts.
    """
    frames = [(round(s * frame_rate), round(e * frame_rate)) for s, e in keep]
    frames = [(first, last) for first, last in frames if last > first]
    count = len(frames)
    lines = [
        f"[0:v:0]fps={frame_rate}:start_time=0,split={count}" + "".join(f"[vin{i}]" for i in range(count)),
        f"[0:a:0]{_AUDIO_CLOCK},asplit={count}" + "".join(f"[ain{i}]" for i in range(count)),
    ]
    for i, (first, last) in enumerate(frames):
        a_start, a_end = float(first / frame_rate), float(last / frame_rate)
        lines.append(f"[vin{i}]trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS[v{i}]")
        lines.append(f"[ain{i}]atrim=start={a_start:.6f}:end={a_end:.6f},asetpts=PTS-STARTPTS[a{i}]")
    pieces = "".join(f"[v{i}][a{i}]" for i in range(count))
    lines.append(f"{pieces}concat=n={count}:v=1:a=1[joined][a]")
    lines.append(f"[joined]fps={frame_rate}[v]")
    return ";\n".join(lines)


def _ffmpeg_text(*args: str) -> str:
    return subprocess.run(["ffmpeg", "-hide_banner", *args], capture_output=True, text=True).stdout


def choose_encoder(encoders_text: str) -> str:
    """libx264 if this ffmpeg has it, else the Mac's built-in encoder."""
    for name in ("libx264", "h264_videotoolbox"):
        if re.search(rf"\s{name}\s", encoders_text):
            return name
    raise RuntimeError("This ffmpeg can't write H.264 video. Reinstall it with: brew install ffmpeg")


def _encoder_options(encoder: str, plan: TrimPlan) -> List[str]:
    if encoder == "libx264":
        return ["-c:v", "libx264", "-crf", "20", "-preset", "veryfast"]
    bitrate = max(2_000_000, int(plan.pixels * plan.frame_rate / 10))  # about 6 Mb/s at 1080p30
    return ["-c:v", encoder, "-b:v", str(bitrate)]


def _filter_file_option(help_text: str) -> str:
    """ffmpeg 7 renamed the option that reads a filter graph from a file."""
    for line in help_text.splitlines():
        if line.startswith("-filter_complex_script") and "deprecated" not in line:
            return "-filter_complex_script"
    return "-/filter_complex"


def trim_video(video: Path, output: Path, plan: TrimPlan, encoder: Optional[str] = None) -> str:
    """Write the trimmed copy and return the encoder used.

    The file gets its real name only once it is complete, so a failed or
    stopped run never leaves a broken video behind.
    """
    if output.exists() and output.samefile(video):
        raise ValueError("The output is the same file as the input. The original is never overwritten.")
    encoder = encoder or choose_encoder(_ffmpeg_text("-encoders"))
    with tempfile.TemporaryDirectory(prefix=".trimming-", dir=output.parent) as work:
        filter_file = Path(work) / "filter.txt"
        filter_file.write_text(build_filter(plan.keep, plan.frame_rate), encoding="utf-8")
        unfinished = Path(work) / "trimmed.mp4"
        _run_ffmpeg([
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(video),
            _filter_file_option(_ffmpeg_text("-h", "full")), str(filter_file),
            "-map", "[v]", "-map", "[a]", "-map_chapters", "-1",
            *_encoder_options(encoder, plan), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            str(unfinished),
        ])
        unfinished.replace(output)
    return encoder
