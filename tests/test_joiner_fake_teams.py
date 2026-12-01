"""Runs the join flow against a fake Teams page set in a real headless Chromium."""
import functools
import http.server
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from teams_autojoin.schedule import Settings

CHROMIUM = os.environ.get("TEST_CHROMIUM", "/opt/pw-browsers/chromium")
pytestmark = pytest.mark.skipif(not Path(CHROMIUM).exists() and not os.environ.get("TEST_CHROMIUM"), reason="no Chromium")


@pytest.fixture(scope="module")
def server():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(Path(__file__).parent / "fake_teams"))
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def _exe():
    p = Path(CHROMIUM)
    if p.is_dir():
        for cand in p.rglob("chrome"):
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    return str(p)


def test_join_turns_off_mic_and_camera_then_leaves(server, tmp_path):
    from playwright.sync_api import sync_playwright

    from teams_autojoin.joiner import attend, join_meeting, open_browser

    settings = Settings(browser=_exe())
    with sync_playwright() as pw:
        ctx = open_browser(pw, tmp_path / "profile", settings, headless=True)
        page = join_meeting(ctx, f"{server}/launcher.html", settings, timeout_s=30)
        assert "meeting.html" in page.url
        assert "cam=false" in page.url and "mic=false" in page.url
        assert "Headless" not in page.evaluate("navigator.userAgent")  # Teams rejects headless browsers
        # attend() with an end time already reached leaves straight away
        attend(ctx, f"{server}/launcher.html", datetime.now() + timedelta(seconds=1), settings)
        ctx.close()
