from teams_autojoin.lms import parse_quiz_activity
from teams_autojoin.quiz_extractor import (
    extract_questions_from_html,
    parse_quiz_landing_text,
)

MOODLE_SAMPLE_HTML = """
<div id="question-101-1" class="que multichoice">
  <div class="info"><span class="qno">1</span></div>
  <div class="content">
    <div class="qtext"><p>What is the smallest meaningful unit of language?</p></div>
    <div class="answer">
      <div class="r0">
        <input type="radio" name="q1" value="0" id="q1_0">
        <div data-region="answer-label"><span class="answernumber">a. </span><div class="flex-fill">Phoneme</div></div>
      </div>
      <div class="r1">
        <input type="radio" name="q1" value="1" id="q1_1">
        <div data-region="answer-label"><span class="answernumber">b. </span><div class="flex-fill">Morpheme</div></div>
      </div>
      <div class="r0">
        <input type="radio" name="q1" value="2" id="q1_2">
        <div data-region="answer-label"><span class="answernumber">c. </span><div class="flex-fill">Allophone</div></div>
      </div>
      <div class="r1">
        <input type="radio" name="q1" value="-1">
        <div data-region="answer-label"><div class="flex-fill">Clear my choice</div></div>
      </div>
    </div>
  </div>
</div>
<div id="question-101-2" class="que truefalse">
  <div class="info"><span class="qno">2</span></div>
  <div class="content">
    <div class="qtext">Phonology studies how speech sounds function as a system in a language.</div>
    <div class="answer">
      <div class="r0"><input type="radio" name="q2" value="1"><div data-region="answer-label"><div class="flex-fill">True</div></div></div>
      <div class="r1"><input type="radio" name="q2" value="0"><div data-region="answer-label"><div class="flex-fill">False</div></div></div>
    </div>
  </div>
</div>
<div id="question-101-3" class="que multichoice">
  <div class="info"><span class="qno">3</span></div>
  <div class="content">
    <div class="qtext">Select all bound morpheme types:</div>
    <div class="answer">
      <div class="r0"><input type="checkbox" name="q3a" value="1"><div data-region="answer-label"><div class="flex-fill">Prefix</div></div></div>
      <div class="r1"><input type="checkbox" name="q3b" value="1"><div data-region="answer-label"><div class="flex-fill">Suffix</div></div></div>
    </div>
  </div>
</div>
<div id="question-101-4" class="que numerical">
  <div class="info"><span class="qno">4</span></div>
  <div class="content">
    <div class="qtext">What is 12 + 8?</div>
    <div class="answer"><input type="number" name="q4"></div>
  </div>
</div>
<div id="question-101-5" class="que match">
  <div class="info"><span class="qno">5</span></div>
  <div class="content">
    <div class="qtext">Match the term to voiced bilabial stop:</div>
    <div class="answer">
      <select name="q5">
        <option value="0">Choose...</option>
        <option value="1">/b/</option>
        <option value="2">/p/</option>
      </select>
    </div>
  </div>
</div>
"""


def test_extract_moodle_formats():
    qs = extract_questions_from_html(MOODLE_SAMPLE_HTML)
    assert len(qs) == 5

    assert qs[0].number == 1
    assert qs[0].question_type == "multiple_choice"
    assert [o.text for o in qs[0].options] == ["Phoneme", "Morpheme", "Allophone"]
    assert [o.label for o in qs[0].options] == ["A", "B", "C"]

    assert qs[1].question_type == "true_false"
    assert [o.text for o in qs[1].options] == ["True", "False"]

    assert qs[2].question_type == "multi_select"
    assert [o.text for o in qs[2].options] == ["Prefix", "Suffix"]

    assert qs[3].question_type == "numerical"
    assert qs[3].options == []

    assert qs[4].question_type == "dropdown"
    assert [o.text for o in qs[4].options] == ["/b/", "/p/"]


def test_extract_teams_forms_radiogroup():
    html = """
    <div data-automation-id="questionItem">
      <h3 data-automation-id="questionTitle">Which organ is active in bilabial sounds?</h3>
      <label><input type="radio" name="x" value="lips"> Lips</label>
      <label><input type="radio" name="x" value="velum"> Velum</label>
    </div>
    """
    qs = extract_questions_from_html(html)
    assert len(qs) == 1
    assert qs[0].question_type == "multiple_choice"
    assert [o.text for o in qs[0].options] == ["Lips", "Velum"]


def test_extract_plain_text_quiz():
    text = """
    1. What does IPA stand for?
    A) International Phonetic Alphabet
    B) Indian Phonology Association
    2. All English vowels are voiced.
    A. True
    B. False
    """
    qs = extract_questions_from_html(text)
    assert len(qs) == 2
    assert qs[0].question_type == "multiple_choice"
    assert qs[1].question_type == "true_false"


def test_ignores_empty_ui_fieldsets():
    html = '<fieldset id="id_honestycheckheader"><legend>Time limit</legend><p>You have 45 minutes.</p></fieldset>'
    assert extract_questions_from_html(html) == []


def test_parse_lms_quiz_activity_and_landing_text():
    base = "https://lms.aiou.edu.pk"
    lti = parse_quiz_activity({"id": "149886", "mod": "lti", "name": "QUIZ", "avail": ""}, "Phonetics And Phonology", base)
    assert lti is not None
    assert lti.source_type == "lti_quiz"
    assert lti.url == f"{base}/mod/lti/view.php?id=149886"

    assert parse_quiz_activity({"id": "39484", "mod": "url", "name": "WORKSHOP01", "avail": ""}, "Morphology", base) is None

    landing = """
    Course Title: 9056|G2214|PHONETICS AND PHONOLOGY
    Quiz Open Time:
    04 Dec, 2026 - 4:00 AM
    Quiz Close Time:
    07 Dec, 2026 - 4:00 AM
    Total attempts:
    3
    Duration:
    45 Minutes
    Start Attempt
    """
    info = parse_quiz_landing_text(landing, "https://quiz.aiou.edu.pk/mod/quiz/view/5567", "Fallback")
    assert info.course == "Phonetics And Phonology"
    assert info.status == "available"
    assert info.duration == "45 Minutes"
    assert info.close_time == "07 Dec, 2026 - 4:00 AM"
