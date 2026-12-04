"""Live status file (status.json) that the WhatsApp bot and other tools read.

{
  "state": "idle" | "joining" | "lobby" | "in_meeting" | "error",
  "class": "Phonetics And Phonology WORKSHOP03" | null,
  "class_start": "...", "class_end": "...",
  "since": "2026-12-02 20:43:45",       # when the state last changed (PKT)
  "updated": "2026-12-02 21:20:05",     # heartbeat; stale means the app isn't running
  "upcoming": [{"name", "start", "end"}],
  "events": [{"id": 12, "time", "kind": "joined"|"lobby"|"left"|"rejoining"|"error"|"started", "text"}]
}
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .schedule import Occurrence
from .schedule import now as pk_now

STATUS_FILE = Path(__file__).resolve().parent.parent / "status.json"
QUIZ_REPORT_FILE = STATUS_FILE.with_name("quiz_report.json")
QUIZ_REQUEST = STATUS_FILE.with_name("quiz.request")
# The WhatsApp bot creates SCREENSHOT_REQUEST; the app answers by saving SCREENSHOT_FILE and deleting the request.
SCREENSHOT_REQUEST = STATUS_FILE.with_name("screenshot.request")
SCREENSHOT_FILE = STATUS_FILE.with_name("screenshot.png")
MAX_EVENTS = 50
FMT = "%Y-%m-%d %H:%M:%S"

_lock = threading.Lock()
_status: dict = {
    "state": "idle",
    "class": None,
    "since": None,
    "updated": None,
    "upcoming": [],
    "events": [],
    "quizzes": [],
    "last_quiz_report": None,
}


def _load() -> None:
    try:
        old = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        _status["events"] = old.get("events", [])[-MAX_EVENTS:]
        _status["quizzes"] = old.get("quizzes", [])
        _status["last_quiz_report"] = old.get("last_quiz_report")
    except Exception:  # noqa: BLE001 - first run or unreadable file
        pass


_load()


def _write() -> None:
    _status["updated"] = pk_now().strftime(FMT)
    tmp = STATUS_FILE.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(_status, indent=2), encoding="utf-8")
        os.replace(tmp, STATUS_FILE)
    except OSError:
        pass  # status is a convenience; never let it break joining


def heartbeat() -> None:
    with _lock:
        _write()


def set_state(state: str, occ: Occurrence | None = None) -> None:
    with _lock:
        if state != _status.get("state") or (occ and occ.name != _status.get("class")):
            _status["since"] = pk_now().strftime(FMT)
        _status["state"] = state
        if occ is not None:
            _status["class"] = occ.name
            _status["class_start"] = occ.start.strftime(FMT)
            _status["class_end"] = occ.end.strftime(FMT)
        elif state == "idle":
            _status["class"] = _status["class_start"] = _status["class_end"] = None
        _write()


def event(kind: str, text: str) -> None:
    with _lock:
        last_id = _status["events"][-1]["id"] if _status["events"] else 0
        _status["events"].append({"id": last_id + 1, "time": pk_now().strftime(FMT), "kind": kind, "text": text})
        _status["events"] = _status["events"][-MAX_EVENTS:]
        _write()


def set_upcoming(occs: list[Occurrence]) -> None:
    with _lock:
        _status["upcoming"] = [
            {"name": o.name, "start": o.start.strftime(FMT), "end": o.end.strftime(FMT)} for o in occs
        ]
        _write()


def set_quizzes(quizzes: list[dict]) -> None:
    with _lock:
        _status["quizzes"] = quizzes
        _write()


def set_quiz_report(summary: dict | None) -> None:
    with _lock:
        _status["last_quiz_report"] = summary
        _write()


def get_quizzes() -> list[dict]:
    with _lock:
        return list(_status.get("quizzes") or [])


def mark_quiz_solved(quiz_id: str, url: str = "", score_display: str = "") -> None:
    """Mark a matching quiz entry in status.json as solved with its score."""
    with _lock:
        quizzes = list(_status.get("quizzes") or [])
        changed = False
        for q in quizzes:
            if (quiz_id and q.get("quiz_id") == quiz_id) or (url and q.get("url") == url):
                q["solved"] = True
                q["status"] = "completed"
                if score_display:
                    q["score_display"] = score_display
                changed = True
        if changed:
            _status["quizzes"] = quizzes
            _write()


def consume_quiz_request() -> dict | None:
    """Read and remove a pending quiz.request created by the WhatsApp bot, if present."""
    if not QUIZ_REQUEST.exists():
        return None
    try:
        raw = QUIZ_REQUEST.read_text(encoding="utf-8")
        return json.loads(raw) if raw.strip().startswith("{") else {"target": raw.strip(), "auto_submit": True}
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            QUIZ_REQUEST.unlink()
        except OSError:
            pass


def serve_screenshot(page) -> bool:
    """If a screenshot was requested, save the class window to screenshot.png. Returns True if one was taken."""
    if not SCREENSHOT_REQUEST.exists():
        return False
    tmp = SCREENSHOT_FILE.with_name("screenshot.tmp.png")
    try:
        page.screenshot(path=str(tmp), timeout=15_000)
        os.replace(tmp, SCREENSHOT_FILE)
        return True
    except Exception:  # noqa: BLE001 - the bot times out and says so
        return False
    finally:
        try:
            SCREENSHOT_REQUEST.unlink()
        except OSError:
            pass
