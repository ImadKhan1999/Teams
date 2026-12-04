'use strict';
const test = require('node:test');
const assert = require('node:assert');
const R = require('../replies');

const now = R.parse('2026-12-02 21:20:00');
const st = {
  state: 'in_meeting', class: 'Phonetics And Phonology WORKSHOP03',
  class_start: '2026-12-02 20:40:00', class_end: '2026-12-02 22:40:00',
  since: '2026-12-02 20:43:45', updated: '2026-12-02 21:19:40',
  upcoming: [
    { name: 'Phonetics And Phonology WORKSHOP03', start: '2026-12-02 20:40:00', end: '2026-12-02 22:40:00' },
    { name: 'Morphology WORKSHOP04', start: '2026-12-03 18:20:00', end: '2026-12-03 20:20:00' },
    { name: 'Phonetics And Phonology WORKSHOP04', start: '2026-12-03 20:40:00', end: '2026-12-03 22:40:00' },
  ],
  events: [{ id: 3, time: '2026-12-02 20:43:45', kind: 'joined', text: 'Joined Phonetics And Phonology WORKSHOP03 (mic and camera off).' }],
};

test('status while in class', () => {
  const r = R.replyFor('Status', st, now);
  assert.match(r, /In the class/);
  assert.match(r, /Ends: 10:40 PM/);
  assert.match(r, /36 min ago/);
  assert.match(r, /Next: Morphology WORKSHOP04, Thu 3 Dec 6:20 PM/);
});

