from teams_autojoin.quiz_extractor import QuizOption, QuizQuestion
from teams_autojoin.quiz_verifier import (
    DeterministicEvaluatorSource,
    SourceEvidence,
    _score_evidence_against_choices,
    verify_question,
)


class FakeSource:
    def __init__(self, name: str, answer: str | None = None, score: float = 0.0, error: str = ""):
        self.name = name
        self.answer = answer
        self.score = score
        self.error = error

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        if self.error:
            raise RuntimeError(self.error)
        return SourceEvidence(source=self.name, candidate_answer=self.answer, score=self.score, snippet="mock")


def _mc_question(prompt="What is the smallest meaningful unit of language?"):
    return QuizQuestion(
        question_id="q1",
        number=1,
        prompt=prompt,
        question_type="multiple_choice",
        options=[
            QuizOption("A", "Phoneme"),
            QuizOption("B", "Morpheme"),
            QuizOption("C", "Syllable"),
        ],
    )


def test_verified_when_multiple_independent_sources_agree():
    q = _mc_question()
    sources = [
        FakeSource("wikipedia", "Morpheme", 0.88),
        FakeSource("wiktionary", "Morpheme", 0.84),
        FakeSource("dictionary", "Morpheme", 0.78),
    ]
    res = verify_question(q, sources=sources, confidence_threshold=0.65, min_sources=2)
    assert res.status == "verified"
    assert not res.manual_review
    assert res.suggested_answer == "Morpheme"
    assert res.suggested_label == "B"
    assert res.confidence >= 0.80
    assert res.sources_used == ["wikipedia", "wiktionary", "dictionary"]


def test_single_source_alone_returns_best_answer_by_default_and_flags_if_strict():
    q = _mc_question()
    sources = [
        FakeSource("ai:anthropic", "Morpheme", 0.95),
        FakeSource("wikipedia", None, 0.0),
    ]
    res_default = verify_question(q, sources=sources, confidence_threshold=0.65, min_sources=2)
    assert not res_default.manual_review
    assert res_default.status == "low_confidence"
    assert res_default.suggested_answer == "Morpheme"

    res_strict = verify_question(
        q, sources=sources, confidence_threshold=0.65, min_sources=2, require_manual_review=True
    )
    assert res_strict.manual_review
    assert res_strict.status == "insufficient_evidence"
    assert res_strict.suggested_answer is None
    assert "1/2" in res_strict.review_reason


def test_conflicting_sources_penalize_and_ai_weight_breaks_ties():
    q = _mc_question()
    sources = [
        FakeSource("wikipedia", "Morpheme", 0.82),
        FakeSource("wiktionary", "Morpheme", 0.78),
        FakeSource("dictionary", "Phoneme", 0.80),
        FakeSource("duckduckgo", "Phoneme", 0.75),
    ]
    res_strict = verify_question(
        q, sources=sources, confidence_threshold=0.65, min_sources=2, require_manual_review=True
    )
    assert res_strict.manual_review
    assert res_strict.status == "conflicting"
    assert res_strict.suggested_answer is None
    assert res_strict.conflicts

    res_direct = verify_question(q, sources=sources, confidence_threshold=0.65, min_sources=2)
    assert not res_direct.manual_review
    assert res_direct.status == "conflicting"
    assert res_direct.suggested_answer == "Morpheme"


def test_source_exception_does_not_crash_verification():
    q = _mc_question()
    sources = [
        FakeSource("wikipedia", error="network timeout"),
        FakeSource("wiktionary", "Morpheme", 0.85),
        FakeSource("dictionary", "Morpheme", 0.82),
    ]
    res = verify_question(q, sources=sources, confidence_threshold=0.65, min_sources=2)
    assert res.status == "verified"
    assert res.suggested_answer == "Morpheme"
    assert any(e.error == "network timeout" for e in res.source_evidences)


def test_true_false_and_negation_passage_scoring():
    tf = QuizQuestion(
        question_id="q_tf",
        number=1,
        prompt="A morpheme is the smallest meaningful unit in a language.",
        question_type="true_false",
        options=[QuizOption("A", "True"), QuizOption("B", "False")],
    )
    ev = _score_evidence_against_choices(
        tf,
        ["In linguistics, a morpheme is the smallest meaningful unit in a language."],
        "wikipedia",
    )
    assert ev.candidate_answer == "True"
    assert ev.score >= 0.6

    neg_q = QuizQuestion(
        question_id="q_neg",
        number=2,
        prompt="Which of the following is NOT a bilabial consonant?",
        question_type="multiple_choice",
        options=[QuizOption("A", "p"), QuizOption("B", "b"), QuizOption("C", "velar")],
    )
    ev_neg = _score_evidence_against_choices(
        neg_q,
        ["Bilabial consonants include /p/, /b/, and /m/ articulated with both lips."],
        "wikipedia",
    )
    assert ev_neg.candidate_answer == "velar"


def test_deterministic_math_evaluator():
    q = QuizQuestion(
        question_id="q_math",
        number=1,
        prompt="Calculate 15 + 27",
        question_type="numerical",
        options=[QuizOption("A", "40"), QuizOption("B", "42")],
    )
    ev = DeterministicEvaluatorSource().verify(q)
    assert ev.candidate_answer == "42"
    assert ev.score >= 0.9


def test_parse_ai_json_normalizes_prefixed_option_label():
    from teams_autojoin.quiz_verifier import _parse_ai_json

    q = _mc_question()
    ev = _parse_ai_json('{"answer": "B. Morpheme", "confidence": 0.96, "reason": "ok"}', q, "ai:anthropic")
    assert ev.candidate_answer == "Morpheme"
    assert ev.score == 0.96


def test_high_confidence_ai_not_overridden_by_weak_keyword_hits():
    q = QuizQuestion(
        question_id="q_ipa",
        number=30,
        prompt="The vowel sound in the word 'book' is:",
        question_type="multiple_choice",
        options=[QuizOption("A", "/ʊ/"), QuizOption("B", "/uː/")],
    )
    sources = [
        FakeSource("wikipedia", "/uː/", 0.45),
        FakeSource("wiktionary", "/uː/", 0.45),
        FakeSource("dictionary", "/uː/", 0.45),
        FakeSource("ai:anthropic", "/ʊ/", 0.95),
    ]
    res = verify_question(q, sources=sources)
    assert res.suggested_answer == "/ʊ/"
