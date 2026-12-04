// Builds the bot's WhatsApp replies from status.json and autojoin.log. No WhatsApp code here so it can be tested.
'use strict';

const fs = require('fs');
const path = require('path');

const APP_DIR = path.resolve(__dirname, '..');
const STATUS_FILE = path.join(APP_DIR, 'status.json');
const QUIZ_REPORT_FILE = path.join(APP_DIR, 'quiz_report.json');
const QUIZ_HISTORY_FILE = path.join(APP_DIR, 'quiz_history.json');
const QUIZ_REQUEST = path.join(APP_DIR, 'quiz.request');
const LOG_FILE = path.join(APP_DIR, 'autojoin.log');
const SCREENSHOT_REQUEST = path.join(APP_DIR, 'screenshot.request');
const SCREENSHOT_FILE = path.join(APP_DIR, 'screenshot.png');
const BOT_MARK = '🤖'; // every bot message starts with this, so the bot never answers itself
const STALE_MINUTES = 5;

const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

// Times in status.json are Pakistan time written as "2026-12-02 20:43:45". Treat them as plain
// wall-clock values (stored in a Date's UTC fields) so the server's own time zone never matters.
function parse(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})(?::(\d{2}))?/.exec(s || '');
  return m ? new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0))) : null;
}

function pkNow() {
  return new Date(Date.now() + 5 * 3600 * 1000); // PKT = UTC+5 in the UTC fields
}

function time12(d) {
  const h = d.getUTCHours();
  return `${((h + 11) % 12) + 1}:${String(d.getUTCMinutes()).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`;
}

function day(d) {
  return `${DAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
}

function sameDay(a, b) {
  return a.getUTCFullYear() === b.getUTCFullYear() && a.getUTCMonth() === b.getUTCMonth() && a.getUTCDate() === b.getUTCDate();
}

function ago(d, now) {
  const mins = Math.round((now - d) / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins} min ago`;
  const h = Math.floor(mins / 60);
  return `${h} h ${mins % 60} min ago`;
}

function readStatus(file = STATUS_FILE) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return null;
  }
}

function readQuizReport(file = QUIZ_REPORT_FILE) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return null;
  }
}

function readQuizHistory(file = QUIZ_HISTORY_FILE) {
  try {
    const data = JSON.parse(fs.readFileSync(file, 'utf8'));
    return Array.isArray(data) ? data : [];
  } catch {
    return [];
  }
}

function appAlive(st, now = pkNow()) {
  const u = st && parse(st.updated);
  return !!u && now - u < STALE_MINUTES * 60000;
}

function classLine(c) {
  const s = parse(c.start);
  const e = parse(c.end);
  return `• ${time12(s)}–${time12(e)}  ${c.name}`;
}

const STATE_TEXT = {
  idle: 'Waiting for the next class',
  joining: 'Joining the class now',
  lobby: 'In the lobby, waiting for the teacher to let you in',
  in_meeting: '✅ In the class (mic and camera off)',
};

function statusReply(st, now = pkNow()) {
  if (!st) return `${BOT_MARK} I can't find the app's status yet. Is start.bat running?`;
  const lines = [`${BOT_MARK} *Status* (${day(now)}, ${time12(now)} PKT)`];
  if (!appAlive(st, now)) {
    const u = parse(st.updated);
    lines.push(`⚠️ The auto-join app isn't running${u ? ` (last seen ${ago(u, now)})` : ''}. Start start.bat on the server.`);
  } else {
    lines.push(STATE_TEXT[st.state] || st.state);
    if (st.class && st.state !== 'idle') {
      const since = parse(st.since);
      lines.push(`Class: ${st.class}`);
      if (st.class_end) lines.push(`Ends: ${time12(parse(st.class_end))}`);
      if (since) lines.push(`Since: ${time12(since)} (${ago(since, now)})`);
    }
  }
  const next = (st.upcoming || []).find((c) => parse(c.start) > now);
  if (next) lines.push(`Next: ${next.name}, ${day(parse(next.start))} ${time12(parse(next.start))}`);
  const lastJoin = [...(st.events || [])].reverse().find((e) => ['joined', 'left', 'error', 'rejoining'].includes(e.kind));
  if (lastJoin) lines.push(`Last event: ${lastJoin.text} (${ago(parse(lastJoin.time), now)})`);
  return lines.join('\n');
}

