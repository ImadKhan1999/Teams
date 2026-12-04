"""Orchestrate quiz question extraction, multi-source verification, reporting, and status updates."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import time as _time
from pathlib import Path
from typing import Any

from . import status
from .quiz_extractor import (
    QuizInfo,
    QuizQuestion,
    extract_aiou_portal_card,
    extract_questions_from_html,
    extract_quiz_from_page,
    extract_review_scores,
    parse_quiz_landing_text,
)
from .quiz_verifier import VerificationResult, build_default_sources, verify_question
from .schedule import Settings
from .schedule import now as pk_now

log = logging.getLogger("teams_autojoin")

MAX_HISTORY = 20
QUIZ_HISTORY_FILE = status.STATUS_FILE.with_name("quiz_history.json")


def _question_signature(url: str, questions: list[QuizQuestion]) -> str:
    payload = url + "|" + "|".join(q.prompt for q in questions)
    return hashlib.sha256(payload.encode("utf-8", "replace")).hexdigest()[:16]


def solve_questions(
    quiz_info: QuizInfo,
    questions: list[QuizQuestion],
    settings: Settings,
    sources: list[Any] | None = None,
) -> dict[str, Any]:
    """Analyze and verify each extracted quiz question across independent sources."""
    cache: dict[str, Any] = {}
    active_sources = (
        sources
        if sources is not None
        else build_default_sources(settings.quiz_sources, settings.quiz_ai_providers, cache=cache)
    )

    results: list[VerificationResult] = []
    for q in questions:
        try:
            res = verify_question(
                q,
                sources=active_sources,
                confidence_threshold=settings.quiz_confidence_threshold,
                min_sources=settings.quiz_min_sources,
                require_manual_review=settings.quiz_require_manual_review,
            )
        except Exception as exc:  # noqa: BLE001 - never crash the solver on one bad question
            log.error("Failed verifying Q%s (%s): %s", q.number, q.question_id, exc)
            res = VerificationResult(
                question_id=q.question_id,
                number=q.number,
                prompt=q.prompt,
                question_type=q.question_type,
                options=[{"label": o.label, "text": o.text, "value": o.value, "input_type": o.input_type} for o in q.options],
                suggested_answer=None,
                suggested_label=None,
                confidence=0.0,
                status="insufficient_evidence",
                manual_review=True,
                review_reason=f"Verification error: {exc}",
                sources_used=[],
                source_evidences=[],
                conflicts=[],
            )
        results.append(res)

    verified_count = sum(1 for r in results if not r.manual_review)
    manual_items = [
        {
            "number": r.number,
            "question_id": r.question_id,
            "prompt": r.prompt,
            "reason": r.review_reason,
            "conflicts": r.conflicts,
        }
        for r in results
        if r.manual_review
    ]
    avg_conf = round(sum(r.confidence for r in results) / len(results), 3) if results else 0.0
    all_sources = sorted({s for r in results for s in r.sources_used})

    return {
        "report_id": _question_signature(quiz_info.url, questions),
        "generated_at": pk_now().strftime(status.FMT),
        "quiz": quiz_info.to_dict(),
        "summary": {
            "total_questions": len(results),
            "verified_count": verified_count,
            "manual_review_count": len(manual_items),
            "average_confidence": avg_conf,
            "sources_consulted": all_sources,
        },
        "questions": [r.to_dict() for r in results],
        "manual_review_questions": manual_items,
    }


def save_quiz_report(
    report: dict[str, Any],
    settings: Settings | None = None,
    report_path: Path | None = None,
    emit_event: bool = True,
) -> Path:
    """Persist the quiz report atomically and update status.json for WhatsApp reporting."""
    target = report_path or status.QUIZ_REPORT_FILE
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, target)

    # Append compact record to history file if using default location
    if report_path is None:
        try:
            hist = json.loads(QUIZ_HISTORY_FILE.read_text(encoding="utf-8")) if QUIZ_HISTORY_FILE.exists() else []
        except Exception:  # noqa: BLE001
            hist = []
        compact = {
            "report_id": report.get("report_id"),
            "generated_at": report.get("generated_at"),
            "quiz": report.get("quiz"),
            "summary": report.get("summary"),
            "submitted": report.get("submitted", False),
            "score": report.get("score"),
        }
        hist = [h for h in hist if h.get("report_id") != compact["report_id"]][-MAX_HISTORY + 1 :]
        hist.append(compact)
        htmp = QUIZ_HISTORY_FILE.with_suffix(".tmp")
        htmp.write_text(json.dumps(hist, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(htmp, QUIZ_HISTORY_FILE)

        status.set_quiz_report(compact)
        if report.get("submitted"):
            qz = report.get("quiz") or {}
            sc = report.get("score") or {}
            status.mark_quiz_solved(
                str(qz.get("quiz_id") or ""),
                str(qz.get("url") or ""),
                str(sc.get("score_display") or ""),
            )
        if emit_event and (settings is None or settings.quiz_notify):
            qz = report.get("quiz") or {}
            sm = report.get("summary") or {}
            sc = report.get("score") or {}
            score_bit = f" | Score: {sc['score_display']}" if sc.get("score_display") else ""
            sub_bit = "Submitted" if report.get("submitted") else "Ready"
            status.event(
                "quiz_report",
                f"Quiz {sub_bit} for {qz.get('course', 'Course')} - {qz.get('title', 'Quiz')}: "
                f"{sm.get('verified_count', 0)}/{sm.get('total_questions', 0)} answered{score_bit}.",
            )
    return target


def load_quiz_report(report_path: Path | None = None) -> dict[str, Any] | None:
    target = report_path or status.QUIZ_REPORT_FILE
    if not target.exists():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def format_quiz_report_text(report: dict[str, Any]) -> str:
    """Format a quiz report for human-readable CLI output."""
    qz = report.get("quiz") or {}
    sm = report.get("summary") or {}
    sc = report.get("score") or {}
    lines = [
        f"Course: {qz.get('course', 'Unknown')}",
        f"Quiz: {qz.get('title', 'Quiz')} ({qz.get('quiz_id', '-')}) [{qz.get('source_type', '-')}]",
        f"Generated: {report.get('generated_at', '')} PKT",
        f"Summary: {sm.get('verified_count', 0)}/{sm.get('total_questions', 0)} verified | "
        f"{sm.get('manual_review_count', 0)} manual review | Avg confidence: {sm.get('average_confidence', 0):.0%}",
        f"Sources consulted: {', '.join(sm.get('sources_consulted') or []) or 'None'}",
    ]
    if report.get("submitted") or sc:
        lines.append(f"Submitted: {'Yes' if report.get('submitted') else 'No'}")
    if sc.get("score_display"):
        rem = sc.get("remaining_attempts")
        rem_text = f" | Remaining attempts: {rem}" if rem is not None else ""
        lines.append(f"Score / Grade: {sc['score_display']}{rem_text}")
        if sc.get("can_reattempt"):
            lines.append("Re-attempt available: run with --reattempt (or send 'reattempt' on WhatsApp) if not satisfied.")
    lines.append("")
    for q in report.get("questions") or []:
        status_label = str(q.get("status") or ("MANUAL REVIEW" if q.get("manual_review") else "VERIFIED")).upper()
        conf_pct = f"{float(q.get('confidence', 0)):.0%}"
        lines.append(f"Q{q.get('number')}. [{q.get('question_type')}] {q.get('prompt')}")
        for opt in q.get("options") or []:
            lines.append(f"   {opt.get('label')}. {opt.get('text')}")
        if q.get("suggested_answer"):
            lbl = f"{q['suggested_label']}. " if q.get("suggested_label") else ""
            lines.append(f"   -> Suggested: {lbl}{q['suggested_answer']} ({status_label}, confidence {conf_pct})")
        else:
            lines.append(f"   -> Suggested: NONE ({status_label}, confidence {conf_pct})")
        lines.append(f"   -> Sources: {', '.join(q.get('sources_used') or []) or 'None'}")
        if q.get("review_reason"):
            lines.append(f"   -> Review Note: {q['review_reason']}")
        if q.get("conflicts"):
            lines.append(f"   -> Conflicts: {'; '.join(q['conflicts'])}")
        lines.append("")
    return "\n".join(lines).rstrip()


def solve_from_page(
    page,
    settings: Settings,
    course_hint: str = "",
    title_hint: str = "",
    sources: list[Any] | None = None,
    seen_signatures: set[str] | None = None,
) -> dict[str, Any] | None:
    """Detect and solve active quiz questions on an open Playwright Page."""
    info, questions = extract_quiz_from_page(page, course_hint=course_hint, title_hint=title_hint)
    if not info or not questions:
        return None
    sig = _question_signature(info.url, questions)
    if seen_signatures is not None and sig in seen_signatures:
        return None
    if seen_signatures is not None:
        seen_signatures.add(sig)
    log.info("Quiz detected: %s (%d question(s)) from %s", info.title, len(questions), info.url)
    report = solve_questions(info, questions, settings, sources=sources)
    save_quiz_report(report, settings=settings)
    return report


def solve_from_html_file(
    html_path: str | Path,
    settings: Settings,
    course: str = "Course",
    title: str = "Quiz",
    url: str = "",
    sources: list[Any] | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Extract and verify quiz questions from a saved HTML or plain-text file."""
    path = Path(html_path)
    raw = path.read_text(encoding="utf-8", errors="replace")
    questions = extract_questions_from_html(raw)
    info = QuizInfo(
        quiz_id=f"file:{path.stem}",
        title=title,
        course=course,
        url=url or path.as_uri(),
        source_type="html",
        status="in_progress" if questions else "unknown",
    )
    report = solve_questions(info, questions, settings, sources=sources)
    if save:
        save_quiz_report(report, settings=settings)
    return report


