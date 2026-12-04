"""Find class (workshop) times and links in the AIOU / AAGHI Moodle LMS.

Each course page lists one URL activity per class, named like
    WORKSHOP02|9056|G2214|16BH|Tue-01-Dec-2026 08:40 PM
with "Available from <start>" / "Available until <end>" restrictions. The activity's
link (mod/url/view.php?id=...) redirects to the Teams meeting once it opens.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from playwright.sync_api import BrowserContext, Page

from .schedule import Occurrence, Settings

log = logging.getLogger("teams_autojoin")

# "Tue-01-Dec-2026 08:40 PM"
WHEN_RE = re.compile(r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)-(\d{1,2}-[A-Za-z]{3}-\d{4}) +(\d{1,2}:\d{2} *[AP]M)", re.I)
# "Available until 30 November 2026, 10:40 PM"
UNTIL_RE = re.compile(r"until (\d{1,2} [A-Za-z]+ \d{4}), (\d{1,2}:\d{2} *[AP]M)", re.I)

# Runs in the course page; returns every activity with its name, availability text and module id.
ACTIVITIES_JS = """
() => [...document.querySelectorAll('li.activity')].map(li => ({
  id: (li.id || '').replace('module-', ''),
  mod: ((li.className.match(/modtype_(\\w+)/) || [])[1] || ''),
  name: ((li.querySelector('.instancename') || li).innerText || '').split('\\n')[0].trim(),
  avail: ((li.querySelector('.availabilityinfo') || {}).innerText || '').trim(),
}))
"""

COURSE_LINKS_JS = """
() => [...new Set([...document.querySelectorAll('a[href*="/course/view.php?id="]')]
  .map(a => a.href.split('#')[0]))]
"""


def parse_activity(act: dict, course_name: str, base_url: str, settings: Settings) -> Occurrence | None:
    """Turn one LMS activity into a class occurrence if its name contains a class date/time."""
    if act.get("mod") not in ("url", "msteams", "teams", "page"):
        return None
    if not re.search(settings.lms_class_pattern, act.get("name", ""), re.I):
        return None
    when = WHEN_RE.search(act["name"])
    if not when or not act.get("id"):
        return None
    start = datetime.strptime(f"{when.group(1)} {when.group(2).replace(' ', '').upper()}", "%d-%b-%Y %I:%M%p")
    end = start + timedelta(minutes=settings.lms_class_minutes)
    until = UNTIL_RE.search(act.get("avail", ""))
    if until:
        try:
            end = datetime.strptime(f"{until.group(1)} {until.group(2).replace(' ', '').upper()}", "%d %B %Y %I:%M%p")
        except ValueError:
            pass
    label = act["name"].split("|")[0].strip()
    return Occurrence(
        name=f"{course_name} {label}".strip(),
        start=start,
        end=end,
        link=f"{base_url}/mod/{act['mod']}/view.php?id={act['id']}",
    )


def _signed_in(page: Page) -> bool:
    return "login.microsoftonline.com" not in page.url and "/login/" not in page.url


def _course_name(page: Page) -> str:
    title = page.title()  # "Course: 9056|G2214|PHONETICS AND PHONOLOGY | AAGHI LMS"
    title = title.removeprefix("Course:").split(" | ")[0].strip()
    return title.split("|")[-1].strip().title() or title


# Runs on a quiz's info page (mod/quiz/view.php). Only reads text: it never starts an attempt or touches a form.
QUIZ_INFO_JS = """
() => {
  const pick = (sel) => [...document.querySelectorAll(sel)].map(e => e.innerText.trim()).filter(Boolean);
  const dates = pick('[data-region="activity-dates"] div, .activity-dates div, .quizinfo p, .box.quizinfo p');
  return [...new Set(dates)].join('\\n');
}
"""


def quiz_from_activity(act: dict, course_name: str, base_url: str) -> dict | None:
    """A quiz activity on a course page, as {id, course, name, avail, url}."""
    if act.get("mod") != "quiz" or not act.get("id"):
        return None
    return {
        "id": act["id"],
        "course": course_name,
        "name": act.get("name", "").strip(),
        "avail": act.get("avail", ""),
        "url": f"{base_url}/mod/quiz/view.php?id={act['id']}",
        "info": "",
    }


def scan_lms(context: BrowserContext, settings: Settings, quizzes: list[dict] | None = None) -> list[Occurrence]:
    """Visit every enrolled course and collect upcoming classes.

    If a `quizzes` list is given, quiz activities are added to it, with the open/close dates read from each
    quiz's info page. Quiz pages are only read; no attempt is started and nothing is clicked.
    """
    base = settings.lms_url.rstrip("/")
    page = context.new_page()
    try:
        page.goto(f"{base}/my/courses.php", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3000)
        if not _signed_in(page):
            raise RuntimeError("Not signed in to the LMS. Run login.bat (or 'python -m teams_autojoin login') first.")
        # The course list loads with JavaScript; wait for it, then fall back to the calendar's course filter.
        try:
            page.wait_for_selector('a[href*="/course/view.php?id="]', timeout=20_000)
        except Exception:  # noqa: BLE001
            pass
        courses = [u for u in page.evaluate(COURSE_LINKS_JS) if "id=1" != u.rsplit("?", 1)[-1]]
        if not courses:
            page.goto(f"{base}/calendar/view.php?view=upcoming", wait_until="domcontentloaded")
            ids = page.evaluate("() => [...document.querySelectorAll('select option')].map(o => o.value)")
            courses = [f"{base}/course/view.php?id={i}" for i in ids if i.isdigit() and i != "1"]

        found: list[Occurrence] = []
        for url in courses:
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            name = _course_name(page)
            for act in page.evaluate(ACTIVITIES_JS):
                occ = parse_activity(act, name, base, settings)
                if occ:
                    found.append(occ)
                if quizzes is not None:
                    quiz = quiz_from_activity(act, name, base)
                    if quiz:
                        quizzes.append(quiz)
        for quiz in quizzes or []:
            try:
                page.goto(quiz["url"], wait_until="domcontentloaded", timeout=60_000)
                quiz["info"] = page.evaluate(QUIZ_INFO_JS) or ""
            except Exception as exc:  # noqa: BLE001 - dates are a bonus; the alert still goes out
                log.warning("Could not read quiz page %s: %s", quiz["url"], exc)
        log.info("LMS: found %d classes%s in %d courses", len(found),
                 "" if quizzes is None else f" and {len(quizzes)} quizzes", len(courses))
        return found
    finally:
        page.close()