function scheduleReply(st, { todayOnly = false, now = pkNow() } = {}) {
  if (!st) return `${BOT_MARK} I can't find the app's status yet. Is start.bat running?`;
  let classes = (st.upcoming || []).filter((c) => parse(c.end) > now);
  if (todayOnly) classes = classes.filter((c) => sameDay(parse(c.start), now));
  if (!classes.length) return `${BOT_MARK} No ${todayOnly ? 'more classes today' : 'upcoming classes found'}.`;
  const lines = [`${BOT_MARK} *${todayOnly ? 'Today' : 'Upcoming classes'}* (PKT)`];
  let lastDay = '';
  for (const c of classes.slice(0, 20)) {
    const d = day(parse(c.start));
    if (!todayOnly && d !== lastDay) {
      lines.push(`\n*${d}*`);
      lastDay = d;
    }
    const live = parse(c.start) <= now ? '  ← on now' : '';
    lines.push(classLine(c) + live);
  }
  return lines.join('\n');
}

function nextReply(st, now = pkNow()) {
  const next = st && (st.upcoming || []).find((c) => parse(c.start) > now);
  if (!next) return `${BOT_MARK} No upcoming class found.`;
  const s = parse(next.start);
  const mins = Math.round((s - now) / 60000);
  const inText = mins < 60 ? `${mins} min` : `${Math.floor(mins / 60)} h ${mins % 60} min`;
  return `${BOT_MARK} Next: *${next.name}*\n${day(s)}, ${time12(s)} PKT (in ${inText}). I'll join 2 minutes early.`;
}

function logReply(lines = 15, file = LOG_FILE) {
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  } catch {
    return `${BOT_MARK} No log file yet.`;
  }
  const tail = text.trimEnd().split(/\r?\n/).slice(-lines).map((l) => l.replace(/^\d{4}-\d{2}-\d{2} /, ''));
  return `${BOT_MARK} *Last ${tail.length} log lines*\n\`\`\`${tail.join('\n')}\`\`\``;
}

function historyReply(st, now = pkNow()) {
  const evs = ((st && st.events) || []).slice(-10);
  if (!evs.length) return `${BOT_MARK} Nothing has happened yet.`;
  return [`${BOT_MARK} *Recent activity*`, ...evs.map((e) => `• ${day(parse(e.time))} ${time12(parse(e.time))}: ${e.text}`)].join('\n');
}

function quizSummaryReply(st = readStatus(), report = readQuizReport(), history = readQuizHistory()) {
  const quizzes = (st && st.quizzes) || [];
  const solvedMap = new Map();
  for (const item of history || []) {
    if (!item || !item.submitted || !item.quiz) continue;
    const scoreText = (item.score && item.score.score_display) || '';
    if (item.quiz.quiz_id) solvedMap.set(item.quiz.quiz_id, scoreText);
    if (item.quiz.url) solvedMap.set(item.quiz.url, scoreText);
  }
  if (report && report.submitted && report.quiz) {
    const scoreText = (report.score && report.score.score_display) || '';
    if (report.quiz.quiz_id) solvedMap.set(report.quiz.quiz_id, scoreText);
    if (report.quiz.url) solvedMap.set(report.quiz.url, scoreText);
  }

  const lines = [`${BOT_MARK} *Quizzes*`];
  if (!quizzes.length) {
    lines.push('No LMS quizzes detected yet.');
  } else {
    quizzes.slice(0, 12).forEach((q, idx) => {
      const isSolved = !!(q.solved || q.status === 'completed' || solvedMap.has(q.quiz_id) || solvedMap.has(q.url));
      const tick = isSolved ? '✅ ' : '';
      const score = q.score_display || solvedMap.get(q.quiz_id) || solvedMap.get(q.url) || '';
      const statusLabel = isSolved ? (score ? `solved | Score: ${score}` : 'solved') : (q.status || 'available');
      const close = !isSolved && q.close_time ? ` | closes ${q.close_time}` : '';
      const dur = q.duration ? ` | ${q.duration}` : '';
      lines.push(`${idx + 1}. ${tick}*${q.course || 'Course'}* — ${q.title || 'Quiz'} [${statusLabel}${dur}${close}]`);
    });
    lines.push('');
    lines.push('Reply with a number (e.g. *1* or *2*) to solve & auto-submit, or *reattempt 2* to try again.');
  }
  const latest = report || (st && st.last_quiz_report);
  if (latest && latest.summary) {
    const qz = latest.quiz || {};
    const sm = latest.summary || {};
    const sc = latest.score || {};
    const avg = Math.round((sm.average_confidence || 0) * 100);
    lines.push('');
    lines.push(`📊 *Latest report*: ${qz.course || 'Course'} - ${qz.title || 'Quiz'}`);
    lines.push(`Answered: ${sm.verified_count || 0}/${sm.total_questions || 0} | Avg confidence: ${avg}%`);
    if (sc.score_display) {
      const rem = sc.remaining_attempts != null ? ` (${sc.remaining_attempts} attempts left)` : '';
      lines.push(`Score: *${sc.score_display}*${rem}`);
    }
    lines.push('Send *quiz report* for full details.');
  }
  return lines.join('\n');
}