def solved_quiz_map(history_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Return {quiz_id_or_url: compact_record} for previously submitted quizzes."""
    target = history_path or QUIZ_HISTORY_FILE
    if not target.exists():
        return {}
    try:
        hist = json.loads(target.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, dict[str, Any]] = {}
    for item in hist:
        if not item.get("submitted"):
            continue
        qz = item.get("quiz") or {}
        if qz.get("quiz_id"):
            out[str(qz["quiz_id"])] = item
        if qz.get("url"):
            out[str(qz["url"])] = item
    return out


def resolve_quiz_entry(query: str, quizzes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Find the best matching quiz dict from status.json `quizzes` by 1-based index, id, URL, or course."""
    q = (query or "").strip().lower()
    if not q or not quizzes:
        return None
    if q.isdigit():
        idx = int(q) - 1
        if 0 <= idx < len(quizzes):
            return quizzes[idx]
    exact = [z for z in quizzes if q == str(z.get("quiz_id", "")).lower() or q in str(z.get("url", "")).lower()]
    if exact:
        return exact[0]
    matches = [
        z
        for z in quizzes
        if q in str(z.get("course", "")).lower()
        or q in str(z.get("title", "")).lower()
        or q in str(z.get("quiz_id", "")).lower()
    ]
    if not matches:
        return None
    # Prefer AIOU LTI quiz portal over placeholder Moodle quiz when both match the same course.
    matches.sort(key=lambda z: (0 if z.get("source_type") == "lti_quiz" else 1, 0 if z.get("status") != "closed" else 1))
    return matches[0]


def _normalize_lti_launch_url(url: str, lms_base: str = "https://lms.aiou.edu.pk") -> str:
    """If an entry holds a direct quiz.aiou.edu.pk URL and a numeric LTI id isn't present, keep as-is."""
    return url


def _select_aiou_portal_option(page, verification: VerificationResult) -> bool:
    """Click the option card on quiz.aiou.edu.pk matching the verified answer."""
    target_text = (verification.suggested_answer or "").strip()
    target_label = (verification.suggested_label or "").strip().upper()
    if not target_label and target_text:
        m = re.match(r"^([A-Za-z0-9]{1,2})[.)]\s+(.+)$", target_text)
        if m:
            target_label = m.group(1).upper()
            target_text = m.group(2).strip()
    if not target_text and not target_label:
        return False
    try:
        clicked = page.evaluate(
            """({targetText, targetLabel}) => {
              const box = document.querySelector('div.space-y-3');
              if (!box) return false;
              const norm = (s) => (s || '').replace(/[\u201c\u201d"']/g, '').replace(/\\s+/g, ' ').trim().toLowerCase();
              const wantText = norm(targetText).replace(/^[a-z0-9]{1,2}[.)]\\s+/, '');
              const wantLabel = (targetLabel || '').toUpperCase();
              for (const card of box.children) {
                const spans = [...card.querySelectorAll('span')].map(s => (s.innerText || '').trim()).filter(Boolean);
                const lbl = spans.length >= 2 ? spans[0].toUpperCase() : '';
                const txt = spans.length >= 2 ? norm(spans.slice(1).join(' ')) : norm(spans[0] || '');
                if ((wantText && txt === wantText) || (wantLabel && lbl === wantLabel)) {
                  card.click();
                  return true;
                }
              }
              return false;
            }""",
            {"targetText": target_text, "targetLabel": target_label},
        )
        return bool(clicked)
    except Exception as exc:  # noqa: BLE001
        log.warning("Failed selecting option on portal for Q%s: %s", verification.number, exc)
        return False


def _select_moodle_answers_on_page(page, questions: list[QuizQuestion], results: list[VerificationResult]) -> int:
    """Select/fill answers inside Moodle `.que` blocks on the current page."""
    applied = 0
    for q, res in zip(questions, results):
        if not res.suggested_answer:
            continue
        try:
            ok = page.evaluate(
                """({qid, qtype, ans, lbl}) => {
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                  const root = document.getElementById(qid) || document;
                  const want = norm(ans);
                  if (qtype === 'numerical' || qtype === 'short_answer') {
                    const inp = root.querySelector('.answer input[type="text"], .answer input[type="number"], .answer textarea');
                    if (!inp) return false;
                    inp.value = ans;
                    inp.dispatchEvent(new Event('input', {bubbles: true}));
                    inp.dispatchEvent(new Event('change', {bubbles: true}));
                    return true;
                  }
                  if (qtype === 'dropdown') {
                    const sel = root.querySelector('.answer select');
                    if (!sel) return false;
                    for (const opt of sel.options) {
                      if (norm(opt.textContent) === want) {
                        sel.value = opt.value;
                        sel.dispatchEvent(new Event('change', {bubbles: true}));
                        return true;
                      }
                    }
                    return false;
                  }
                  const rows = root.querySelectorAll('.answer > div, label');
                  for (const row of rows) {
                    const inp = row.querySelector('input[type="radio"], input[type="checkbox"]');
                    if (!inp || inp.value === '-1') continue;
                    const txtNode = row.querySelector('[data-region="answer-label"] .flex-fill') || row;
                    const rowTxt = norm(txtNode.textContent).replace(/^[a-z0-9]{1,2}[.)]\\s+/, '');
                    if (rowTxt === want) {
                      inp.click();
                      return true;
                    }
                  }
                  return false;
                }""",
                {
                    "qid": q.question_id,
                    "qtype": q.question_type,
                    "ans": res.suggested_answer,
                    "lbl": res.suggested_label or "",
                },
            )
            if ok:
                applied += 1
        except Exception as exc:  # noqa: BLE001
            log.warning("Failed filling Moodle Q%s: %s", q.number, exc)
    return applied


def _click_first(page, selectors: list[str], timeout_ms: int = 3000) -> str | None:
    from .joiner import _first_visible

    loc = _first_visible(page, selectors, timeout_ms)
    if not loc:
        return None
    try:
        label = (loc.inner_text() or loc.get_attribute("value") or "").strip()
    except Exception:  # noqa: BLE001
        label = ""
    loc.click()
    return label


def _build_report_from_results(
    info: QuizInfo,
    questions: list[QuizQuestion],
    results: list[VerificationResult],
    submitted: bool = False,
    score: dict[str, Any] | None = None,
) -> dict[str, Any]:
    verified_count = sum(1 for r in results if not r.manual_review and r.suggested_answer)
    manual_items = [
        {
            "number": r.number,
            "question_id": r.question_id,
            "prompt": r.prompt,
            "reason": r.review_reason,
            "conflicts": r.conflicts,
        }
        for r in results
        if r.manual_review
    ]
    avg_conf = round(sum(r.confidence for r in results) / len(results), 3) if results else 0.0
    all_sources = sorted({s for r in results for s in r.sources_used})
    report: dict[str, Any] = {
        "report_id": _question_signature(info.url, questions),
        "generated_at": pk_now().strftime(status.FMT),
        "quiz": info.to_dict(),
        "submitted": submitted,
        "score": score or {},
        "summary": {
            "total_questions": len(results),
            "verified_count": verified_count,
            "manual_review_count": len(manual_items),
            "average_confidence": avg_conf,
            "sources_consulted": all_sources,
        },
        "questions": [r.to_dict() for r in results],
        "manual_review_questions": manual_items,
    }
    return report


def _human_pause(page, seconds: float) -> None:
    """Pause in short Playwright slices while updating status heartbeat so the app stays responsive and alive."""
    deadline = _time.monotonic() + max(0.0, seconds)
    while True:
        left = deadline - _time.monotonic()
        if left <= 0:
            return
        status.heartbeat()
        page.wait_for_timeout(int(min(5.0, left) * 1000))


def _target_question_delay(settings: Settings, total_questions: int, info: QuizInfo) -> float:
    """Compute a human-like per-question delay (~30-55s by default), capped safely under the quiz timer."""
    if not settings.quiz_human_delay:
        return 0.0
    lo = max(0.0, float(settings.quiz_min_question_delay_seconds))
    hi = max(lo, float(settings.quiz_max_question_delay_seconds))
    raw = random.uniform(lo, hi)
    dur_m = re.search(r"(\d+)\s*(?:min|minute)", info.duration or "", re.I)
    dur_minutes = float(dur_m.group(1)) if dur_m else 45.0
    if "day" in (info.duration or "").lower():
        dur_minutes = 180.0
    safe_cap = (dur_minutes * 60.0 * 0.72) / max(total_questions, 1)
    return max(0.0, min(raw, safe_cap))


def _fetch_portal_landing_score(page, launch_url: str) -> dict[str, Any]:
    """Re-open the quiz landing view after submission to capture the GRADE/XX.XX table and remaining attempts."""
    if not launch_url:
        return {}
    try:
        page.goto(launch_url, wait_until="domcontentloaded", timeout=45_000)
        if "/mod/lti/" in launch_url:
            try:
                page.wait_for_url("**/quiz.aiou.edu.pk/**", timeout=20_000)
            except Exception:  # noqa: BLE001
                pass
        for _ in range(15):
            txt = page.inner_text("body") if page.locator("body").count() else ""
            if ("grade/" in txt.lower() and "#" in txt) or "re-attempt" in txt.lower() or "no attempts" in txt.lower():
                break
            page.wait_for_timeout(1000)
        return extract_review_scores(page)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not fetch post-submit landing score: %s", exc)
        return {}


def _solve_aiou_portal_attempt(
    page,
    info: QuizInfo,
    settings: Settings,
    auto_submit: bool,
    active_sources: list[Any],
) -> dict[str, Any]:
    """Step through Question 1..N on quiz.aiou.edu.pk, verify, select, submit, and capture score."""
    questions: list[QuizQuestion] = []
    results: list[VerificationResult] = []
    seen_nums: set[int] = set()
    submitted = False

    for _step in range(120):
        page.wait_for_timeout(1200)
        card = extract_aiou_portal_card(page)
        if not card:
            break
        cur_num, total_num, q = card
        if cur_num in seen_nums:
            # Wait briefly in case React is still advancing to the next question
            page.wait_for_timeout(1200)
            card2 = extract_aiou_portal_card(page)
            if not card2 or card2[0] in seen_nums:
                break
            cur_num, total_num, q = card2

        seen_nums.add(cur_num)
        t_start = _time.monotonic()
        res = verify_question(
            q,
            sources=active_sources,
            confidence_threshold=settings.quiz_confidence_threshold,
            min_sources=settings.quiz_min_sources,
            require_manual_review=settings.quiz_require_manual_review,
        )
        elapsed_verify = _time.monotonic() - t_start
        total_delay = _target_question_delay(settings, total_num, info)
        if total_delay > 0:
            read_wait = max(0.0, total_delay * 0.8 - elapsed_verify)
            if read_wait > 0:
                log.info("Human pacing: reading Q%d/%d for %.1fs", cur_num, total_num, read_wait)
                _human_pause(page, read_wait)

        questions.append(q)
        results.append(res)
        selected = _select_aiou_portal_option(page, res)
        log.info(
            "Portal Q%d/%d -> %s (conf=%.0f%%, selected=%s)",
            cur_num,
            total_num,
            res.suggested_answer or "NONE",
            res.confidence * 100,
            selected,
        )
        post_wait = max(0.5, total_delay * 0.2) if total_delay > 0 else 0.5
        _human_pause(page, post_wait)

        if cur_num < total_num:
            if not _click_first(page, ['button:has-text("Next")'], timeout_ms=4000):
                log.warning("Could not find 'Next' button on Q%d", cur_num)
                break
        else:
            if auto_submit:
                btn_lbl = _click_first(
                    page,
                    ['button:has-text("Finish Attempt")', 'button:has-text("Submit Quiz")'],
                    timeout_ms=5000,
                )
                if btn_lbl:
                    log.info("Clicked '%s' on final question", btn_lbl)
                    submitted = True
                    try:
                        page.wait_for_url("**/review/**", timeout=20_000)
                    except Exception:  # noqa: BLE001
                        page.wait_for_timeout(4000)
                    page.wait_for_timeout(2500)
            break

    score = extract_review_scores(page) if submitted else {}
    if submitted and (not score.get("attempts") or score.get("score_display") == "Pending / Not graded"):
        landing_score = _fetch_portal_landing_score(page, info.url)
        if landing_score.get("attempts") or (
            landing_score.get("score_display") and landing_score.get("score_display") != "Pending / Not graded"
        ):
            score = landing_score
    if submitted:
        info.status = "completed"
    return _build_report_from_results(info, questions, results, submitted=submitted, score=score)


def _solve_moodle_attempt(
    page,
    info: QuizInfo,
    settings: Settings,
    auto_submit: bool,
    active_sources: list[Any],
) -> dict[str, Any]:
    """Step through standard Moodle mod/quiz pages, verify, fill, submit, and read review grade."""
    all_questions: list[QuizQuestion] = []
    all_results: list[VerificationResult] = []
    submitted = False

    for _pg in range(40):
        page.wait_for_timeout(1200)
        if "/mod/quiz/summary.php" in page.url:
            break
        _, page_qs = extract_quiz_from_page(page, course_hint=info.course, title_hint=info.title)
        if not page_qs:
            break
        pg_results = [
            verify_question(
                q,
                sources=active_sources,
                confidence_threshold=settings.quiz_confidence_threshold,
                min_sources=settings.quiz_min_sources,
                require_manual_review=settings.quiz_require_manual_review,
            )
            for q in page_qs
        ]
        _select_moodle_answers_on_page(page, page_qs, pg_results)
        all_questions.extend(page_qs)
        all_results.extend(pg_results)

        if not _click_first(
            page,
            ['input[type="submit"][name="next"]', 'button[name="next"]', 'input[value*="Next" i]', 'input[value*="Finish attempt" i]'],
            timeout_ms=3000,
        ):
            break

    if auto_submit and "/mod/quiz/summary.php" in page.url:
        if _click_first(page, ['button:has-text("Submit all and finish")', 'input[value*="Submit all and finish" i]'], timeout_ms=5000):
            page.wait_for_timeout(1000)
            _click_first(page, ['.modal button:has-text("Submit all and finish")', 'input[value="Submit all and finish"]'], timeout_ms=4000)
            submitted = True
            page.wait_for_timeout(4000)

    score = extract_review_scores(page) if submitted else {}
    if submitted:
        info.status = "completed"
    return _build_report_from_results(info, all_questions, all_results, submitted=submitted, score=score)


def solve_from_url(
    url: str,
    settings: Settings,
    profile_dir: Path,
    course_hint: str = "",
    title_hint: str = "",
    quiz_id_hint: str = "",
    allow_start: bool = False,
    allow_reattempt: bool = False,
    auto_submit: bool | None = None,
    sources: list[Any] | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Open a quiz URL in the saved browser profile, optionally start/re-attempt, solve, auto-submit, and read scores."""
    from playwright.sync_api import sync_playwright

    from .joiner import ACCOUNT_TILE, _first_visible, open_browser

    do_submit = settings.quiz_auto_submit if auto_submit is None else auto_submit
    cache: dict[str, Any] = {}
    active_sources = (
        sources
        if sources is not None
        else build_default_sources(settings.quiz_sources, settings.quiz_ai_providers, cache=cache)
    )

    with sync_playwright() as pw:
        ctx = open_browser(pw, profile_dir, settings, headless=settings.headless)
        try:
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(3000)
            if "login.microsoftonline.com" in page.url:
                tile = _first_visible(page, ACCOUNT_TILE, 2000)
                if tile:
                    tile.click()
                    page.wait_for_timeout(4000)
            if "/mod/lti/" in url or "quiz.aiou.edu.pk" in page.url:
                try:
                    page.wait_for_url("**/quiz.aiou.edu.pk/**", timeout=25_000)
                    # Wait until React renders either the quiz info/button or an active question card
                    for _ in range(15):
                        body_now = page.inner_text("body") if page.locator("body").count() else ""
                        if (
                            "Start Attempt" in body_now
                            or "Re-attempt" in body_now
                            or "Continue" in body_now
                            or "Quiz Not Found" in body_now
                            or extract_aiou_portal_card(page)
                        ):
                            break
                        page.wait_for_timeout(1000)
                except Exception:  # noqa: BLE001
                    pass

            body = page.inner_text("body") if page.locator("body").count() else ""
            info = parse_quiz_landing_text(body, page.url, course_hint or "Course", title_hint or "QUIZ")
            if quiz_id_hint:
                info.quiz_id = quiz_id_hint
            if "/mod/lti/" in url:
                info.url = url

            # Start / Continue / Re-attempt if requested (or configured) and not already inside an attempt card.
            if (allow_start or allow_reattempt or settings.quiz_auto_start) and not extract_aiou_portal_card(page):
                start_selectors = [
                    'button:has-text("Continue attempt")',
                    'button:has-text("Continue your attempt")',
                    'button:has-text("Start Attempt")',
                    'button:has-text("Attempt quiz")',
                    'input[type="submit"][value*="Attempt" i]',
                ]
                if allow_reattempt:
                    start_selectors.insert(0, 'button:has-text("Re-attempt Quiz")')
                    start_selectors.insert(1, 'button:has-text("Re-attempt")')
                clicked = _click_first(page, start_selectors, timeout_ms=5000)
                if clicked:
                    log.info("Clicked '%s' on %s", clicked, page.url)
                    page.wait_for_timeout(2000)
                    # Standard Moodle shows a modal "Start attempt" button when time limit is enabled.
                    _click_first(page, ['.modal button:has-text("Start attempt")', 'input[name="submitbutton"][value*="Start attempt" i]'], timeout_ms=2000)
                    # Wait up to 15s for the attempt questions (AIOU portal or Moodle `.que`) to finish loading
                    for _ in range(15):
                        if extract_aiou_portal_card(page):
                            break
                        _, qs_check = extract_quiz_from_page(page, course_hint=info.course, title_hint=info.title)
                        if qs_check:
                            break
                        page.wait_for_timeout(1000)

            # Active AIOU portal card flow ("Question X of Y", h1, div.space-y-3)
            if extract_aiou_portal_card(page):
                report = _solve_aiou_portal_attempt(page, info, settings, do_submit, active_sources)
                if save:
                    save_quiz_report(report, settings=settings)
                return report

            # Active Moodle / generic HTML quiz flow
            _, initial_qs = extract_quiz_from_page(page, course_hint=info.course, title_hint=info.title)
            if initial_qs:
                report = _solve_moodle_attempt(page, info, settings, do_submit, active_sources)
                if save:
                    save_quiz_report(report, settings=settings)
                return report

            # Not in an active attempt (e.g., completed or read-only inspection) — capture any existing review score.
            score = extract_review_scores(page)
            log.info("Quiz at %s is %s (no active attempt questions visible)", info.url, info.status)
            return _build_report_from_results(info, [], [], submitted=False, score=score)
        finally:
            ctx.close()
