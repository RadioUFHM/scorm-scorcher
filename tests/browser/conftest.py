"""Browser tests: real Chromium against the preview server and mock LMS.

Optional. They need Playwright and ffmpeg:
    pip install -e .[browser]
    python -m playwright install chromium
Without them these tests are skipped and the rest of the suite runs as usual.
"""

import json
import shutil
import subprocess
import textwrap
import threading
from pathlib import Path

import pytest
from click.testing import CliRunner

sync_api = pytest.importorskip(
    "playwright.sync_api", reason="Playwright not installed (pip install -e .[browser])", exc_type=ImportError,
)

from scorm_scorcher.cli import main  # noqa: E402
from scorm_scorcher.preview import make_server  # noqa: E402

VIDEO_SECONDS = 12
TITLE = "Browser Test Course"

SRT = textwrap.dedent("""\
    1
    00:00:00,000 --> 00:00:03,000
    Welcome to the course.

    2
    00:00:03,000 --> 00:00:06,000
    Here is the first idea.

    3
    00:00:06,000 --> 00:00:09,000
    Here is the second idea.

    4
    00:00:09,000 --> 00:00:11,000
    That is all.

""")

SECTIONS = "00:00:00,000 = Introduction\n00:00:06,000 = Second idea\n"

# 5 questions: passing (80%) needs 4 right; 3 right is 60%.
QUIZ = {"questions": [
    {"type": "multiple_choice", "prompt": "Q one", "options": ["w", "x", "right", "z"], "answer": "right", "explanation": "e1"},
    {"type": "multiple_choice", "prompt": "Q two", "options": ["right", "x", "y"], "answer": "right", "explanation": "e2"},
    {"type": "multiple_choice", "prompt": "Q three", "options": ["w", "right"], "answer": "right", "explanation": "e3"},
    {"type": "true_false", "prompt": "Q four is true", "answer": True, "explanation": "e4"},
    {"type": "true_false", "prompt": "Q five is false", "answer": False, "explanation": "e5"},
]}


@pytest.fixture(scope="session")
def video(tmp_path_factory) -> Path:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed (needed to make the test video)")
    out = tmp_path_factory.mktemp("video") / "lesson.mp4"
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=size=320x180:rate=15",
        "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono",
        "-t", str(VIDEO_SECONDS), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "16k", "-shortest", "-movflags", "+faststart", str(out),
    ], check=True)
    return out


def _build(folder: Path, video: Path, test_mode: bool) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "audio.srt").write_text(SRT, encoding="utf-8")
    (folder / f"{folder.name}.sections").write_text(SECTIONS, encoding="utf-8")
    (folder / "quiz.json").write_text(json.dumps(QUIZ), encoding="utf-8")
    # --logo "": session fixtures run before the per-test isolation in
    # tests/conftest.py, so turn the brand-folder logo off explicitly.
    args = ["build", "--video", str(video), "--input", str(folder), "--title", TITLE, "--logo", ""]
    if test_mode:
        args.append("--test-mode")
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, result.output
    return folder


@pytest.fixture(scope="session")
def production_course(tmp_path_factory, video) -> Path:
    return _build(tmp_path_factory.mktemp("prod") / "course", video, test_mode=False)


@pytest.fixture(scope="session")
def test_course(tmp_path_factory, video) -> Path:
    return _build(tmp_path_factory.mktemp("test") / "course", video, test_mode=True)


@pytest.fixture(scope="session")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        except Exception as exc:  # browser not downloaded
            pytest.skip(f"Chromium not available ({exc}); run: python -m playwright install chromium")
        yield b
        b.close()


@pytest.fixture
def serve():
    """serve(folder, lms) -> base URL. Each call is a new server on a free
    port, so each test starts with empty browser storage."""
    servers = []

    def start(folder: Path, lms: str = "scorm2004") -> str:
        srv = make_server(folder, 0, lms)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def page(browser):
    context = browser.new_context()
    pg = context.new_page()
    pg.set_default_timeout(15000)
    yield pg
    context.close()
