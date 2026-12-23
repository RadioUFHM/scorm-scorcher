"""Tests for trimming.py: reading ffmpeg's output and the segment math."""

import math

import pytest

from scorm_scorcher.trimming import (
    cut_segments,
    keep_segments,
    parse_silencedetect,
    total_length,
)

SAMPLE = """\
Input #0, mov,mp4, from 'raw.mp4':
  Duration: 00:00:20.00, start: 0.000000, bitrate: 128 kb/s
[silencedetect @ 0x600] silence_start: -0.00133333
[silencedetect @ 0x600] silence_end: 3.5 | silence_duration: 3.50133
size=N/A time=00:00:09.00 bitrate=N/A speed= 100x
[silencedetect @ 0x600] silence_start: 10
[silencedetect @ 0x600] silence_end: 12.25 | silence_duration: 2.25
"""


def spans(expected):
    """Compare lists of (start, end) allowing for float rounding."""
    return [pytest.approx(span) for span in expected]


# ── parse_silencedetect ──────────────────────────────────────────────────

def test_parse_reads_spans_and_clamps_negative_start():
    assert parse_silencedetect(SAMPLE) == [(0.0, 3.5), (10.0, 12.25)]


def test_parse_missing_end_runs_to_end_of_file():
    text = SAMPLE + "[silencedetect @ 0x600] silence_start: 18.5\n"
    assert parse_silencedetect(text)[-1] == (18.5, math.inf)


def test_parse_scientific_notation():
    text = "silence_start: 2.5e-05\nsilence_end: 1.5 | silence_duration: 1.5\n"
    assert parse_silencedetect(text) == [(pytest.approx(0.000025), 1.5)]


def test_parse_no_silences():
    assert parse_silencedetect("Duration: 00:00:20.00\n") == []
    assert parse_silencedetect("") == []


# ── keep_segments ────────────────────────────────────────────────────────

def test_no_silences_keeps_everything():
    assert keep_segments([], 20.0) == [(0.0, 20.0)]


def test_middle_silence_keeps_padding_on_both_sides():
    keep = keep_segments([(5.0, 8.0)], 20.0, min_silence=0.8, padding=0.25)
    assert keep == spans([(0.0, 5.25), (7.75, 20.0)])


def test_silence_at_start_is_padded_only_before_speech():
    keep = keep_segments([(0.0, 4.0)], 20.0, padding=0.25)
    assert keep == spans([(3.75, 20.0)])


def test_silence_at_end_is_padded_only_after_speech():
    keep = keep_segments([(15.0, 20.0)], 20.0, padding=0.25)
    assert keep == spans([(0.0, 15.25)])


def test_silence_with_no_end_runs_to_end_of_video():
    keep = keep_segments([(15.0, math.inf)], 20.0, padding=0.25)
    assert keep == spans([(0.0, 15.25)])


def test_audio_ending_just_before_the_picture_still_counts_as_the_end():
    keep = keep_segments([(18.0, 19.94)], 20.0, padding=0.25)
    assert keep == spans([(0.0, 18.25)])


def test_back_to_back_silences_are_one_pause():
    keep = keep_segments([(5.0, 6.0), (6.0, 7.0)], 20.0, padding=0.25)
    assert keep == spans([(0.0, 5.25), (6.75, 20.0)])


def test_overlapping_unsorted_silences_are_merged():
    keep = keep_segments([(6.0, 9.0), (5.0, 7.0)], 20.0, padding=0.25)
    assert keep == spans([(0.0, 5.25), (8.75, 20.0)])


def test_padding_larger_than_half_the_silence_cuts_nothing():
    assert keep_segments([(5.0, 6.0)], 20.0, padding=0.6) == [(0.0, 20.0)]


def test_silence_not_longer_than_minimum_is_kept():
    assert keep_segments([(5.0, 5.75)], 20.0, min_silence=0.75) == [(0.0, 20.0)]


def test_zero_padding_removes_the_whole_silence():
    keep = keep_segments([(5.0, 8.0)], 20.0, padding=0.0)
    assert keep == spans([(0.0, 5.0), (8.0, 20.0)])


def test_all_silent_keeps_nothing():
    assert keep_segments([(0.0, math.inf)], 20.0) == []


def test_start_and_end_drop_everything_outside():
    keep = keep_segments([(5.0, 8.0)], 20.0, padding=0.25, start=2.0, end=18.0)
    assert keep == spans([(2.0, 5.25), (7.75, 18.0)])


def test_silence_crossing_start_is_treated_as_leading():
    keep = keep_segments([(5.0, 8.0)], 20.0, padding=0.25, start=6.0)
    assert keep == spans([(7.75, 20.0)])


def test_end_past_the_video_is_limited_to_its_length():
    assert keep_segments([], 20.0, end=99.0) == [(0.0, 20.0)]


def test_start_after_end_keeps_nothing():
    assert keep_segments([], 20.0, start=10.0, end=5.0) == []


# ── cut_segments / total_length ──────────────────────────────────────────

def test_cuts_and_keeps_add_up_to_the_original():
    silences = [(0.0, 3.0), (5.0, 8.0), (10.0, 10.5), (17.0, math.inf)]
    keep = keep_segments(silences, 20.0)
    cuts = cut_segments(keep, 20.0)
    assert cuts == spans([(0.0, 2.75), (5.25, 7.75), (17.25, 20.0)])
    assert total_length(keep) + total_length(cuts) == pytest.approx(20.0)


def test_nothing_cut_means_no_cuts():
    assert cut_segments([(0.0, 20.0)], 20.0) == []
