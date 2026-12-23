"""Test builds (--test-mode), the package guard, and the preview server."""

import http.client
import json
import re
import textwrap
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from scorm_scorcher.cli import main
from scorm_scorcher.preview import lms_from_manifest, make_server

SRT = textwrap.dedent("""\
    1
    00:00:01,000 --> 00:00:03,000
    Hello world

    2
    00:00:04,000 --> 00:00:06,000
    Goodbye world

""")
QUIZ = {"questions": [
    {"type": "multiple_choice", "prompt": "Pick b", "options": ["a", "b"], "answer": "b", "explanation": ""},
]}

TEST_ONLY_MARKERS = ("__ss_test", "ss-test-panel", "TEST BUILD — not for learners")


def _course(tmp_path: Path, test_mode: bool = False, title: str = "My Lesson") -> Path:
    out = tmp_path / "lesson"
    out.mkdir(exist_ok=True)
    (out / "audio.srt").write_text(SRT, encoding="utf-8")
    (out / "quiz.json").write_text(json.dumps(QUIZ), encoding="utf-8")
    video = tmp_path / "lesson.mp4"
    video.write_bytes(b"video")
    args = ["build", "--video", str(video), "--input", str(out), "--title", title]
    if test_mode:
        args.append("--test-mode")
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, result.output
    return out


def _page(folder: Path) -> str:
    return (folder / "index.html").read_text(encoding="utf-8")


# ── Test builds vs production builds ─────────────────────────────────────────

def test_production_build_has_no_test_code(tmp_path):
    page = _page(_course(tmp_path))
    assert '<meta name="scorm-scorcher-build" content="production" />' in page
    for marker in TEST_ONLY_MARKERS:
        assert marker not in page


def test_production_build_keeps_the_gate_and_ignores_unlock(tmp_path):
    page = _page(_course(tmp_path))
    # Regression markers: the first-viewing gate is intact.
    assert "MAX_FIRST_VIEW_RATE = 2" in page
    assert "function canReach(sec)" in page
    assert "let gateOff = false;" in page
    assert "location.search" not in page   # ?unlock (read from the URL) is gone
    assert "{{" not in page                # every placeholder filled


def test_test_build_has_toolbar_and_marker(tmp_path):
    out = _course(tmp_path, test_mode=True)
    page = _page(out)
    assert '<meta name="scorm-scorcher-build" content="test" />' in page
    for marker in TEST_ONLY_MARKERS:
        assert marker in page
    assert "{{" not in page


def test_build_test_mode_says_how_to_preview(tmp_path):
    out = tmp_path / "lesson"
    out.mkdir()
    (out / "audio.srt").write_text(SRT, encoding="utf-8")
    video = tmp_path / "lesson.mp4"
    video.write_bytes(b"video")
    result = CliRunner().invoke(main, ["build", "--video", str(video), "--input", str(out), "--test-mode"])
    assert result.exit_code == 0, result.output
    assert "TEST BUILD" in result.output
    assert "scorm-scorcher preview" in result.output


def test_rebuilding_without_test_mode_removes_the_toolbar(tmp_path):
    _course(tmp_path, test_mode=True)
    out = _course(tmp_path, test_mode=False)
    assert "__ss_test" not in _page(out)


# ── Package guard ────────────────────────────────────────────────────────────

def test_package_refuses_a_test_build(tmp_path):
    out = _course(tmp_path, test_mode=True)
    result = CliRunner().invoke(main, ["package", "--input", str(out), "--title", "My Lesson"])
    assert result.exit_code != 0
    assert "test build" in result.output
    assert "--allow-test-build" in result.output
    assert not list(out.glob("*.zip"))


@pytest.mark.parametrize("scorm, zips", [
    ("1.2", ["My_Lesson_SCORM_TEST.zip"]),
    ("both", ["My_Lesson_SCORM_12_TEST.zip", "My_Lesson_SCORM_2004_TEST.zip"]),
])
def test_package_allow_test_build_marks_name_and_title(tmp_path, scorm, zips):
    out = _course(tmp_path, test_mode=True)
    result = CliRunner().invoke(main, [
        "package", "--input", str(out), "--title", "My Lesson", "--scorm", scorm, "--allow-test-build",
    ])
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in out.glob("*.zip")) == zips
    with zipfile.ZipFile(out / zips[0]) as zf:
        manifest = zf.read("imsmanifest.xml").decode()
    assert "<title>[TEST] My Lesson</title>" in manifest


def test_production_package_title_is_unchanged(tmp_path):
    out = _course(tmp_path)
    result = CliRunner().invoke(main, ["package", "--input", str(out), "--title", "My Lesson", "--allow-test-build"])
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in out.glob("*.zip")) == ["My_Lesson_SCORM.zip"]
    with zipfile.ZipFile(out / "My_Lesson_SCORM.zip") as zf:
        assert "[TEST]" not in zf.read("imsmanifest.xml").decode()


