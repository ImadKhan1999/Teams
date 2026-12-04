"""Drives Teams on the web in a real browser: open meeting link, turn off mic/camera, join, leave."""

from __future__ import annotations

import logging
import time as _time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, Playwright
from playwright.sync_api import TimeoutError as PWTimeout

from .schedule import Settings
from .schedule import now as pk_now

log = logging.getLogger("teams_autojoin")

TEAMS_HOME = "https://teams.microsoft.com/"
MAX_REJOINS = 3

# Teams changes its page often, so every step tries several selectors.
CONTINUE_IN_BROWSER = [
    'button[data-tid="joinOnWeb"]',
    'button:has-text("Continue on this browser")',
    'button:has-text("Join on the web instead")',
    'a:has-text("Join on the web instead")',
    'button:has-text("Use the web app instead")',
]
NAME_INPUT = [
    'input[data-tid="prejoin-display-name-input"]',
    'input[placeholder*="name" i]',
]
JOIN_BUTTON = [
    'button[data-tid="prejoin-join-button"]',
    'button#prejoin-join-button',
    'button:has-text("Join now")',
]
LEAVE_BUTTON = [
    'button#hangup-button',
    'button[data-tid="hangup-main-btn"]',
    'button[data-tid="call-hangup"]',
    'button[aria-label^="Leave" i]',
    'button:has-text("Leave")',
]
# Chrome switches that cut memory and CPU for a single-purpose class browser on a shared server.
LOW_RESOURCE_ARGS = [
    "--window-size=1280,720",  # a smaller window means less video to draw
    "--disable-gpu",  # servers/VMs have no real GPU; emulating one costs more CPU than skipping it
    "--disable-software-rasterizer",
    "--disable-extensions",
    "--disable-component-extensions-with-background-pages",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-default-apps",
    "--disable-sync",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-breakpad",
    "--renderer-process-limit=3",
    # One process per site is a security feature for everyday browsing; this browser only opens
    # the LMS, Microsoft sign-in and Teams, so share processes to save several hundred MB.
    "--disable-site-isolation-trials",
    "--disable-features=IsolateOrigins,site-per-process,Translate,MediaRouter,OptimizationHints,"
    "AutofillServerCommunication,InterestFeedContentSuggestions",
]

# Teams menu entries that stop downloading and drawing other people's video.
VIDEO_MENU_BUTTONS = [
    'button[data-tid="view-mode-button"]',
    'button#view-mode-button',
    'button[aria-label="View" i]',
    'button#callingButtons-showMoreBtn',
    'button[data-tid="more-button"]',
    'button[aria-label="More" i]',
    'button[aria-label^="More actions" i]',
]
INCOMING_VIDEO_OFF_RE = r"turn off incoming video"

ACCOUNT_TILE = [
    'div[data-test-id="list-item-0"]',
    '#tilesHolder div[role="button"]',
    'div.table[role="button"]',
]
LOBBY_TEXT = [
    "let you in soon",
    "Someone in the meeting should let you in",
    "waiting for others to join",
]

# Turns off any pre-join switch for camera/mic that is currently on.
# kind is "camera" or "mic". Returns how many switches it clicked.
TOGGLE_OFF_JS = """
(kind) => {
  const words = kind === 'camera' ? ['camera', 'video'] : ['microphone', 'mic', 'mute', 'audio'];
  const tids = kind === 'camera' ? ['toggle-video', 'prejoin-video-toggle'] : ['toggle-mute', 'prejoin-mic-toggle'];
  const els = [...document.querySelectorAll('[role="switch"], input[type="checkbox"], [data-tid]')];
  let clicked = 0;
  for (const el of els) {
    const tid = (el.getAttribute('data-tid') || '').toLowerCase();
    const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '')).toLowerCase();
    const matches = tids.includes(tid) || (el.getAttribute('role') === 'switch' && words.some(w => label.includes(w)));
    if (!matches) continue;
    const on = el.getAttribute('aria-checked') === 'true' || el.checked === true;
    if (on) { el.click(); clicked++; }
  }
  return clicked;
}
"""


