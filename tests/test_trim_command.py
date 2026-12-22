"""Tests for the trim command, using short synthetic videos made with ffmpeg."""

import json
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from click.testing import CliRunner

from scorm_scorcher import trimming
from scorm_scorcher.cli import main
from scorm_scorcher.trimming import (
    _filter_file_option,
    build_filter,
    choose_encoder,
    format_time,
    normalize_threshold,
    parse_time,
    plan_trim,
    trim_video,
)

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg is not installed",
)


def _trim(*args, **kwargs):
    return CliRunner().invoke(main, ["trim", *map(str, args)], **kwargs)


def _make_video(path: Path, sound: str, seconds: float = 9, extra=()) -> Path:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=30:duration={seconds}",
         *(["-f", "lavfi", "-i", f"aevalsrc='{sound}':s=48000:d={seconds}"] if sound else []),
         *extra, "-pix_fmt", "yuv420p", "-shortest", str(path)],
        check=True,
    )
    return path


def _streams(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,duration,width,height,r_frame_rate", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    return {s["codec_type"]: s for s in json.loads(out)["streams"]}


# Tone 0-2, silence 2-4, tone 4-5, silence 5-7, tone 7-9.
TONES = "0.3*sin(2*PI*440*t)*(lt(t,2)+between(t,4,5)+gte(t,7))"


@pytest.fixture(scope="module")
def tones(tmp_path_factory):
    return _make_video(tmp_path_factory.mktemp("trim") / "raw talk.mp4", TONES)


# ── small helpers ────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, seconds", [("135", 135), ("2:15", 135), ("1:02:15.5", 3735.5)])
def test_parse_time(text, seconds):
    assert parse_time(text) == seconds


@pytest.mark.parametrize("text", ["", "abc", "-5", "1:2:3:4"])
def test_parse_time_rejects_nonsense(text):
    with pytest.raises(ValueError):
        parse_time(text)


def test_format_time():
    assert format_time(135.34) == "2:15.3"
    assert format_time(59.97) == "1:00.0"
    assert format_time(3735.5) == "1:02:15.5"


def test_normalize_threshold():
    assert normalize_threshold("-35dB") == normalize_threshold("-35") == "-35dB"
    with pytest.raises(ValueError):
        normalize_threshold("35dB")


def test_encoder_choice():
    assert choose_encoder(" V....D libx264   x\n V....D h264_videotoolbox  y") == "libx264"
    assert choose_encoder(" V....D libx264rgb  x\n V....D h264_videotoolbox  y") == "h264_videotoolbox"
    with pytest.raises(RuntimeError):
        choose_encoder(" V....D mpeg4  x")


def test_filter_file_option_follows_ffmpeg_version():
    assert _filter_file_option("-filter_complex_script <filename>  read graph from a file") == "-filter_complex_script"
    assert _filter_file_option("-filter_complex_script <filename>  deprecated, use -/filter_complex") == "-/filter_complex"
    assert _filter_file_option("") == "-/filter_complex"


def test_filter_moves_cuts_to_whole_frames():
    graph = build_filter([(0.0, 1.01), (2.0, 3.0)], Fraction(10))
    assert "]trim=start_frame=0:end_frame=10," in graph
    assert "atrim=start=0.000000:end=1.000000" in graph
    assert "concat=n=2:v=1:a=1" in graph


# ── errors ───────────────────────────────────────────────────────────────

def test_missing_file():
    result = _trim("--video", "/nonexistent/v.mp4")
    assert result.exit_code == 1
    assert "not found" in result.output


def test_web_link_is_refused():
    assert "Download the video first" in _trim("--video", "https://example.com/v.mp4").output


def test_missing_ffmpeg(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"")
    monkeypatch.setattr("shutil.which", lambda _: None)
    result = _trim("--video", video)
    assert result.exit_code == 1
    assert "ffmpeg is required" in result.output


def test_refuses_to_overwrite_the_original(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"original")
    result = _trim("--video", video, "--output", tmp_path / "." / "v.mp4")
    assert result.exit_code == 1
    assert "never overwritten" in result.output
    assert video.read_bytes() == b"original"


@needs_ffmpeg
def test_no_audio_track(tmp_path):
    result = _trim("--video", _make_video(tmp_path / "v.mp4", "", seconds=1))
    assert result.exit_code == 1
    assert "no audio track" in result.output


@needs_ffmpeg
def test_not_a_video(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_text("not a video")
    result = _trim("--video", video)
    assert result.exit_code == 1
    assert "Can't read" in result.output


@needs_ffmpeg
def test_no_silences_writes_nothing(tmp_path):
    video = _make_video(tmp_path / "v.mp4", "0.3*sin(2*PI*440*t)", seconds=2)
    result = _trim("--video", video)
    assert result.exit_code == 0
    assert "no new video was written" in result.output
    assert list(tmp_path.iterdir()) == [video]


@needs_ffmpeg
def test_all_silent_is_an_error(tmp_path):
    result = _trim("--video", _make_video(tmp_path / "v.mp4", "0", seconds=2))
    assert result.exit_code == 1
    assert "nothing would be left" in result.output


# ── real trims ───────────────────────────────────────────────────────────

@needs_ffmpeg
def test_dry_run_lists_cuts_and_writes_nothing(tones):
    before = sorted(tones.parent.iterdir())
    result = _trim("--video", tones, "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Cuts:            2" in result.output
    assert "All cuts" in result.output
    assert sorted(tones.parent.iterdir()) == before


@needs_ffmpeg
def test_trim_length_sync_and_format(tones, tmp_path):
    original = tones.read_bytes()
    out = tmp_path / "out.mp4"
    result = _trim("--video", tones, "--output", out)
    assert result.exit_code == 0, result.output
    streams = _streams(out)
    # Two 2 s silences shrink to 0.5 s each: 9 - 3 = 6 s.
    assert float(streams["video"]["duration"]) == pytest.approx(6.0, abs=0.1)
    assert float(streams["audio"]["duration"]) == pytest.approx(float(streams["video"]["duration"]), abs=1 / 30)
    assert (streams["video"]["width"], streams["video"]["height"]) == (320, 180)
    assert streams["video"]["r_frame_rate"] == "30/1"
    assert tones.read_bytes() == original
    assert list(tmp_path.iterdir()) == [out]  # no work files left behind

    # The tones land where they should: silences now at 2.0-2.5 and 3.5-4.0.
    silences = trimming.parse_silencedetect(trimming._run_ffmpeg(
        ["ffmpeg", "-i", str(out), "-af", "silencedetect=noise=-35dB:d=0.3", "-f", "null", "-"]))
    assert [t for span in silences for t in span] == pytest.approx([2.0, 2.5, 3.5, 4.0], abs=0.06)


@needs_ffmpeg
@pytest.mark.parametrize("rate", ["30", "30000/1001"])
def test_many_cuts_do_not_drift(tmp_path, rate):
    video = _make_video(tmp_path / "v.mp4", "0.3*sin(2*PI*440*t)", seconds=41, extra=["-r", rate])
    keep = [(i + 0.013 * (i % 7), i + 0.61 + 0.007 * (i % 5)) for i in range(41)]
    plan = trimming.TrimPlan(41.0, Fraction(rate), 320 * 180, keep, trimming.cut_segments(keep, 41.0))
    out = tmp_path / "out.mp4"
    trim_video(video, out, plan)
    frames = sum(round(e * Fraction(rate)) - round(s * Fraction(rate)) for s, e in keep)
    streams = _streams(out)
    assert float(streams["video"]["duration"]) == pytest.approx(float(frames / Fraction(rate)), abs=0.005)
    assert float(streams["audio"]["duration"]) == pytest.approx(float(streams["video"]["duration"]), abs=1 / 30)
    assert streams["video"]["r_frame_rate"] == str(Fraction(rate)) + ("/1" if rate == "30" else "")


@needs_ffmpeg
def test_start_and_end(tones, tmp_path):
    out = tmp_path / "out.mp4"
    result = _trim("--video", tones, "--output", out, "--start", "0:01", "--end", "0:08")
    assert result.exit_code == 0, result.output
    assert float(_streams(out)["video"]["duration"]) == pytest.approx(4.0, abs=0.1)


@needs_ffmpeg
def test_sound_that_starts_late_stays_in_sync(tmp_path):
    late = _make_video(tmp_path / "late.mp4", TONES, extra=["-af", "asetpts=PTS+0.5/TB"])
    out = tmp_path / "out.mp4"
    plan = plan_trim(late)
    trim_video(late, out, plan)
    # First silence moved from 2.0 to 2.5 s along with the sound.
    assert plan.cuts[-2][0] == pytest.approx(2.75, abs=0.05)
    streams = _streams(out)
    assert float(streams["video"]["duration"]) == pytest.approx(plan.new_duration, abs=0.1)


@needs_ffmpeg
def test_existing_output_is_only_replaced_when_confirmed(tones, tmp_path):
    out = tmp_path / "out.mp4"
    out.write_bytes(b"keep me")
    assert _trim("--video", tones, "--output", out, input="n\n").exit_code == 1
    assert out.read_bytes() == b"keep me"
    assert _trim("--video", tones, "--output", out, input="y\n").exit_code == 0
    assert out.read_bytes() != b"keep me"


@needs_ffmpeg
def test_failed_encode_leaves_nothing_behind(tones, tmp_path):
    with pytest.raises(RuntimeError):
        trim_video(tones, tmp_path / "out.mp4", plan_trim(tones), encoder="no_such_encoder")
    assert list(tmp_path.iterdir()) == []
