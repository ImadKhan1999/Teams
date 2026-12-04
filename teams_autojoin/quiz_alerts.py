"""WhatsApp alerts for LMS quizzes: when a new quiz appears, when it opens, and before it closes.

The alerts only say that a quiz exists and when it opens and closes (Pakistan time), with its link.
They never open an attempt, read questions or answer anything.
State is kept in quizzes_seen.json so each alert goes out once, even across restarts.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

STATE_FILE = Path(__file__).resolve().parent.parent / "quizzes_seen.json"

# "Opens: Friday, 4 December 2026, 6:00 PM", "Closed: ...", "Due: ...", "The quiz will not be available until ..."
_DATE = r"(?:[A-Za-z]+, )?(\d{1,2} [A-Za-z]+ \d{4}),? (\d{1,2}:\d{2} *[AP]M)"
OPEN_RE = re.compile(r"(?:Opens?|Opened|Available from|not be available until)\s*:?\s*" + _DATE, re.I)
CLOSE_RE = re.compile(r"(?:Closes?|Closed|Due|will close(?: on)?)\s*:?\s*" + _DATE, re.I)


def _parse(match: re.Match | None) -> datetime | None:
    if not match:
        return None
    try:
        return datetime.strptime(f"{match.group(1)} {match.group(2).replace(' ', '').upper()}", "%d %B %Y %I:%M%p")
    except ValueError:
        return None


def quiz_times(quiz: dict) -> tuple[datetime | None, datetime | None]:
    """(opens, closes) in PKT, from the quiz page dates or the course page's "Available from" note."""
    text = f"{quiz.get('info', '')}\n{quiz.get('avail', '')}"
    opens = _parse(OPEN_RE.search(text))
    closes = _parse(CLOSE_RE.search(text))
    if closes is None:  # restriction note: "Available from X" ... "until Y"
        closes = _parse(re.search(r"until\s+" + _DATE, quiz.get("avail", ""), re.I))
    return opens, closes


def _fmt(when: datetime | None) -> str:
    return f"{when:%a %d %b, %I:%M %p}" if when else "not shown"


def _times_line(opens: datetime | None, closes: datetime | None) -> str:
    return f"Opens {_fmt(opens)}, closes {_fmt(closes)} (PKT)."


def load_state(path: Path = STATE_FILE) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - first run or unreadable file
        return {}


def save_state(state: dict, path: Path = STATE_FILE) -> None:
    try:
        path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except OSError:
        pass


def alerts_for(quizzes: list[dict], state: dict, now: datetime, remind_hours: int = 12) -> list[str]:
    """Messages to send now, updating `state` in place so each goes out once.

    - "new": a quiz not seen before (skipped if it has already closed).
    - "open": the quiz's open time has passed and it hasn't closed.
    - "remind": the quiz closes within `remind_hours`.
    """
    messages = []
    for quiz in quizzes:
        seen = state.setdefault(quiz["id"], {"name": quiz["name"]})
        opens, closes = quiz_times(quiz)
        title = f"{quiz['course']}: {quiz['name']}"
        if closes and closes <= now:
            seen.update(new=True, open=True, remind=True)  # already over; never alert
            continue
        is_open = (opens is None or opens <= now)
        if not seen.get("new"):
            seen["new"] = True
            state_word = "is open now" if is_open and opens else "is on the LMS"
            messages.append(f"📝 New quiz {state_word}. {title}. {_times_line(opens, closes)} {quiz['url']}")
            if is_open:
                seen["open"] = True
        elif not seen.get("open") and opens and opens <= now:
            seen["open"] = True
            messages.append(f"📝 Quiz is open now. {title}. Closes {_fmt(closes)} PKT. {quiz['url']}")
        if closes and not seen.get("remind") and closes - now <= timedelta(hours=remind_hours):
            seen["remind"] = True
            left = closes - now
            hours, mins = int(left.total_seconds() // 3600), int(left.total_seconds() % 3600 // 60)
            messages.append(f"⏰ Quiz closes in {hours}h {mins}m ({_fmt(closes)} PKT). {title}. {quiz['url']}")
    return messages
