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
