// Builds the bot's WhatsApp replies from status.json and autojoin.log. No WhatsApp code here so it can be tested.
'use strict';

const fs = require('fs');
const path = require('path');

const APP_DIR = path.resolve(__dirname, '..');
const STATUS_FILE = path.join(APP_DIR, 'status.json');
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

const HELP = `${BOT_MARK} *Teams Auto-Join bot*
Send one of these:
• *status*: is it in class right now?
• *today*: today's classes
• *schedule*: all upcoming classes
• *next*: the next class
• *history*: recent joins and leaves
• *ss* or *screenshot*: picture of the class right now
• *log*: last lines of the app's log
• *help*: this list
I also message you when I join, leave, get dropped, or hit a problem.`;

function isScreenshotCommand(text) {
  const cmd = (text || '').trim().toLowerCase().replace(/^[\/!.]/, '');
  return ['ss', 'screenshot', 'screen shot', 'screen', 'pic', 'snap'].includes(cmd);
}

function replyFor(text, st = readStatus(), now = pkNow()) {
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
    case 'log': case 'logs':
      return logReply();
    case 'help': case 'menu': case 'hi': case 'hello': case '?':
      return HELP;
    default:
      return null; // ignore anything else so normal "Message yourself" notes aren't answered
  }
}

function eventMessage(ev) {
  if (ev.kind === 'quiz') return `${BOT_MARK} ${ev.text}`; // quiz alerts carry their own icon
  const icon = { joined: '✅', lobby: '⏳', left: '👋', rejoining: '🔁', error: '⚠️', joining: '🚪', started: '▶️' }[ev.kind] || 'ℹ️';
  return `${BOT_MARK} ${icon} ${ev.text}`;
}

module.exports = {
  BOT_MARK, STATUS_FILE, LOG_FILE, SCREENSHOT_REQUEST, SCREENSHOT_FILE, isScreenshotCommand, parse, pkNow, readStatus, appAlive, replyFor, eventMessage,
  statusReply, scheduleReply, nextReply, logReply, historyReply, HELP,
};