def _first_visible(page: Page, selectors: list[str], timeout_ms: int = 0):
    """Return the first visible element matching any selector, polling up to timeout_ms."""
    deadline = _time.monotonic() + timeout_ms / 1000
    while True:
        for sel in selectors:
            loc = page.locator(sel).first
            try:
                if loc.is_visible():
                    return loc
            except Exception:  # noqa: BLE001 - page may be navigating
                pass
        if _time.monotonic() >= deadline:
            return None
        page.wait_for_timeout(500)


def _page_has_text(page: Page, texts: list[str]) -> bool:
    try:
        body = page.inner_text("body", timeout=2000)
    except Exception:  # noqa: BLE001
        return False
    return any(t.lower() in body.lower() for t in texts)


def open_browser(pw: Playwright, profile_dir: Path, settings: Settings, headless: bool = False) -> BrowserContext:
    """Launch a browser with its own saved profile so the Teams sign-in is remembered."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    kwargs = dict(
        user_data_dir=str(profile_dir),
        headless=headless,
        no_viewport=True,
        args=[
            # Answer the camera/mic permission prompt automatically; we switch them off before joining.
            "--use-fake-ui-for-media-stream",
            "--disable-notifications",
        ]
        + (LOW_RESOURCE_ARGS if settings.low_resource else ["--start-maximized"])
        + (["--mute-audio"] if settings.mute_audio else []),
        permissions=["microphone", "camera"],
    )
    if settings.browser in ("msedge", "chrome"):
        kwargs["channel"] = settings.browser
    elif settings.browser not in ("", "chromium"):
        kwargs["executable_path"] = settings.browser  # full path to a Chromium-based browser
    if headless:
        if not settings.low_resource:
            kwargs["args"].append("--window-size=1366,768")
        kwargs["no_viewport"] = False
        kwargs["viewport"] = {"width": 1280, "height": 720} if settings.low_resource else {"width": 1366, "height": 768}
        ua = _normal_user_agent(pw, kwargs)
        if ua:
            kwargs["user_agent"] = ua
    return pw.chromium.launch_persistent_context(**kwargs)


_UA_CACHE: dict[str, str] = {}


def _normal_user_agent(pw: Playwright, kwargs: dict) -> str:
    """Hidden browsers say "HeadlessChrome" in their user agent, which Teams refuses. Use the normal one."""
    key = kwargs.get("channel") or kwargs.get("executable_path") or "chromium"
    if key not in _UA_CACHE:
        launch = {k: kwargs[k] for k in ("channel", "executable_path") if k in kwargs}
        try:
            browser = pw.chromium.launch(headless=True, **launch)
        except Exception:  # noqa: BLE001 - e.g. Chrome finishing an update on first launch; try once more
            _time.sleep(5)
            browser = pw.chromium.launch(headless=True, **launch)
        try:
            ua = browser.new_page().evaluate("navigator.userAgent")
        finally:
            browser.close()
        _UA_CACHE[key] = ua.replace("HeadlessChrome", "Chrome")
    return _UA_CACHE[key]


def _get_page(context: BrowserContext) -> Page:
    return context.pages[0] if context.pages else context.new_page()


def join_meeting(context: BrowserContext, link: str, settings: Settings, timeout_s: int = 180) -> Page:
    """Open the meeting link and get into the meeting (or its lobby). Raises RuntimeError on failure."""
    page = _get_page(context)
    log.info("Opening meeting link")
    page.goto(link, wait_until="domcontentloaded", timeout=60_000)

    deadline = _time.monotonic() + timeout_s
    toggled = False
    idle_since = _time.monotonic()
    while _time.monotonic() < deadline:
        # 0. Microsoft "Pick an account" screen: choose the signed-in account.
        if "login.microsoftonline.com" in page.url or "login.live.com" in page.url:
            tile = _first_visible(page, ACCOUNT_TILE)
            if tile:
                log.info("Choosing the signed-in Microsoft account")
                tile.click()
                page.wait_for_timeout(4000)
                continue


        # 1. Launcher page: choose the browser instead of the desktop app.
        btn = _first_visible(page, CONTINUE_IN_BROWSER)
        if btn:
            log.info("Choosing 'continue on this browser'")
            btn.click()
            page.wait_for_timeout(3000)
            continue

        # 2. Already in the call (e.g. retried) or waiting in the lobby.
        if _first_visible(page, LEAVE_BUTTON):
            log.info("In the meeting")
            return page
        if _page_has_text(page, LOBBY_TEXT):
            log.info("Waiting in the lobby for the teacher to let us in")
            return page

        # 3. Pre-join screen.
        join = _first_visible(page, JOIN_BUTTON)
        if join:
            name_box = _first_visible(page, NAME_INPUT)
            if name_box and settings.guest_name and not name_box.input_value():
                name_box.fill(settings.guest_name)
            # Give the device toggles a moment to render, then switch them off.
            page.wait_for_timeout(2000)
            if settings.camera_off:
                n = page.evaluate(TOGGLE_OFF_JS, "camera")
                log.info("Camera switched off" if n else "Camera already off")
            if settings.mic_off:
                n = page.evaluate(TOGGLE_OFF_JS, "mic")
                log.info("Microphone switched off" if n else "Microphone already off")
            toggled = True
            page.wait_for_timeout(1000)
            log.info("Clicking 'Join now'")
            join.click()
            page.wait_for_timeout(5000)
            continue

        # 4. Still on the LMS page: the class link usually opens only at start time. Reload until it does.
        if "teams." not in page.url and _time.monotonic() - idle_since > 30:
            log.info("Class link not open yet; checking again")
            page.goto(link, wait_until="domcontentloaded", timeout=60_000)
            idle_since = _time.monotonic()
            continue

        page.wait_for_timeout(1000)

    hint = "" if toggled else " Are you signed in? Run 'login' first."
    raise RuntimeError(f"Could not get into the meeting within {timeout_s}s.{hint}")


def turn_off_incoming_video(page: Page) -> bool:
    """Best effort: pick "Turn off incoming video(s)" from the meeting's View or More menu."""
    import re

    pattern = re.compile(INCOMING_VIDEO_OFF_RE, re.I)
    for sel in VIDEO_MENU_BUTTONS:
        btn = page.locator(sel).first
        try:
            if not btn.is_visible():
                continue
            btn.click()
            page.wait_for_timeout(1000)
            item = page.get_by_role("menuitem", name=pattern).or_(page.get_by_role("menuitemcheckbox", name=pattern)).first
            if item.is_visible():
                item.click()
                page.wait_for_timeout(500)
                return True
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
        except Exception:  # noqa: BLE001 - menu layout differs between Teams versions
            try:
                page.keyboard.press("Escape")
            except Exception:  # noqa: BLE001
                pass
    return False