test('status warns when app is not running', () => {
  const r = R.replyFor('status', { ...st, updated: '2026-12-02 20:00:00' }, now);
  assert.match(r, /isn't running/);
});

test('today and schedule', () => {
  const today = R.replyFor('today', st, now);
  assert.match(today, /8:40 PM–10:40 PM  Phonetics And Phonology WORKSHOP03  ← on now/);
  assert.doesNotMatch(today, /Morphology/);
  const all = R.replyFor('/schedule', st, now);
  assert.match(all, /\*Thu 3 Dec\*/);
  assert.match(all, /6:20 PM–8:20 PM  Morphology WORKSHOP04/);
});

test('next and unknown text', () => {
  assert.match(R.replyFor('next', st, now), /Morphology WORKSHOP04[\s\S]*in 21 h 0 min/);
  assert.strictEqual(R.replyFor('buy milk', st, now), null);
  assert.strictEqual(R.replyFor('', st, now), null);
});

test('bot messages are marked so the bot ignores them', () => {
  assert.ok(R.replyFor('help', st, now).startsWith(R.BOT_MARK));
  assert.ok(R.eventMessage(st.events[0]).startsWith(R.BOT_MARK + ' ✅'));
});

test('screenshot commands', () => {
  for (const c of ['ss', 'SS', 'Screenshot', '/ss', 'screen shot']) assert.ok(R.isScreenshotCommand(c), c);
  assert.ok(!R.isScreenshotCommand('ss please later'));
  assert.match(R.HELP, /\*ss\*/);
});

test('quiz summary, report formatting, chunking, and notify commands', () => {
  const quizSt = {
    ...st,
    quizzes: [
      { quiz_id: 'lti_quiz:149886', course: 'Phonetics And Phonology', title: 'QUIZ', status: 'available', duration: '45 Minutes', close_time: '07 Dec, 2026 - 4:00 AM' },
      { quiz_id: 'lti_quiz:150474', course: 'Morphology', title: 'QUIZ', status: 'completed', solved: true, score_display: '19.00/20.00', duration: '45 Minutes' },
      { quiz_id: 'lti_quiz:999001', course: 'Classical Drama', title: 'QUIZ', status: 'available', duration: '45 Minutes' },
    ],
  };
  const report = {
    report_id: 'abc123',
    generated_at: '2026-12-05 00:10:00',
    quiz: { quiz_id: 'lti_quiz:149886', title: 'Workshop Quiz', course: 'Phonetics And Phonology', source_type: 'lti_quiz' },
    submitted: true,
    score: { score_display: '18.00/20.00', remaining_attempts: 2, can_reattempt: true },
    summary: { total_questions: 2, verified_count: 1, manual_review_count: 1, average_confidence: 0.68, sources_consulted: ['wikipedia', 'wiktionary'] },
    questions: [
      {
        number: 1, question_type: 'multiple_choice', prompt: 'Smallest meaningful unit?',
        suggested_label: 'B', suggested_answer: 'Morpheme', confidence: 0.89, manual_review: false,
        sources_used: ['wikipedia', 'wiktionary'], review_reason: '', conflicts: [],
      },
      {
        number: 2, question_type: 'true_false', prompt: 'Ambiguous item?',
        suggested_label: null, suggested_answer: null, confidence: 0.47, manual_review: true,
        sources_used: ['wikipedia'], review_reason: 'Only 1/2 independent source(s) agreed.', conflicts: ['False supported by wiktionary'],
      },
    ],
    manual_review_questions: [
      { number: 2, question_id: 'q2', prompt: 'Ambiguous item?', reason: 'Only 1/2 independent source(s) agreed.' },
    ],
  };

  const sum = R.replyFor('quiz', quizSt, now, report);
  assert.match(sum, /1\. ✅ \*Phonetics And Phonology\* — QUIZ \[solved \| Score: 18\.00\/20\.00/);
  assert.match(sum, /2\. ✅ \*Morphology\* — QUIZ \[solved \| Score: 19\.00\/20\.00/);
  assert.match(sum, /3\. \*Classical Drama\* — QUIZ \[available \| 45 Minutes\]/);
  assert.match(sum, /Reply with a number/);
  assert.match(sum, /Answered: 1\/2/);

  const rep = R.replyFor('quiz report', quizSt, now, report);
  assert.match(rep, /Quiz Verification Report/);
  assert.match(rep, /B\. Morpheme/);
  assert.match(rep, /89%/);
  assert.match(rep, /wikipedia, wiktionary/);
  assert.match(rep, /No answer found/);
  assert.match(rep, /Manual Review Queue:/);
  assert.match(rep, /18\.00\/20\.00/);
  assert.match(rep, /reattempt Phonetics And Phonology/);

  assert.deepStrictEqual(R.parseQuizActionCommand('solve morphology'), { reattempt: false, target: 'morphology', auto_submit: true });
  assert.deepStrictEqual(R.parseQuizActionCommand('reattempt phonetics'), { reattempt: true, target: 'phonetics', auto_submit: true });
  assert.deepStrictEqual(R.parseQuizActionCommand('reattempt'), { reattempt: true, target: '', auto_submit: true });
  assert.deepStrictEqual(R.parseQuizActionCommand('1', quizSt), { reattempt: false, target: 'lti_quiz:149886', label: '1. Phonetics And Phonology', auto_submit: true });
  assert.deepStrictEqual(R.parseQuizActionCommand('2', quizSt), { reattempt: true, target: 'lti_quiz:150474', label: '2. Morphology', auto_submit: true });
  assert.deepStrictEqual(R.parseQuizActionCommand('3', quizSt), { reattempt: false, target: 'lti_quiz:999001', label: '3. Classical Drama', auto_submit: true });
  assert.strictEqual(R.parseQuizActionCommand('9', quizSt), null);
  assert.strictEqual(R.parseQuizActionCommand('hello there'), null);

  const chunks = R.quizReportChunks(report, { maxChars: 420 });
  assert.ok(chunks.length >= 2);
  for (const c of chunks) assert.ok(c.startsWith(R.BOT_MARK));

  assert.strictEqual(R.quizNotifyCommand('quiz notify on'), 'on');
  assert.strictEqual(R.quizNotifyCommand('quiz notify off'), 'off');
  assert.strictEqual(R.quizNotifyCommand('/quiz notify'), 'status');
  assert.ok(R.isQuizReportCommand('quiz report'));
  assert.ok(R.eventMessage({ kind: 'quiz_report', text: 'Report ready' }).startsWith(R.BOT_MARK + ' 📊'));
});