function quizReportChunks(report = readQuizReport(), { maxChars = 3500 } = {}) {
  if (!report || !(report.questions || []).length && !(report.quiz)) {
    return [`${BOT_MARK} No quiz verification report available yet.`];
  }
  const qz = report.quiz || {};
  const sm = report.summary || {};
  const sc = report.score || {};
  const avg = Math.round((sm.average_confidence || 0) * 100);
  const sources = (sm.sources_consulted || []).join(', ') || 'None';
  const headerLines = [
    `${BOT_MARK} 📊 *Quiz Verification Report*`,
    `*Course:* ${qz.course || 'Unknown'}`,
    `*Quiz:* ${qz.title || 'Quiz'} (${qz.quiz_id || '-'})`,
    `*Generated:* ${report.generated_at || '-'} PKT`,
    `*Summary:* ${sm.verified_count || 0}/${sm.total_questions || 0} verified | Avg confidence: ${avg}%`,
    `*Sources:* ${sources}`,
  ];
  if (report.submitted) headerLines.push('*Submitted:* Yes ✅');
  if (sc.score_display) {
    const rem = sc.remaining_attempts != null ? ` | Remaining attempts: ${sc.remaining_attempts}` : '';
    headerLines.push(`*Score / Grade:* ${sc.score_display}${rem}`);
  }
  const header = headerLines.join('\n');

  const blocks = [];
  for (const q of report.questions || []) {
    const conf = Math.round((q.confidence || 0) * 100);
    const statusIcon = q.manual_review
      ? `⚠️ Manual Review (${conf}%)`
      : q.status === 'verified'
        ? `✅ Verified (${conf}%)`
        : `ℹ️ ${q.status || 'Answered'} (${conf}%)`;
    const ans = q.suggested_answer
      ? `${q.suggested_label ? q.suggested_label + '. ' : ''}${q.suggested_answer}`
      : 'No answer found';
    const qSources = (q.sources_used || []).join(', ') || 'None';
    const qLines = [
      `*Q${q.number}* [${q.question_type || 'question'}]: ${q.prompt}`,
      `• *Suggested:* ${ans}`,
      `• *Verification:* ${statusIcon}`,
      `• *Sources:* ${qSources}`,
    ];
    if (q.review_reason) qLines.push(`• *Note:* ${q.review_reason}`);
    if ((q.conflicts || []).length) qLines.push(`• *Conflicts:* ${q.conflicts.join('; ')}`);
    blocks.push(qLines.join('\n'));
  }

  const manual = report.manual_review_questions || [];
  if (manual.length) {
    const footerLines = ['*Manual Review Queue:*'];
    for (const m of manual) {
      footerLines.push(`• Q${m.number}: ${(m.prompt || '').slice(0, 90)} — ${m.reason || 'Verify manually'}`);
    }
    blocks.push(footerLines.join('\n'));
  }
  if (sc.can_reattempt) {
    blocks.push(`🔄 Not satisfied with your score? Send *reattempt ${qz.course || ''}* to start a new attempt.`);
  }

  const chunks = [];
  let cur = header;
  for (const b of blocks) {
    if (cur.length + b.length + 2 > maxChars) {
      chunks.push(cur);
      cur = `${BOT_MARK} 📊 *Quiz Report (cont.)*\n\n${b}`;
    } else {
      cur += `\n\n${b}`;
    }
  }
  if (cur) chunks.push(cur);
  return chunks;
}

function quizNotifyCommand(text) {
  const norm = (text || '').trim().toLowerCase().replace(/^[\/!.]/, '').replace(/\s+/g, ' ');
  if (norm === 'quiz notify on' || norm === 'quiz notifications on') return 'on';
  if (norm === 'quiz notify off' || norm === 'quiz notifications off') return 'off';
  if (norm === 'quiz notify' || norm === 'quiz notifications') return 'status';
  return null;
}

function isQuizReportCommand(text) {
  const norm = (text || '').trim().toLowerCase().replace(/^[\/!.]/, '').replace(/\s+/g, ' ');
  return ['quiz report', 'quiz details', 'quizreport'].includes(norm);
}