def meeting_still_running(page: Page) -> bool:
    """True while we are in the call or waiting in its lobby."""
    if page.is_closed():
        return False
    return bool(_first_visible(page, LEAVE_BUTTON)) or _page_has_text(page, LOBBY_TEXT)


def leave_meeting(page: Page) -> None:
    if page.is_closed():
        return
    btn = _first_visible(page, LEAVE_BUTTON)
    if btn:
        log.info("Leaving the meeting")
        try:
            btn.click()
            page.wait_for_timeout(2000)
        except PWTimeout:
            pass
    page.goto("about:blank")


def attend(context: BrowserContext, link: str, end: datetime, settings: Settings, name: str = "the class") -> None:
    """Join the class, stay until `end`, then leave. Rejoins if dropped while the class is still on."""
    from datetime import timedelta

    from . import status

    page = None
    gone_since = None
    drops = 0
    state = None
    next_checkin = pk_now() + timedelta(minutes=10)
    joined_once = False
    seen_quizzes: set[str] = set()
    while pk_now() < end:
        if page is None:
            try:
                status.set_state("joining")
                page = join_meeting(context, link, settings)
                gone_since = None
            except Exception as exc:  # noqa: BLE001
                log.warning("Join failed: %s. Retrying in 60s.", exc)
                status.event("error", f"Couldn't join {name} yet: {exc}. Retrying in 1 minute.")
                _wait(context, end, 60, settings=settings, class_name=name, seen_quizzes=seen_quizzes)
                continue

        in_call = not page.is_closed() and bool(_first_visible(page, LEAVE_BUTTON))
        in_lobby = not in_call and not page.is_closed() and _page_has_text(page, LOBBY_TEXT)
        new_state = "in_meeting" if in_call else "lobby" if in_lobby else None
        if new_state and new_state != state:
            state = new_state
            status.set_state(state)
            if state == "in_meeting":
                status.event("joined", f"{'Rejoined' if joined_once else 'Joined'} {name} (mic and camera off).")
                joined_once = True
                if settings.incoming_video_off:
                    page.wait_for_timeout(3000)  # let the call toolbar settle
                    ok = turn_off_incoming_video(page)
                    log.info("Incoming video turned off to save CPU" if ok else "Couldn't find Teams' 'Turn off incoming video'; leaving video on")
            else:
                status.event("lobby", f"Waiting in the lobby of {name} for the teacher to let you in.")

        if new_state:
            gone_since = None
            if pk_now() >= next_checkin:
                log.info("Still %s", "in the meeting" if in_call else "waiting in the lobby")
                next_checkin = pk_now() + timedelta(minutes=10)
            status.heartbeat()
        else:
            # Teams can briefly hide its toolbar; only act after 90s of no call UI.
            gone_since = gone_since or pk_now()
            if (pk_now() - gone_since).total_seconds() > 90:
                drops += 1
                state = None
                if drops > MAX_REJOINS:
                    log.info("Meeting has ended; not rejoining again")
                    status.event("left", f"{name} meeting ended, so the app left.")
                    page = None
                    break
                log.info("Meeting seems to have ended or we were dropped; rejoining in 60s")
                status.event("rejoining", f"Dropped from {name}. Rejoining in 1 minute.")
                page = None
                _wait(context, end, 60, settings=settings, class_name=name, seen_quizzes=seen_quizzes)
                continue
        _wait(context, end, 30, settings=settings, class_name=name, seen_quizzes=seen_quizzes)

    if page is not None:
        leave_meeting(page)
        status.event("left", f"{name} is over. Left the meeting.")
    log.info("Class over")
    status.set_state("idle")


