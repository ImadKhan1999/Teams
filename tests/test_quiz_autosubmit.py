"""End-to-end tests for auto-attempt, auto-answer, auto-submit, score extraction, and re-attempt."""

import functools
import http.server
import json
import os
import threading
from pathlib import Path

import pytest

from teams_autojoin import quiz_solver, status
from teams_autojoin.quiz_extractor import QuizQuestion, parse_review_score_payload
from teams_autojoin.quiz_verifier import SourceEvidence
from teams_autojoin.schedule import Settings

CHROMIUM = os.environ.get("TEST_CHROMIUM", "/opt/pw-browsers/chromium")


class MockPortalSource:
    def __init__(self, name: str):
        self.name = name

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        if "meaningful" in question.prompt.lower():
            return SourceEvidence(source=self.name, candidate_answer="Morpheme", score=0.92)
        if "sound" in question.prompt.lower():
            return SourceEvidence(source=self.name, candidate_answer="True", score=0.95)
        return SourceEvidence(source=self.name, candidate_answer=None, score=0.0)


def test_resolve_quiz_entry_prefers_lti_over_moodle():
    quizzes = [
        {"quiz_id": "moodle_quiz:149858", "course": "Phonetics And Phonology", "source_type": "moodle_quiz", "url": "https://lms/moodle/149858", "status": "available"},
        {"quiz_id": "lti_quiz:149886", "course": "Phonetics And Phonology", "source_type": "lti_quiz", "url": "https://quiz.aiou.edu.pk/mod/quiz/view/5567", "status": "available"},
    ]
    picked = quiz_solver.resolve_quiz_entry("phonetics", quizzes)
    assert picked is not None
    assert picked["quiz_id"] == "lti_quiz:149886"
    assert quiz_solver.resolve_quiz_entry("1", quizzes)["quiz_id"] == "moodle_quiz:149858"
    assert quiz_solver.resolve_quiz_entry("2", quizzes)["quiz_id"] == "lti_quiz:149886"


def test_parse_review_score_payload_and_quiz_request(tmp_path, monkeypatch):
    parsed = parse_review_score_payload({
        "url": "https://quiz.aiou.edu.pk/quiz/5567/review/1",
        "gradeHeader": "Grade/20.00",
        "rows": [["#1", "Completed", "Dec 5", "Dec 5", "1m 10s", "18.00"]],
        "reattemptButton": "Re-attempt Quiz (2 left)",
        "text": "",
    })
    assert parsed["score_display"] == "18.00/20.00"
    assert parsed["can_reattempt"] is True
    assert parsed["remaining_attempts"] == 2

    req_file = tmp_path / "quiz.request"
    monkeypatch.setattr(status, "QUIZ_REQUEST", req_file)
    req_file.write_text(json.dumps({"target": "morphology", "reattempt": True, "auto_submit": True}), encoding="utf-8")
    req = status.consume_quiz_request()
    assert req == {"target": "morphology", "reattempt": True, "auto_submit": True}
    assert not req_file.exists()


def test_human_delay_stays_within_15_to_30_min_budget():
    from teams_autojoin.quiz_extractor import QuizInfo

    s = Settings(quiz_human_delay=True, quiz_min_question_delay_seconds=30, quiz_max_question_delay_seconds=55)
    info = QuizInfo(quiz_id="lti_quiz:1", title="QUIZ", course="Phonetics", url="https://x", source_type="lti_quiz", duration="45 Minutes")
    delays = [quiz_solver._target_question_delay(s, 30, info) for _ in range(50)]
    assert all(30.0 <= d <= 55.0 for d in delays)
    assert quiz_solver._target_question_delay(Settings(quiz_human_delay=False), 30, info) == 0.0


