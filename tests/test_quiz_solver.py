import json

from teams_autojoin import quiz_solver, status
from teams_autojoin.quiz_extractor import QuizQuestion
from teams_autojoin.quiz_verifier import SourceEvidence
from teams_autojoin.schedule import Settings


class StubSource:
    def __init__(self, name: str, answers: dict[str, tuple[str | None, float]]):
        self.name = name
        self.answers = answers

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        ans, sc = self.answers.get(question.question_id, (None, 0.0))
        return SourceEvidence(source=self.name, candidate_answer=ans, score=sc, snippet="stub")


def test_solve_from_html_file_and_persist_report(tmp_path, monkeypatch):
    status_file = tmp_path / "status.json"
    report_file = tmp_path / "quiz_report.json"
    history_file = tmp_path / "quiz_history.json"
    monkeypatch.setattr(status, "STATUS_FILE", status_file)
    monkeypatch.setattr(status, "QUIZ_REPORT_FILE", report_file)
    monkeypatch.setattr(quiz_solver, "QUIZ_HISTORY_FILE", history_file)
    monkeypatch.setattr(status, "_status", {"state": "idle", "class": None, "since": None, "updated": None, "upcoming": [], "events": [], "quizzes": [], "last_quiz_report": None})

    html_file = tmp_path / "quiz.html"
    html_file.write_text(
        """
        <div id="q1" class="que multichoice">
          <div class="qtext">What is the study of speech sounds?</div>
          <div class="answer">
            <div><input type="radio" value="0"><div data-region="answer-label"><div class="flex-fill">Phonetics</div></div></div>
            <div><input type="radio" value="1"><div data-region="answer-label"><div class="flex-fill">Syntax</div></div></div>
          </div>
        </div>
        <div id="q2" class="que multichoice">
          <div class="qtext">Ambiguous question with no consensus</div>
          <div class="answer">
            <div><input type="radio" value="0"><div data-region="answer-label"><div class="flex-fill">Option X</div></div></div>
            <div><input type="radio" value="1"><div data-region="answer-label"><div class="flex-fill">Option Y</div></div></div>
          </div>
        </div>
        """,
        encoding="utf-8",
    )

    sources = [
        StubSource("wikipedia", {"q1": ("Phonetics", 0.9), "q2": ("Option X", 0.7)}),
        StubSource("wiktionary", {"q1": ("Phonetics", 0.85), "q2": ("Option Y", 0.7)}),
    ]
    settings = Settings(quiz_notify=True)
    report = quiz_solver.solve_from_html_file(
        html_file,
        settings,
        course="Phonetics And Phonology",
        title="Workshop Quiz 1",
        sources=sources,
    )

    assert report["summary"]["total_questions"] == 2
    assert report["summary"]["verified_count"] == 2
    assert report["summary"]["manual_review_count"] == 0
    assert report["questions"][0]["suggested_answer"] == "Phonetics"
    assert report["questions"][1]["suggested_answer"] == "Option X"
    assert report["questions"][1]["status"] == "conflicting"

    saved = json.loads(report_file.read_text(encoding="utf-8"))
    assert saved["quiz"]["course"] == "Phonetics And Phonology"
    st = json.loads(status_file.read_text(encoding="utf-8"))
    assert st["events"][-1]["kind"] == "quiz_report"
    assert st["last_quiz_report"]["report_id"] == report["report_id"]

    rendered = quiz_solver.format_quiz_report_text(report)
    assert "Phonetics And Phonology" in rendered
    assert "VERIFIED" in rendered
    assert "CONFLICTING" in rendered


def test_quiz_notify_disabled_skips_status_event(tmp_path, monkeypatch):
    status_file = tmp_path / "status.json"
    report_file = tmp_path / "quiz_report.json"
    history_file = tmp_path / "quiz_history.json"
    monkeypatch.setattr(status, "STATUS_FILE", status_file)
    monkeypatch.setattr(status, "QUIZ_REPORT_FILE", report_file)
    monkeypatch.setattr(quiz_solver, "QUIZ_HISTORY_FILE", history_file)
    monkeypatch.setattr(status, "_status", {"state": "idle", "class": None, "since": None, "updated": None, "upcoming": [], "events": [], "quizzes": [], "last_quiz_report": None})

    html_file = tmp_path / "quiz.html"
    html_file.write_text("<p>1. What is 2 + 2?\nA) 4\nB) 5</p>", encoding="utf-8")
    sources = [
        StubSource("wikipedia", {"q1": ("4", 0.9)}),
        StubSource("deterministic", {"q1": ("4", 0.95)}),
    ]
    quiz_solver.solve_from_html_file(html_file, Settings(quiz_notify=False), sources=sources)
    st = json.loads(status_file.read_text(encoding="utf-8"))
    assert st["events"] == []
