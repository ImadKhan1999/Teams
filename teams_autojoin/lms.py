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

from .quiz_extractor import QuizInfo, parse_quiz_landing_text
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


def parse_quiz_activity(act: dict, course_name: str, base_url: str) -> QuizInfo | None:
    """Turn one LMS quiz or quiz-LTI activity into a QuizInfo descriptor."""
    mod = (act.get("mod") or "").lower()
    name = (act.get("name") or "").strip()
    act_id = act.get("id")
    if not act_id:
        return None
    if mod == "quiz" or (mod == "lti" and "quiz" in name.lower()):
        source_type = "lti_quiz" if mod == "lti" else "moodle_quiz"
        return QuizInfo(
            quiz_id=f"{source_type}:{act_id}",
            title=name or "QUIZ",
            course=course_name,
            url=f"{base_url}/mod/{mod}/view.php?id={act_id}",
            source_type=source_type,
        )
    return None


def _signed_in(page: Page) -> bool:
    return "login.microsoftonline.com" not in page.url and "/login/" not in page.url


def _course_name(page: Page) -> str:
    title = page.title()  # "Course: 9056|G2214|PHONETICS AND PHONOLOGY | AAGHI LMS"
    title = title.removeprefix("Course:").split(" | ")[0].strip()
    return title.split("|")[-1].strip().title() or title


def _inspect_quiz_page(page: Page, raw_quiz: QuizInfo, settings: Settings) -> QuizInfo:
    """Read-only inspection of an LMS/LTI quiz landing page (never starts a graded attempt)."""
    try:
        page.goto(raw_quiz.url, wait_until="domcontentloaded", timeout=45_000)
        page.wait_for_timeout(2000)
        if raw_quiz.source_type == "lti_quiz":
            try:
                page.wait_for_url("**/quiz.aiou.edu.pk/**", timeout=15_000)
                for _ in range(12):
                    txt_now = page.inner_text("body") if page.locator("body").count() else ""
                    if any(k in txt_now for k in ("Start Attempt", "Re-attempt", "Continue", "No Attempts", "Quiz Not Started")):
                        break
                    page.wait_for_timeout(1000)
            except Exception:  # noqa: BLE001
                pass
        body = page.inner_text("#region-main") if page.locator("#region-main").count() else page.inner_text("body")
        info = parse_quiz_landing_text(body, page.url, raw_quiz.course, raw_quiz.title)
        info.quiz_id = raw_quiz.quiz_id
        # Keep the LMS LTI launch URL (mod/lti/view.php?id=...) so later runs get a fresh LTI session;
        # navigating directly to quiz.aiou.edu.pk/mod/quiz/view/... fails with "Quiz Not Found".
        if raw_quiz.source_type == "lti_quiz":
            info.url = raw_quiz.url
        from .quiz_extractor import extract_review_scores
        from .quiz_solver import solved_quiz_map, solve_from_page

        sc = extract_review_scores(page) if ("re-attempt" in body.lower() or "attempt quiz again" in body.lower() or "grade/" in body.lower()) else {}
        if sc.get("attempts"):
            info.solved = True
            info.status = "completed"
            info.score_display = str(sc.get("score_display") or "")
        else:
            hist_map = solved_quiz_map()
            prev = hist_map.get(info.quiz_id) or hist_map.get(info.url)
            if prev:
                info.solved = True
                info.status = "completed"
                info.score_display = str((prev.get("score") or {}).get("score_display") or "")

        if settings.quiz_auto_solve_in_progress:
            solve_from_page(page, settings, course_hint=info.course, title_hint=info.title)
        return info
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not inspect quiz %s (%s): %s", raw_quiz.title, raw_quiz.url, exc)
        return raw_quiz


def scan_lms_with_quizzes(context: BrowserContext, settings: Settings) -> tuple[list[Occurrence], list[QuizInfo]]:
    """Visit every enrolled course and collect upcoming classes and available quizzes."""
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
        raw_quizzes: list[QuizInfo] = []
        for url in courses:
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            name = _course_name(page)
            for act in page.evaluate(ACTIVITIES_JS):
                occ = parse_activity(act, name, base, settings)
                if occ:
                    found.append(occ)
                elif settings.quiz_detect:
                    qz = parse_quiz_activity(act, name, base)
                    if qz:
                        raw_quizzes.append(qz)

        quizzes: list[QuizInfo] = []
        if settings.quiz_detect and raw_quizzes:
            for rq in raw_quizzes:
                quizzes.append(_inspect_quiz_page(page, rq, settings))
        log.info("LMS: found %d classes and %d quizzes in %d courses", len(found), len(quizzes), len(courses))
        return found, quizzes
    finally:
        page.close()


def scan_lms(context: BrowserContext, settings: Settings) -> list[Occurrence]:
    """Visit every enrolled course and collect upcoming classes."""
    found, _ = scan_lms_with_quizzes(context, settings)
    return found
