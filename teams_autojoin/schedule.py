"""Timetable loading and "what class is on now / next" logic."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

# All class times (LMS and timetable.json) are Pakistan Standard Time, UTC+5, no daylight saving.
# The app uses this clock whatever time zone the computer or server is set to.
PKT = timezone(timedelta(hours=5), "PKT")


def now() -> datetime:
    """Current Pakistan time, as a naive datetime (the form every class time is stored in)."""
    return datetime.now(PKT).replace(tzinfo=None)


class TimetableError(ValueError):
    pass


@dataclass(frozen=True)
class ClassSlot:
    name: str
    days: tuple[int, ...]  # 0 = Monday ... 6 = Sunday
    start: time
    end: time
    link: str

    def occurrence_on(self, day: datetime) -> tuple[datetime, datetime] | None:
        """Start/end datetimes of this class on the given calendar day, if it runs that day."""
        if day.weekday() not in self.days:
            return None
        start = datetime.combine(day.date(), self.start)
        end = datetime.combine(day.date(), self.end)
        if end <= start:  # class runs past midnight
            end += timedelta(days=1)
        return start, end


@dataclass(frozen=True)
class Occurrence:
    name: str
    start: datetime
    end: datetime
    link: str  # Teams meeting link, or an LMS page that contains one


@dataclass
class Settings:
    join_minutes_early: int = 2
    leave_minutes_late: int = 0
    browser: str = "msedge"  # "msedge", "chrome", or "chromium"
    guest_name: str = ""
    camera_off: bool = True
    mic_off: bool = True
    headless: bool = False  # true = run the browser hidden (for servers with nobody logged in)
    # Keep the class browser light so other programs on the machine aren't slowed down.
    low_resource: bool = True  # lighter Chrome flags and a smaller window
    mute_audio: bool = True  # nobody listens on a server; skip playing the class sound
    incoming_video_off: bool = True  # ask Teams not to download/draw other people's video
    # Read class times from the LMS (AIOU / AAGHI Moodle). Set use_lms to false to use only "classes" below.
    use_lms: bool = True
    lms_url: str = "https://lms.aiou.edu.pk"
    lms_class_pattern: str = "WORKSHOP"  # course activities whose name matches this are classes
    lms_class_minutes: int = 120  # used when the LMS doesn't say when a class ends
    lms_rescan_hours: int = 3
    # Automated quiz detection, extraction, multi-source verification, and reporting.
    quiz_detect: bool = True
    quiz_notify: bool = True
    quiz_auto_solve_in_progress: bool = True
    quiz_auto_start: bool = False  # safety default: never start a timed/graded attempt unprompted
    quiz_auto_submit: bool = False  # set true (or pass --auto-submit) to submit automatically
    quiz_human_delay: bool = True  # pace answers naturally (~15-30 min for 30 MCQs)
    quiz_min_question_delay_seconds: float = 30.0
    quiz_max_question_delay_seconds: float = 55.0
    quiz_confidence_threshold: float = 0.65
    quiz_min_sources: int = 2
    quiz_require_manual_review: bool = False
    quiz_check_interval_seconds: int = 20
    quiz_sources: list[str] = field(
        default_factory=lambda: ["wikipedia", "wiktionary", "dictionary", "wikidata", "duckduckgo"]
    )
    quiz_ai_providers: dict = field(default_factory=dict)  # optional {gemini/openai/anthropic/ollama: {...}}


def _parse_time(value: str, where: str) -> time:
    try:
        hour, minute = value.strip().split(":")
        return time(int(hour), int(minute))
    except Exception as exc:  # noqa: BLE001
        raise TimetableError(f'{where}: time "{value}" must look like 09:30 (24-hour)') from exc


def _parse_days(value, where: str) -> tuple[int, ...]:
    if isinstance(value, str):
        value = [value]
    days = []
    for item in value:
        key = str(item).strip().lower()[:3]
        if key not in DAY_NAMES:
            raise TimetableError(f'{where}: unknown day "{item}" (use Mon, Tue, Wed, Thu, Fri, Sat, Sun)')
        days.append(DAY_NAMES.index(key))
    if not days:
        raise TimetableError(f"{where}: list at least one day")
    return tuple(sorted(set(days)))


def load_timetable(path: str | Path) -> tuple[list[ClassSlot], Settings]:
    path = Path(path)
    if not path.exists():
        return [], Settings()  # no file: read everything from the LMS with default settings
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TimetableError(f"{path} is not valid JSON: {exc}") from exc

    settings = Settings(**{k: v for k, v in (data.get("settings") or {}).items() if k in Settings.__annotations__})

    slots = []
    for i, raw in enumerate(data.get("classes") or [], start=1):
        name = str(raw.get("name") or f"Class {i}")
        where = f'Class "{name}"'
        link = str(raw.get("link") or "").strip()
        if "PASTE-YOUR" in link:
            continue  # example entry the user hasn't filled in
        if not link.startswith("https://"):
            raise TimetableError(f"{where}: link must be the full Teams meeting link starting with https://")
        slots.append(
            ClassSlot(
                name=name,
                days=_parse_days(raw.get("days") or [], where),
                start=_parse_time(str(raw.get("start", "")), where),
                end=_parse_time(str(raw.get("end", "")), where),
                link=link,
            )
        )
    if not slots:
        if not settings.use_lms:
            raise TimetableError(f"{path} has no classes listed and use_lms is false")
    return slots, settings


def weekly_occurrences(slots: list[ClassSlot], now: datetime) -> list[Occurrence]:
    """Concrete dates for the weekly timetable, from yesterday to a week ahead."""
    found = []
    for day_offset in range(-1, 8):
        day = now + timedelta(days=day_offset)
        for slot in slots:
            occ = slot.occurrence_on(day)
            if occ:
                found.append(Occurrence(slot.name, occ[0], occ[1], slot.link))
    return found


def current_class(occurrences: list[Occurrence], now: datetime, settings: Settings) -> Occurrence | None:
    """The class that should be joined right now (inside its join window), if any."""
    early = timedelta(minutes=settings.join_minutes_early)
    late = timedelta(minutes=settings.leave_minutes_late)
    live = [o for o in occurrences if o.start - early <= now < o.end + late]
    if not live:
        return None
    occ = min(live, key=lambda o: o.start)
    return Occurrence(occ.name, occ.start, occ.end + late, occ.link)


def upcoming(occurrences: list[Occurrence], now: datetime, count: int = 10) -> list[Occurrence]:
    """The next `count` classes that have not ended yet."""
    return sorted((o for o in occurrences if o.end > now), key=lambda o: o.start)[:count]