def _check_open_pages_for_quizzes(pages: list[Page], settings: Settings, class_name: str, seen_quizzes: set[str]) -> None:
    """Best-effort, non-blocking check for live quiz/poll questions on active browser pages."""
    from .quiz_solver import solve_from_page

    for p in pages:
        try:
            solve_from_page(
                p,
                settings,
                course_hint=class_name,
                title_hint=f"{class_name} Quiz".strip(),
                seen_signatures=seen_quizzes,
            )
        except Exception as exc:  # noqa: BLE001 - never interrupt meeting attendance
            log.debug("Quiz watch check skipped: %s", exc)


def _wait(
    context: BrowserContext,
    end: datetime,
    seconds: int,
    settings: Settings | None = None,
    class_name: str = "",
    seen_quizzes: set[str] | None = None,
) -> None:
    """Wait up to `seconds` (not past `end`) while keeping the browser responsive.

    Never use time.sleep() while a browser is open: Playwright's sync API only answers the browser
    while it is running, and new tabs, iframes and workers (which Teams uses heavily) stall until it does.
    """
    from . import status

    deadline = _time.monotonic() + max(0.0, min(seconds, (end - pk_now()).total_seconds()))
    quiz_checked = False
    while True:
        left = deadline - _time.monotonic()
        if left <= 0:
            return
        pages = [p for p in context.pages if not p.is_closed()]
        if not pages:
            _time.sleep(left)
            return
        try:
            status.serve_screenshot(pages[0])  # answers a WhatsApp "ss" request within ~2 seconds
            if (
                not quiz_checked
                and settings is not None
                and settings.quiz_detect
                and settings.quiz_auto_solve_in_progress
            ):
                quiz_checked = True
                _check_open_pages_for_quizzes(
                    pages,
                    settings,
                    class_name,
                    seen_quizzes if seen_quizzes is not None else set(),
                )
            pages[0].wait_for_timeout(min(2.0, left) * 1000)
        except Exception:  # noqa: BLE001 - page closed while waiting
            _time.sleep(min(2.0, max(0.0, left)))
