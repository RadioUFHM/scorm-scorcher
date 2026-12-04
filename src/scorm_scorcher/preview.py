"""Local preview server: the built course, plus a mock LMS to check tracking.

Standard library only. Video seeking needs HTTP Range requests, which
Python's plain http.server does not support, so this handler adds them.
"""

from __future__ import annotations

import html
import io
import os
import re
import shutil
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .builder import TEMPLATE_DIR, _fill, _html_text, _script_json
from .scorm_packager import MANIFEST_NAME

LMS_CHOICES = ("none", "scorm12", "scorm2004")
LMS_PATH = "/__lms__/"
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def lms_from_manifest(folder: Path) -> str:
    """The mock LMS version that matches the folder's imsmanifest.xml
    (SCORM 2004 when there is none or it can't be read)."""
    path = folder / MANIFEST_NAME
    if path.is_file():
        match = re.search(r"<schemaversion>([^<]+)</schemaversion>", path.read_text(encoding="utf-8"))
        if match and match.group(1).strip() == "1.2":
            return "scorm12"
    return "scorm2004"


def course_title(folder: Path) -> str:
    page = folder / "index.html"
    match = re.search(r"<title>(.*?)</title>", page.read_text(encoding="utf-8"), re.S)
    return html.unescape(match.group(1)).strip() if match else folder.name


def mock_lms_page(folder: Path, lms: str) -> bytes:
    version = "1.2" if lms == "scorm12" else "2004"
    title = course_title(folder)
    template = (TEMPLATE_DIR / "mock_lms.html").read_text(encoding="utf-8")
    page = _fill(template, {
        "TITLE": _html_text(title),
        "VERSION_JSON": _script_json(version),
        "STORE_KEY_JSON": _script_json(f"scorm-scorcher-mock:{title}:{version}"),
    })
    return page.encode("utf-8")


class PreviewHandler(SimpleHTTPRequestHandler):
    """Static files with single-range support, no caching, quiet logging,
    and the mock LMS page at /__lms__/."""

    def __init__(self, *args, lms_page: bytes | None = None, **kwargs):
        self.lms_page = lms_page
        self._range: tuple[int, int] | None = None
        super().__init__(*args, **kwargs)

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):
        self._range = None
        path_only = self.path.split("?", 1)[0]
        if path_only in ("/__lms__", LMS_PATH):
            return self._send_lms_page()

        header = self.headers.get("Range")
        path = self.translate_path(self.path)
        if not header or os.path.isdir(path):
            return super().send_head()
        match = _RANGE.match(header.strip())
        if not match or not os.path.isfile(path):
            return super().send_head()   # several ranges or a missing file: normal reply

        f = open(path, "rb")
        size = os.fstat(f.fileno()).st_size
        first, last = match.groups()
        if first == "":                  # "bytes=-500": the last 500 bytes
            start, end = max(0, size - int(last or 0)), size - 1
        else:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        if start >= size or start > end:
            f.close()
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None

        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Last-Modified", self.date_time_string(os.fstat(f.fileno()).st_mtime))
        self.end_headers()
        self._range = (start, end)
        return f

    def _send_lms_page(self):
        if self.lms_page is None:
            self.send_error(404, "The mock LMS is off (--lms none).")
            return None
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(self.lms_page)))
        self.end_headers()
        return io.BytesIO(self.lms_page)

    def copyfile(self, source, outputfile):
        try:
            if self._range is None:
                shutil.copyfileobj(source, outputfile)
                return
            start, end = self._range
            source.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = source.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                outputfile.write(chunk)
                remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass   # the browser cancelled the request (normal while seeking video)

    def log_request(self, code="-", size="-"):
        if str(code)[:1] in ("4", "5"):   # only errors; video ranges are noisy
            super().log_request(code, size)


def make_server(folder: Path, port: int, lms: str) -> ThreadingHTTPServer:
    """A server for folder on 127.0.0.1:port (port 0 picks a free one)."""
    lms_page = None if lms == "none" else mock_lms_page(folder, lms)
    handler = partial(PreviewHandler, directory=str(folder), lms_page=lms_page)
    return ThreadingHTTPServer(("127.0.0.1", port), handler)
