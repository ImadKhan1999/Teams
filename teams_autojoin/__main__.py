"""Command line: python -m teams_autojoin [login|run|list|join NAME]"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from .schedule import now as pk_now
from .schedule import Occurrence, Settings, TimetableError, current_class, load_timetable, upcoming, weekly_occurrences

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TIMETABLE = ROOT / "timetable.json"
PROFILE_DIR = ROOT / "browser-profile"
LOG_FILE = ROOT / "autojoin.log"

log = logging.getLogger("teams_autojoin")


def _setup_logging() -> None:
    from logging.handlers import RotatingFileHandler

    from .schedule import PKT

    fmt = logging.Formatter("%(asctime)s PKT  %(message)s", "%Y-%m-%d %H:%M:%S")
    fmt.converter = lambda secs: datetime.fromtimestamp(secs, PKT).timetuple()  # log in Pakistan time
    log.setLevel(logging.INFO)
    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    for handler in (logging.StreamHandler(sys.stdout), file_handler):
        handler.setFormatter(fmt)
        log.addHandler(handler)


def _scan_lms(settings: Settings) -> tuple[list[Occurrence], list]:
    """Read classes and quizzes from the LMS in a hidden browser window using the saved sign-in."""
    from playwright.sync_api import sync_playwright

    from .joiner import open_browser
    from .lms import scan_lms_with_quizzes

    with sync_playwright() as pw:
        ctx = open_browser(pw, PROFILE_DIR, settings, headless=True)
        try:
            return scan_lms_with_quizzes(ctx, settings)
        finally:
            ctx.close()


def _all_classes(args, now: datetime, lms_cache: list[Occurrence] | None = None) -> tuple[list[Occurrence], Settings]:
    slots, settings = load_timetable(args.timetable)
    occs = weekly_occurrences(slots, now)
    if settings.use_lms:
        if lms_cache is not None:
            occs += lms_cache
        else:
            found, _ = _scan_lms(settings)
            occs += found
    return occs, settings


def _print_upcoming(occs: list[Occurrence], now: datetime) -> None:
    nxt = upcoming(occs, now)
    if not nxt:
        log.info("No upcoming classes found.")
    for occ in nxt:
        flag = "  <- on now" if occ.start <= now else ""
        log.info("  %s-%s  %s%s", f"{occ.start:%a %d %b %I:%M %p}", f"{occ.end:%I:%M %p}", occ.name, flag)


def cmd_list(args) -> int:
    now = pk_now()
    occs, _ = _all_classes(args, now)
    log.info("Upcoming classes:")
    _print_upcoming(occs, now)
    return 0


def cmd_login(args) -> int:
    from playwright.sync_api import sync_playwright

    from .joiner import TEAMS_HOME, open_browser

    settings = load_timetable(args.timetable)[1]
    with sync_playwright() as pw:
        ctx = open_browser(pw, PROFILE_DIR, settings)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if settings.use_lms:
            page.goto(f"{settings.lms_url.rstrip('/')}/my/courses.php")
            ctx.new_page().goto(TEAMS_HOME)
            page.bring_to_front()
        else:
            page.goto(TEAMS_HOME)
        print("A browser window opened with two tabs: the LMS and Teams.")
        print("1. Sign in to the LMS with your Microsoft account (tick 'Stay signed in').")
        print("2. Switch to the Teams tab and check it opens signed in (sign in there too if it asks).")
        print("3. When both look right, CLOSE THE BROWSER WINDOW. Your sign-in is saved.")
        # Keep Playwright responsive while waiting (blocking on input() here freezes new pages).
        while True:
            open_pages = [p for p in ctx.pages if not p.is_closed()]
            if not open_pages:
                break
            try:
                open_pages[0].wait_for_timeout(1000)
            except Exception:  # noqa: BLE001 - window closed
                break
        try:
            ctx.close()
        except Exception:  # noqa: BLE001
            pass
    print("Saved. The app will reuse this sign-in.")
    return 0


def _attend_now(occ: Occurrence, settings: Settings) -> None:
    from playwright.sync_api import sync_playwright

    from .joiner import attend, open_browser

    with sync_playwright() as pw:
        ctx = open_browser(pw, PROFILE_DIR, settings, headless=settings.headless)
        try:
            attend(ctx, occ.link, occ.end, settings, occ.name)
        finally:
            ctx.close()


def cmd_join(args) -> int:
    """Join one class right now (for testing), staying for --minutes."""
    now = pk_now()
    occs, settings = _all_classes(args, now)
    q = args.name.lower()
    matches = [o for o in upcoming(occs, now, 100) if q in o.name.lower() or q in o.link.lower()]
    if not matches:
        print(f'No upcoming class matching "{args.name}". Try: python -m teams_autojoin list')
        return 1
    occ = matches[0]
    end = now + timedelta(minutes=args.minutes)
    log.info("Test join: %s, staying until %s", occ.name, f"{end:%I:%M %p}")
    _attend_now(Occurrence(occ.name, now, end, occ.link), settings)
    return 0


def cmd_run(args) -> int:
    from . import status

    log.info("Auto-join is running (Pakistan time now %s). Press Ctrl+C to stop.", f"{pk_now():%a %d %b %I:%M %p}")
    status.set_state("idle")
    status.event("started", "Auto-join app started.")
    lms_cache: list[Occurrence] | None = None
    seen_quizzes: dict[str, str] = {}
    last_scan = datetime.min
    done: set[tuple[str, datetime]] = set()

    while True:
        now = pk_now()
        _, settings = load_timetable(args.timetable)  # re-read so edits apply without restarting
        settings.headless = settings.headless or getattr(args, "headless", False)
        if settings.use_lms and now - last_scan > timedelta(hours=settings.lms_rescan_hours):
            try:
                found, quizzes = _scan_lms(settings)
                last_scan = now
                if settings.quiz_detect:
                    status.set_quizzes([q.to_dict() for q in quizzes])
                    for q in quizzes:
                        prev_status = seen_quizzes.get(q.quiz_id)
                        if prev_status != q.status:
                            seen_quizzes[q.quiz_id] = q.status
                            if settings.quiz_notify and q.status in ("available", "in_progress"):
                                window = f" (closes {q.close_time})" if q.close_time else ""
                                status.event("quiz", f"Quiz {q.status}: {q.course} - {q.title}{window}")
                if not found:
                    # Usually a hiccup (e.g. Chrome just updated). Keep what we had and try again in 10 minutes.
                    log.warning("The LMS scan found no classes; trying again in 10 minutes")
                    last_scan = now - timedelta(hours=settings.lms_rescan_hours) + timedelta(minutes=10)
                    found = lms_cache or []
                lms_cache = found
            except Exception as exc:  # noqa: BLE001
                log.error("Could not read the LMS: %s", exc)
                status.event("error", f"Couldn't read the LMS: {exc}")
                lms_cache = lms_cache or []
                last_scan = now - timedelta(hours=settings.lms_rescan_hours) + timedelta(minutes=10)  # retry in 10 min
            occs, _ = _all_classes(args, now, lms_cache)
            log.info("Upcoming classes:")
            _print_upcoming(occs, now)
        else:
            occs, _ = _all_classes(args, now, lms_cache or [])

        status.set_upcoming(upcoming([o for o in occs if (o.name, o.start) not in done], now, 30))
        occ = current_class([o for o in occs if (o.name, o.start) not in done], now, settings)
        if occ:
            log.info("Joining %s (%s-%s)", occ.name, f"{occ.start:%I:%M %p}", f"{occ.end:%I:%M %p}")
            status.set_state("joining", occ)
            status.event("joining", f"Joining {occ.name} ({occ.start:%I:%M %p}-{occ.end:%I:%M %p}).")
            try:
                _attend_now(occ, settings)
            except Exception as exc:  # noqa: BLE001 - keep the scheduler alive no matter what
                log.error("Something went wrong during %s: %s", occ.name, exc)
                status.event("error", f"Something went wrong during {occ.name}: {exc}")
                status.set_state("idle")
            done.add((occ.name, occ.start))
            nxt = upcoming([o for o in occs if (o.name, o.start) not in done], pk_now(), 1)
            if nxt:
                log.info("Next class: %s at %s", nxt[0].name, f"{nxt[0].start:%a %I:%M %p}")
        else:
            req = status.consume_quiz_request()
            if req:
                _handle_quiz_request(req, settings)
        time.sleep(20)


def _handle_quiz_request(req: dict, settings: Settings) -> None:
    """Execute a WhatsApp-triggered solve/reattempt request when idle."""
    from . import status
    from .quiz_solver import format_quiz_report_text, resolve_quiz_entry, solve_from_url

    target = str(req.get("target") or "").strip()
    reattempt = bool(req.get("reattempt", False))
    auto_submit = bool(req.get("auto_submit", True))
    quizzes = status.get_quizzes()
    if not quizzes and settings.use_lms:
        _, found_q = _scan_lms(settings)
        quizzes = [q.to_dict() for q in found_q]
        status.set_quizzes(quizzes)

    entry = resolve_quiz_entry(target, quizzes) if target and not target.startswith("http") else None
    url = entry["url"] if entry else (target if target.startswith("http") else "")
    if not url:
        status.event("error", f"Could not find a matching quiz for '{target}'.")
        return

    course_hint = entry.get("course", "") if entry else ""
    title_hint = entry.get("title", "QUIZ") if entry else "QUIZ"
    quiz_id_hint = entry.get("quiz_id", "") if entry else ""
    if quiz_id_hint.startswith("lti_quiz:") and "quiz.aiou.edu.pk" in url:
        cmid = quiz_id_hint.split(":", 1)[1]
        url = f"{settings.lms_url.rstrip('/')}/mod/lti/view.php?id={cmid}"
    log.info("Running requested quiz solve (%s, reattempt=%s, auto_submit=%s)", url, reattempt, auto_submit)
    try:
        report = solve_from_url(
            url,
            settings,
            PROFILE_DIR,
            course_hint=course_hint,
            title_hint=title_hint,
            quiz_id_hint=quiz_id_hint,
            allow_start=True,
            allow_reattempt=reattempt,
            auto_submit=auto_submit,
        )
        log.info("Quiz solve finished:\n%s", format_quiz_report_text(report))
    except Exception as exc:  # noqa: BLE001
        log.error("Requested quiz solve failed: %s", exc)
        status.event("error", f"Quiz solve failed for {course_hint or target}: {exc}")


def cmd_quiz_scan(args) -> int:
    """Scan the LMS for quizzes (read-only) and update status.json."""
    from . import status

    _, settings = load_timetable(args.timetable)
    _, quizzes = _scan_lms(settings)
    status.set_quizzes([q.to_dict() for q in quizzes])
    if not quizzes:
        print("No quizzes found on the LMS.")
        return 0
    for q in quizzes:
        win = f" | Open: {q.open_time} -> Close: {q.close_time}" if (q.open_time or q.close_time) else ""
        dur = f" | {q.duration}" if q.duration else ""
        print(f"[{q.status.upper()}] {q.course} - {q.title} ({q.quiz_id}){dur}{win}\n  {q.url}")
    return 0


def cmd_quiz_solve(args) -> int:
    """Extract, verify, optionally auto-answer/auto-submit, and print quiz report + score."""
    from . import status
    from .quiz_solver import format_quiz_report_text, resolve_quiz_entry, solve_from_html_file, solve_from_url

    _, settings = load_timetable(args.timetable)
    settings.headless = settings.headless or getattr(args, "headless", False)
    auto_submit = bool(args.auto_submit or settings.quiz_auto_submit)
    allow_start = bool(args.allow_start or args.reattempt or auto_submit)

    if args.html:
        report = solve_from_html_file(
            args.html,
            settings,
            course=args.course or "Course",
            title=args.title or "Quiz",
            save=not args.no_save,
        )
    elif args.url or args.quiz:
        url = args.url or ""
        course_hint = args.course or ""
        title_hint = args.title or ""
        quiz_id_hint = ""
        if args.quiz and not url:
            quizzes = status.get_quizzes()
            if not quizzes:
                _, found_q = _scan_lms(settings)
                quizzes = [q.to_dict() for q in found_q]
                status.set_quizzes(quizzes)
            entry = resolve_quiz_entry(args.quiz, quizzes)
            if not entry:
                print(f'No matching quiz found for "{args.quiz}". Run: python -m teams_autojoin quiz-scan')
                return 1
            url = entry["url"]
            course_hint = course_hint or entry.get("course", "")
            title_hint = title_hint or entry.get("title", "QUIZ")
            quiz_id_hint = entry.get("quiz_id", "")
            if quiz_id_hint.startswith("lti_quiz:") and "quiz.aiou.edu.pk" in url:
                cmid = quiz_id_hint.split(":", 1)[1]
                url = f"{settings.lms_url.rstrip('/')}/mod/lti/view.php?id={cmid}"
        report = solve_from_url(
            url,
            settings,
            PROFILE_DIR,
            course_hint=course_hint,
            title_hint=title_hint,
            quiz_id_hint=quiz_id_hint,
            allow_start=allow_start,
            allow_reattempt=args.reattempt,
            auto_submit=auto_submit,
            save=not args.no_save,
        )
    else:
        print("Provide --html <file>, --url <quiz_url>, or --quiz <course_or_id>.")
        return 2
    print(format_quiz_report_text(report))
    return 0


def cmd_quiz_report(args) -> int:
    """Print the latest saved quiz report."""
    from .quiz_solver import format_quiz_report_text, load_quiz_report

    report = load_quiz_report()
    if not report:
        print("No quiz report saved yet.")
        return 0
    print(format_quiz_report_text(report))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="teams_autojoin", description="Automatically join Teams classes on schedule.")
    parser.add_argument("--timetable", default=str(DEFAULT_TIMETABLE), help="path to timetable.json (optional)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="sign in to the LMS and Teams once; the sign-in is remembered")
    r = sub.add_parser("run", help="wait for class times and join automatically")
    r.add_argument("--headless", action="store_true", help="keep the browser hidden (for servers)")
    sub.add_parser("list", help="show upcoming classes from the LMS and timetable")
    j = sub.add_parser("join", help="join one upcoming class right now, to test")
    j.add_argument("name", help="part of the class name, e.g. morphology")
    j.add_argument("--minutes", type=int, default=5, help="how long to stay (default 5)")
    sub.add_parser("quiz-scan", help="scan LMS courses for available quizzes (read-only)")
    qs = sub.add_parser("quiz-solve", help="extract, verify, and optionally auto-submit quiz questions")
    qs.add_argument("--html", help="path to saved HTML/text quiz file")
    qs.add_argument("--url", help="quiz URL to solve")
    qs.add_argument("--quiz", help="course name or quiz id from quiz-scan (e.g. morphology, phonetics)")
    qs.add_argument("--course", default="", help="course name override")
    qs.add_argument("--title", default="", help="quiz title override")
    qs.add_argument("--allow-start", action="store_true", help="explicitly allow starting/continuing an attempt")
    qs.add_argument("--auto-submit", action="store_true", help="auto-select verified answers and submit the quiz")
    qs.add_argument("--reattempt", action="store_true", help="start a fresh re-attempt (implies --allow-start)")
    qs.add_argument("--headless", action="store_true", help="run browser hidden")
    qs.add_argument("--no-save", action="store_true", help="do not overwrite quiz_report.json")
    sub.add_parser("quiz-report", help="show the latest saved quiz verification report")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _setup_logging()
    try:
        return {
            "login": cmd_login,
            "run": cmd_run,
            "list": cmd_list,
            "join": cmd_join,
            "quiz-scan": cmd_quiz_scan,
            "quiz-solve": cmd_quiz_solve,
            "quiz-report": cmd_quiz_report,
        }[args.cmd](args)
    except TimetableError as exc:
        print(f"Timetable problem: {exc}")
        return 2
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