function parseQuizActionCommand(text, st = null) {
  const clean = (text || '').trim().replace(/^[\/!.]/, '').replace(/\s+/g, ' ');
  const low = clean.toLowerCase();
  const quizzes = (st && Array.isArray(st.quizzes)) ? st.quizzes : [];
  if (/^\d{1,2}$/.test(clean) && quizzes.length) {
    const idx = parseInt(clean, 10) - 1;
    if (idx >= 0 && idx < quizzes.length) {
      const q = quizzes[idx];
      const isSolved = !!(q.solved || q.status === 'completed');
      return { reattempt: isSolved, target: q.quiz_id || q.url || String(idx + 1), label: `${idx + 1}. ${q.course || 'Quiz'}`, auto_submit: true };
    }
  }
  for (const prefix of ['reattempt', 're-attempt', 'retake', 'quiz reattempt']) {
    if (low === prefix || low.startsWith(prefix + ' ')) {
      return { reattempt: true, target: clean.slice(prefix.length).trim(), auto_submit: true };
    }
  }
  for (const prefix of ['solve quiz', 'auto solve', 'quiz solve', 'solve']) {
    if (low === prefix || low.startsWith(prefix + ' ')) {
      return { reattempt: false, target: clean.slice(prefix.length).trim(), auto_submit: true };
    }
  }
  return null;
}

const HELP = `${BOT_MARK} *Teams Auto-Join bot*
Send one of these:
• *status*: is it in class right now?
• *today*: today's classes
• *schedule*: all upcoming classes
• *next*: the next class
• *history*: recent joins and leaves
• *quiz*: numbered list of quizzes (reply with *1*, *2*, etc. to solve)
• *quiz report*: full quiz answers, score, confidence & sources
• *solve <number or course>*: auto-solve and auto-submit a quiz
• *reattempt <number or course>*: re-attempt and re-submit a quiz
• *quiz notify on/off*: toggle quiz WhatsApp alerts
• *ss* or *screenshot*: picture of the class right now
• *log*: last lines of the app's log
• *help*: this list
I also message you when I join, leave, get dropped, detect a quiz, or hit a problem.`;

function isScreenshotCommand(text) {
  const cmd = (text || '').trim().toLowerCase().replace(/^[\/!.]/, '');
  return ['ss', 'screenshot', 'screen shot', 'screen', 'pic', 'snap'].includes(cmd);
}

function replyFor(text, st = readStatus(), now = pkNow(), quizReport = readQuizReport()) {
  if (isQuizReportCommand(text)) return quizReportChunks(quizReport).join('\n\n');
  const cmd = (text || '').trim().toLowerCase().replace(/^[\/!.]/, '').split(/\s+/)[0];
  switch (cmd) {
    case 'status': case 'progress': case 'joined': case 's':
      return statusReply(st, now);
    case 'today': case 'classes': case 't':
      return scheduleReply(st, { todayOnly: true, now });
    case 'schedule': case 'week': case 'upcoming': case 'all':
      return scheduleReply(st, { now });
    case 'next': case 'n':
      return nextReply(st, now);
    case 'history': case 'activity': case 'h':
      return historyReply(st, now);
    case 'quiz': case 'quizzes': case 'q':
      return quizSummaryReply(st, quizReport);
    case 'log': case 'logs':
      return logReply();
    case 'help': case 'menu': case 'hi': case 'hello': case '?':
      return HELP;
    default:
      return null; // ignore anything else so normal "Message yourself" notes aren't answered
  }
}

function eventMessage(ev) {
  const icon = {
    joined: '✅', lobby: '⏳', left: '👋', rejoining: '🔁', error: '⚠️', joining: '🚪', started: '▶️',
    quiz: '📝', quiz_report: '📊',
  }[ev.kind] || 'ℹ️';
  return `${BOT_MARK} ${icon} ${ev.text}`;
}

module.exports = {
  BOT_MARK, STATUS_FILE, QUIZ_REPORT_FILE, QUIZ_HISTORY_FILE, QUIZ_REQUEST, LOG_FILE, SCREENSHOT_REQUEST, SCREENSHOT_FILE,
  isScreenshotCommand, isQuizReportCommand, quizNotifyCommand, parseQuizActionCommand, parse, pkNow,
  readStatus, readQuizReport, readQuizHistory, appAlive, replyFor, eventMessage,
  statusReply, scheduleReply, nextReply, logReply, historyReply, quizSummaryReply, quizReportChunks, HELP,
};
