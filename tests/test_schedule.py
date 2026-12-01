from datetime import datetime

from teams_autojoin.lms import parse_activity
from teams_autojoin.schedule import Settings, current_class, load_timetable, upcoming, weekly_occurrences

BASE = "https://lms.aiou.edu.pk"


def test_parse_lms_workshop_with_until():
    act = {"id": "39484", "mod": "url", "name": "WORKSHOP01|9056|G2214|16BH|Mon-30-Nov-2026 08:40 PM",
           "avail": "Available until 30 November 2026, 10:40 PM"}
    occ = parse_activity(act, "Phonetics And Phonology", BASE, Settings())
    assert occ.start == datetime(2026, 11, 30, 20, 40)
    assert occ.end == datetime(2026, 11, 30, 22, 40)
    assert occ.link == f"{BASE}/mod/url/view.php?id=39484"
    assert occ.name == "Phonetics And Phonology WORKSHOP01"


def test_parse_lms_workshop_default_length():
    act = {"id": "1", "mod": "url", "name": "WORKSHOP05|9077|G2258|16BH|Fri-04-Dec-2026 06:40 PM",
           "avail": "Available from 4 December 2026, 6:40 PM"}
    occ = parse_activity(act, "Morphology", BASE, Settings())
    assert occ.start == datetime(2026, 12, 4, 18, 40)
    assert occ.end == datetime(2026, 12, 4, 20, 40)


def test_non_class_activities_ignored():
    s = Settings()
    assert parse_activity({"id": "2", "mod": "url", "name": "Guide how to attend online class.", "avail": ""}, "X", BASE, s) is None
    assert parse_activity({"id": "3", "mod": "label", "name": "WORKSHOP01|Mon-30-Nov-2026 08:40 PM", "avail": ""}, "X", BASE, s) is None


def test_current_and_upcoming():
    s = Settings(join_minutes_early=2)
    a = parse_activity({"id": "1", "mod": "url", "name": "WORKSHOP02|x|Tue-01-Dec-2026 06:20 PM", "avail": ""}, "Morph", BASE, s)
    b = parse_activity({"id": "2", "mod": "url", "name": "WORKSHOP02|x|Tue-01-Dec-2026 08:40 PM", "avail": ""}, "Phon", BASE, s)
    assert current_class([a, b], datetime(2026, 12, 1, 18, 17), s) is None
    assert current_class([a, b], datetime(2026, 12, 1, 18, 18), s).name == "Morph WORKSHOP02"
    assert current_class([a, b], datetime(2026, 12, 1, 21, 0), s).name == "Phon WORKSHOP02"
    assert [o.name for o in upcoming([b, a], datetime(2026, 12, 1, 12, 0))] == ["Morph WORKSHOP02", "Phon WORKSHOP02"]


def test_weekly_timetable(tmp_path):
    p = tmp_path / "t.json"
    p.write_text('{"settings": {"use_lms": false}, "classes": [{"name": "Maths", "days": ["Tue"], "start": "23:30", "end": "00:30", "link": "https://teams.microsoft.com/l/x"}]}')
    slots, settings = load_timetable(p)
    now = datetime(2026, 12, 2, 0, 10)  # Wednesday just after midnight; Tuesday's class still on
    occ = current_class(weekly_occurrences(slots, now), now, settings)
    assert occ and occ.name == "Maths" and occ.end == datetime(2026, 12, 2, 0, 30)


def test_example_file_loads():
    slots, settings = load_timetable("timetable.example.json")
    assert slots == [] and settings.use_lms


def test_clock_is_pakistan_time_whatever_the_server_zone(monkeypatch):
    import time as _t
    from datetime import timezone

    from teams_autojoin.schedule import now

    monkeypatch.setenv("TZ", "America/New_York")
    if hasattr(_t, "tzset"):
        _t.tzset()
    utc = datetime.now(timezone.utc).replace(tzinfo=None)
    assert abs((now() - utc).total_seconds() - 5 * 3600) < 5
