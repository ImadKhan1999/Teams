from datetime import datetime

from teams_autojoin.lms import quiz_from_activity
from teams_autojoin.quiz_alerts import alerts_for, quiz_times

BASE = "https://lms.aiou.edu.pk"


def _quiz(info="", avail="", qid="501"):
    q = quiz_from_activity({"id": qid, "mod": "quiz", "name": "Quiz 1", "avail": avail}, "Morphology", BASE)
    q["info"] = info
    return q


def test_only_quiz_activities():
    assert quiz_from_activity({"id": "1", "mod": "url", "name": "WORKSHOP01"}, "X", BASE) is None
    assert _quiz()["url"] == f"{BASE}/mod/quiz/view.php?id=501"


def test_times_from_quiz_page():
    q = _quiz("Opens: Saturday, 5 December 2026, 6:00 PM\nCloses: Sunday, 6 December 2026, 11:59 PM")
    assert quiz_times(q) == (datetime(2026, 12, 5, 18, 0), datetime(2026, 12, 6, 23, 59))


def test_times_from_restriction_note():
    q = _quiz(avail="Available from 5 December 2026, 6:00 PM until 6 December 2026, 11:59 PM")
    assert quiz_times(q) == (datetime(2026, 12, 5, 18, 0), datetime(2026, 12, 6, 23, 59))


def test_new_then_open_then_reminder_each_once():
    q = _quiz("Opens: Saturday, 5 December 2026, 6:00 PM\nCloses: Sunday, 6 December 2026, 11:59 PM")
    state = {}
    first = alerts_for([q], state, datetime(2026, 12, 4, 20, 0))
    assert len(first) == 1 and "New quiz is on the LMS" in first[0] and "Sat 05 Dec, 06:00 PM" in first[0]
    assert alerts_for([q], state, datetime(2026, 12, 4, 21, 0)) == []
    opened = alerts_for([q], state, datetime(2026, 12, 5, 18, 5))
    assert len(opened) == 1 and "open now" in opened[0]
    remind = alerts_for([q], state, datetime(2026, 12, 6, 12, 0))
    assert len(remind) == 1 and "closes in 11h 59m" in remind[0]
    assert alerts_for([q], state, datetime(2026, 12, 6, 13, 0)) == []


def test_closed_quizzes_are_silent():
    q = _quiz("Opened: Monday, 30 November 2026, 6:00 PM\nClosed: Tuesday, 1 December 2026, 6:00 PM")
    assert alerts_for([q], {}, datetime(2026, 12, 4, 20, 0)) == []