FAKE_PORTAL_HTML = """<!doctype html>
<html>
<head><title>AIOU Quiz Portal</title></head>
<body>
<div id="root"></div>
<script>
const qs = [
  { num: 1, prompt: "What is the smallest meaningful unit?", opts: [{id:"a", text:"Phoneme"}, {id:"b", text:"Morpheme"}] },
  { num: 2, prompt: "Phonetics studies speech sounds.", opts: [{id:"a", text:"True"}, {id:"b", text:"False"}] },
];
let attemptsUsed = 0;
let idx = 0;
let answers = {};

function renderLanding() {
  const btn = attemptsUsed === 0
    ? '<button onclick="startAttempt()">Start Attempt</button>'
    : `<button onclick="startAttempt()">Re-attempt Quiz (${3 - attemptsUsed} left)</button>`;
  document.getElementById('root').innerHTML = `
    <p>Course Title: 9077|G2258|MORPHOLOGY</p>
    <p>Duration: 45 Minutes</p>
    <p>Total attempts: 3</p>
    ${btn}
  `;
}

function startAttempt() {
  idx = 0;
  answers = {};
  renderQuestion();
}

function pick(optId) {
  answers[idx] = optId;
  renderQuestion();
}

function nextQ() {
  idx++;
  renderQuestion();
}

function finishAttempt() {
  attemptsUsed++;
  const score = (answers[0] === 'b' ? 10 : 0) + (answers[1] === 'a' ? 10 : 0);
  history.pushState({}, '', '/quiz/5651/review/1');
  document.getElementById('root').innerHTML = `
    <h2>Quiz Review</h2>
    <table>
      <thead><tr><th>Attempt</th><th>Status</th><th>Grade/20.00</th></tr></thead>
      <tbody><tr><td>#${attemptsUsed}</td><td>Completed</td><td>${score.toFixed(2)}</td></tr></tbody>
    </table>
    <button onclick="startAttempt()">Re-attempt Quiz (${3 - attemptsUsed} left)</button>
  `;
}

function renderQuestion() {
  const q = qs[idx];
  const cards = q.opts.map(o =>
    `<div class="border-1 rounded-lg cursor-pointer" onclick="pick('${o.id}')"><span>${o.id}</span><span>${o.text}</span></div>`
  ).join('');
  const nav = idx < qs.length - 1
    ? '<button onclick="nextQ()">Next</button>'
    : '<button onclick="finishAttempt()">Finish Attempt</button>';
  document.getElementById('root').innerHTML = `
    <div>Question ${q.num} of ${qs.length}</div>
    <h1>${q.prompt}</h1>
    <div class="space-y-3 mb-8">${cards}</div>
    ${nav}
  `;
}

renderLanding();
</script>
</body>
</html>
"""


@pytest.mark.skipif(not Path(CHROMIUM).exists() and not os.environ.get("TEST_CHROMIUM"), reason="no Chromium")
def test_fake_aiou_portal_autosubmit_score_and_reattempt(tmp_path, monkeypatch):
    site = tmp_path / "site"
    site.mkdir()
    (site / "quiz.html").write_text(FAKE_PORTAL_HTML, encoding="utf-8")

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    monkeypatch.setattr(status, "STATUS_FILE", tmp_path / "status.json")
    monkeypatch.setattr(status, "QUIZ_REPORT_FILE", tmp_path / "quiz_report.json")
    monkeypatch.setattr(quiz_solver, "QUIZ_HISTORY_FILE", tmp_path / "quiz_history.json")

    try:
        chrome = os.environ.get("TEST_CHROMIUM", CHROMIUM)
        settings = Settings(browser=chrome, headless=True, quiz_notify=True, quiz_human_delay=False)
        sources = [MockPortalSource("ai:anthropic"), MockPortalSource("wikipedia")]

        report = quiz_solver.solve_from_url(
            f"http://127.0.0.1:{srv.server_port}/quiz.html",
            settings,
            tmp_path / "profile",
            course_hint="Morphology",
            title_hint="QUIZ",
            allow_start=True,
            auto_submit=True,
            sources=sources,
        )
        assert report["submitted"] is True
        assert report["summary"]["total_questions"] == 2
        assert report["score"]["score_display"] == "20.00/20.00"
        assert report["score"]["can_reattempt"] is True
        assert report["score"]["remaining_attempts"] == 2
        rendered = quiz_solver.format_quiz_report_text(report)
        assert "20.00/20.00" in rendered
        assert "Re-attempt available" in rendered
    finally:
        srv.shutdown()