def test_run_test_mode_builds_but_does_not_package(tmp_path):
    out = tmp_path / "run_out"
    video = tmp_path / "lesson.mp4"
    video.write_bytes(b"video")
    srt = tmp_path / "lesson.srt"
    srt.write_text(SRT, encoding="utf-8")

    def fake_process_video(video_source, work_dir, **kwargs):
        Path(work_dir).mkdir(parents=True, exist_ok=True)
        audio = Path(work_dir) / "audio.mp3"
        audio.write_text("audio", encoding="utf-8")
        return {"audio": str(audio), "subtitles": None, "segments": []}

    with patch("scorm_scorcher.cli.process_video", side_effect=fake_process_video):
        result = CliRunner().invoke(main, [
            "run", "--video", str(video), "--output", str(out), "--title", "Run Lesson",
            "--subtitles", str(srt), "--no-segment", "--auto", "--test-mode",
        ])
    assert result.exit_code == 0, result.output
    assert "__ss_test" in _page(out)
    assert (out / "imsmanifest.xml").exists()     # so 'preview' can pick the SCORM version
    assert not list(out.glob("*.zip"))
    assert "Packaging skipped" in result.output


# ── Interaction answer codes (in the shipped SCORM layer) ───────────────────

def test_scorm_shim_sends_answer_codes_not_answer_text():
    shim = (Path(__file__).parents[1] / "src/scorm_scorcher/templates/scorm-shim.js").read_text()
    assert "function responseCode(type, value)" in shim
    assert "'[,]'" in shim                     # 2004 list delimiter
    # id and type are set before any response or pattern
    body = shim[shim.index("function recordInteraction"):]
    assert body.index("'id'") < body.index("'type'") < body.index("correct_responses.0.pattern")


# ── Preview server ───────────────────────────────────────────────────────────

@pytest.fixture
def server(tmp_path):
    started = []

    def start(folder: Path, lms: str = "scorm2004"):
        srv = make_server(folder, 0, lms)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
        return srv.server_address[1]

    yield start
    for srv in started:
        srv.shutdown()
        srv.server_close()


def _get(port: int, path: str, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path, headers=headers or {})
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    return resp, body


@pytest.fixture
def media_folder(tmp_path):
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "video.mp4").write_bytes(bytes(range(256)) * 4)   # 1024 bytes
    (folder / "index.html").write_text("<title>Range &amp; Test</title>", encoding="utf-8")
    return folder


@pytest.mark.parametrize("header, start, end", [
    ("bytes=100-199", 100, 199),
    ("bytes=1000-", 1000, 1023),
    ("bytes=-24", 1000, 1023),
    ("bytes=1000-5000", 1000, 1023),
])
def test_range_request_returns_206(server, media_folder, header, start, end):
    port = server(media_folder)
    resp, body = _get(port, "/video.mp4", {"Range": header})
    assert resp.status == 206
    assert resp.getheader("Content-Range") == f"bytes {start}-{end}/1024"
    assert resp.getheader("Content-Length") == str(end - start + 1)
    assert body == (bytes(range(256)) * 4)[start:end + 1]


def test_range_past_end_returns_416(server, media_folder):
    port = server(media_folder)
    resp, _ = _get(port, "/video.mp4", {"Range": "bytes=2000-"})
    assert resp.status == 416
    assert resp.getheader("Content-Range") == "bytes */1024"


def test_plain_request_advertises_ranges(server, media_folder):
    port = server(media_folder)
    resp, body = _get(port, "/video.mp4")
    assert resp.status == 200
    assert resp.getheader("Accept-Ranges") == "bytes"
    assert len(body) == 1024


@pytest.mark.parametrize("lms, version", [("scorm2004", '"2004"'), ("scorm12", '"1.2"')])
def test_mock_lms_page_is_served(server, media_folder, lms, version):
    port = server(media_folder, lms)
    resp, body = _get(port, "/__lms__/")
    page = body.decode()
    assert resp.status == 200
    assert f"var VERSION = {version};" in page
    assert "Mock LMS: Range &amp; Test" in page
    assert 'src="/index.html"' in page


def test_mock_lms_off_with_lms_none(server, media_folder):
    port = server(media_folder, "none")
    resp, _ = _get(port, "/__lms__/")
    assert resp.status == 404


def test_server_binds_to_this_computer_only(media_folder):
    srv = make_server(media_folder, 0, "none")
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


@pytest.mark.parametrize("schema, expected", [("1.2", "scorm12"), ("2004 4th Edition", "scorm2004")])
def test_lms_version_follows_manifest(tmp_path, schema, expected):
    (tmp_path / "imsmanifest.xml").write_text(f"<m><schemaversion>{schema}</schemaversion></m>")
    assert lms_from_manifest(tmp_path) == expected


def test_lms_version_defaults_to_2004(tmp_path):
    assert lms_from_manifest(tmp_path) == "scorm2004"


def test_preview_needs_a_built_folder(tmp_path):
    result = CliRunner().invoke(main, ["preview", "--input", str(tmp_path)])
    assert result.exit_code != 0
    assert "No index.html" in result.output
    assert "build" in result.output
