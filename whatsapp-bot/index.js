// WhatsApp bot for Teams Auto-Join.
// Link it once by scanning the QR code (WhatsApp > Linked devices > Link a device). Then send
// "status", "today", "schedule", "next", "history" or "log" in your "Message yourself" chat
// (or from a number listed in config.json "owners"), and it messages you when classes are joined or left.
'use strict';

const fs = require('fs');
const path = require('path');
const qrcodeTerminal = require('qrcode-terminal');
const QRCode = require('qrcode');
const { Client, LocalAuth, MessageMedia } = require('whatsapp-web.js');
const R = require('./replies');

const DIR = __dirname;
const CONFIG_FILE = path.join(DIR, 'config.json');
const STATE_FILE = path.join(DIR, '.bot-state.json');
const QR_FILE = path.join(DIR, 'qr.png');

function loadJson(file, fallback) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return fallback;
  }
}

const config = Object.assign(
  { owners: [], chrome_path: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', notify: true },
  loadJson(path.join(DIR, 'config.example.json'), {}),
  loadJson(CONFIG_FILE, {}),
);
if (config.quiz_notify === undefined) config.quiz_notify = config.notify !== false;
const ownerNumbers = (config.owners || []).map((n) => String(n).replace(/\D/g, '')).filter(Boolean);
const botState = loadJson(STATE_FILE, {});

function saveConfig() {
  try {
    fs.writeFileSync(CONFIG_FILE, JSON.stringify(config, null, 2));
  } catch (e) {
    log('Could not save config.json:', e.message);
  }
}

const LOG_FILE = path.join(DIR, 'bot.log');

function log(...args) {
  const t = R.pkNow().toISOString().replace('T', ' ').slice(0, 19);
  console.log(`${t} PKT `, ...args);
  try {
    fs.appendFileSync(LOG_FILE, `${t}  ${args.join(' ')}\n`);
    if (fs.statSync(LOG_FILE).size > 1_000_000) fs.renameSync(LOG_FILE, LOG_FILE + '.old');
  } catch { /* logging must never crash the bot */ }
}

function saveState() {
  try {
    fs.writeFileSync(STATE_FILE, JSON.stringify(botState));
  } catch { /* not critical */ }
}

const puppeteer = {
  headless: true,
  args: [
    '--no-sandbox', '--disable-gpu', '--disable-software-rasterizer', '--disable-extensions',
    '--disable-background-networking', '--disable-component-update', '--disable-sync', '--no-first-run',
    '--mute-audio', '--renderer-process-limit=2', '--disable-site-isolation-trials',
    '--disable-features=IsolateOrigins,site-per-process,Translate,MediaRouter,OptimizationHints',
    '--js-flags=--max-old-space-size=256',
  ],
};
if (config.chrome_path && fs.existsSync(config.chrome_path)) puppeteer.executablePath = config.chrome_path;

const client = new Client({
  authStrategy: new LocalAuth({ dataPath: path.join(DIR, '.wwebjs_auth') }),
  puppeteer,
});

// Clear the window and print the QR in the middle, with space above it, so it's easy to scan.
function showQr(qr) {
  qrcodeTerminal.generate(qr, { small: true }, (art) => {
    const cols = process.stdout.columns || 80;
    const rows = process.stdout.rows || 40;
    const lines = art.replace(/\s+$/, '').split('\n');
    const width = Math.max(...lines.map((l) => l.length));
    const pad = ' '.repeat(Math.max(0, Math.floor((cols - width) / 2)));
    const title = 'Scan with WhatsApp: Settings > Linked devices > Link a device';
    const top = Math.max(2, Math.floor((rows - lines.length - 4) / 2));
    console.clear();
    process.stdout.write('\n'.repeat(top));
    console.log(' '.repeat(Math.max(0, Math.floor((cols - title.length) / 2))) + title + '\n');
    for (const l of lines) console.log(pad + l);
    console.log('\n' + ' '.repeat(Math.max(0, Math.floor((cols - 40) / 2))) + 'The code changes every ~20 seconds.\n');
  });
}

client.on('qr', async (qr) => {
  showQr(qr);
  try {
    await QRCode.toFile(QR_FILE, qr, { width: 400, margin: 2 });
    // qr.png holds the same code, for scanning from an image viewer
  } catch (e) {
    log('Could not save qr.png:', e.message);
  }
});

client.on('authenticated', () => log('WhatsApp linked.'));
client.on('auth_failure', (m) => log('WhatsApp sign-in failed:', m, '- delete the .wwebjs_auth folder and scan again.'));

let me = null; // our own WhatsApp id, e.g. 923001234567@c.us

client.on('loading_screen', (pct, m) => log(`Loading WhatsApp ${pct}% ${m || ''}`));
client.on('change_state', (st) => log('WhatsApp state:', st));

client.on('ready', async () => {
  me = client.info.wid._serialized;
  try { fs.unlinkSync(QR_FILE); } catch { /* already gone */ }
  log(`Ready as +${client.info.wid.user}. Send "help" in your "Message yourself" chat.`);
  // Don't replay old events on first start.
  if (botState.lastEventId === undefined) {
    const st = R.readStatus();
    botState.lastEventId = st && st.events && st.events.length ? st.events[st.events.length - 1].id : 0;
    saveState();
  }
  await sendToOwners(`${R.BOT_MARK} Bot connected. Send *help* to see what I can do.`);
  setInterval(checkForNews, 15000);
});

client.on('disconnected', (reason) => {
  log('Disconnected from WhatsApp:', reason, '- restarting.');
  process.exit(1); // whatsapp.bat starts it again
});

async function isOwnerMessage(msg) {
  if (msg.fromMe) {
    // Only commands typed in "Message yourself", never in chats with other people.
    if (msg.to === me || msg.to === msg.from) return true;
    try {
      const chat = await msg.getChat();
      if (chat.isGroup) return false;
      if (chat.id.user === client.info.wid.user) return true;
      const contact = await chat.getContact(); // newer WhatsApp ids the self chat by a private "lid"
      return !!contact.isMe;
    } catch (e) {
      log('Could not check chat:', e.message);
      return false;
    }
  }
  if (!ownerNumbers.length) return false;
  return ownerNumbers.includes(await senderNumber(msg));
}

// Phone number (digits only) of whoever sent a message. Newer WhatsApp often hides it behind a
// private "lid" id, so try several ways to recover it.
async function senderNumber(msg) {
  const id = msg.author || msg.from || '';
  if (id.endsWith('@c.us')) return id.split('@')[0];
  try {
    if (typeof client.getContactLidAndPhone === 'function') {
      const [info] = await client.getContactLidAndPhone([id]);
      if (info && info.pn) return String(info.pn).split('@')[0].replace(/\D/g, '');
    }
  } catch { /* fall through */ }
  try {
    const contact = await msg.getContact();
    if (contact.number) return String(contact.number).replace(/\D/g, '');
    if (contact.id && contact.id.server === 'c.us') return contact.id.user;
  } catch { /* fall through */ }
  return '';
}

client.on('message_create', async (msg) => {
  try {
    const body = msg.body || '';
    if (!body || body.startsWith(R.BOT_MARK)) return; // ignore our own replies
    if ((msg.from || '').endsWith('@g.us') || (msg.to || '').endsWith('@g.us')) return; // never answer in groups
    const wantsShot = R.isScreenshotCommand(body);
    const wantsQuizReport = R.isQuizReportCommand(body);
    const notifyCmd = R.quizNotifyCommand(body);
    const quizAction = R.parseQuizActionCommand(body, R.readStatus());
    const reply = wantsShot
      ? 'screenshot'
      : wantsQuizReport
        ? 'quiz_report'
        : notifyCmd
          ? `notify:${notifyCmd}`
          : quizAction
            ? 'quiz_action'
            : R.replyFor(body);
    if (!reply) return;
    if (!(await isOwnerMessage(msg))) {
      if (!msg.fromMe) log(`Ignored "${body.trim().slice(0, 20)}" from ${msg.from} (number ${await senderNumber(msg) || 'unknown'} is not in owners)`);
      return;
    }
    log(`Command "${body.trim().slice(0, 30)}"`);
    const chat = await msg.getChat();
    if (wantsShot) {
      await sendScreenshot(chat);
    } else if (wantsQuizReport) {
      for (const chunk of R.quizReportChunks()) await chat.sendMessage(chunk);
    } else if (notifyCmd) {
      if (notifyCmd === 'on') { config.quiz_notify = true; saveConfig(); }
      if (notifyCmd === 'off') { config.quiz_notify = false; saveConfig(); }
      await chat.sendMessage(`${R.BOT_MARK} Quiz WhatsApp notifications are *${config.quiz_notify ? 'enabled' : 'disabled'}* (global notify: ${config.notify ? 'on' : 'off'}).`);
    } else if (quizAction) {
      await queueQuizAction(chat, quizAction);
    } else {
      await chat.sendMessage(reply);
    }
  } catch (e) {
    log('Error answering a message:', e.message);
  }
});

// Queue an automated quiz solve/submit/reattempt request for the Python app to run when idle.
async function queueQuizAction(chat, action) {
  const st = R.readStatus();
  if (!st || !R.appAlive(st)) {
    await chat.sendMessage(`${R.BOT_MARK} The auto-join app isn't running. Start start.bat first.`);
    return;
  }
  let target = action.target;
  let label = action.label || target;
  if (/^\d{1,2}$/.test(target) && (st.quizzes || []).length) {
    const idx = parseInt(target, 10) - 1;
    if (idx >= 0 && idx < st.quizzes.length) {
      const q = st.quizzes[idx];
      target = q.quiz_id || q.url;
      label = `${idx + 1}. ${q.course || 'Quiz'} (${q.title || 'QUIZ'})`;
    }
  }
  if (!target) {
    const latest = R.readQuizReport() || st.last_quiz_report;
    if (latest && latest.quiz && (latest.quiz.course || latest.quiz.url)) {
      target = latest.quiz.url || latest.quiz.course;
      label = latest.quiz.course || target;
    } else if ((st.quizzes || []).length) {
      const lti = st.quizzes.find((q) => q.source_type === 'lti_quiz') || st.quizzes[0];
      target = lti.url || lti.course;
      label = lti.course || target;
    }
  }
  if (!target) {
    await chat.sendMessage(`${R.BOT_MARK} No quiz found to solve. Send *quiz* to list available quizzes.`);
    return;
  }
  fs.writeFileSync(R.QUIZ_REQUEST, JSON.stringify({ target, reattempt: !!action.reattempt, auto_submit: true }));
  const verb = action.reattempt ? 're-attempt & auto-submit' : 'solve & auto-submit';
  await chat.sendMessage(`${R.BOT_MARK} 🚀 Queued quiz *${verb}* for *${label}*. I'll send the answers and final score once submitted.`);
}

// Ask the auto-join app for a picture of its class window, then send it.
async function sendScreenshot(chat) {
  const st = R.readStatus();
  if (!st || !R.appAlive(st)) {
    await chat.sendMessage(`${R.BOT_MARK} The auto-join app isn't running, so there's no class window to capture.`);
    return;
  }
  if (!['in_meeting', 'lobby', 'joining'].includes(st.state)) {
    await chat.sendMessage(`${R.BOT_MARK} Not in a class right now, so there's nothing to capture.\n` + R.replyFor('next', st).replace(R.BOT_MARK + ' ', ''));
    return;
  }
  const asked = Date.now();
  try { fs.unlinkSync(R.SCREENSHOT_FILE); } catch { /* none yet */ }
  fs.writeFileSync(R.SCREENSHOT_REQUEST, String(asked));
  for (let i = 0; i < 25; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    if (fs.existsSync(R.SCREENSHOT_FILE)) {
      await new Promise((r) => setTimeout(r, 300)); // let the file finish writing
      const media = MessageMedia.fromFilePath(R.SCREENSHOT_FILE);
      const now = R.pkNow();
      const hh = now.getUTCHours();
      const t = `${((hh + 11) % 12) + 1}:${String(now.getUTCMinutes()).padStart(2, '0')} ${hh < 12 ? 'AM' : 'PM'}`;
      await chat.sendMessage(media, { caption: `${R.BOT_MARK} ${st.class || 'Class'} at ${t} PKT` });
      return;
    }
  }
  try { fs.unlinkSync(R.SCREENSHOT_REQUEST); } catch { /* app may have taken it */ }
  await chat.sendMessage(`${R.BOT_MARK} The app didn't send a screenshot in time (it may be busy joining). Try again in a minute.`);
}

async function sendToOwners(text) {
  const targets = [me, ...ownerNumbers.map((n) => `${n}@c.us`)].filter(Boolean);
  for (const t of [...new Set(targets)]) {
    try {
      await client.sendMessage(t, text);
    } catch (e) {
      log(`Could not message ${t}:`, e.message);
    }
  }
}

async function checkForNews() {
  const st = R.readStatus();
  if (!st) return;
  // New events from the auto-join app (joined, left, dropped, errors, ...)
  const events = st.events || [];
  const maxId = events.length ? events[events.length - 1].id : 0;
  if (maxId < (botState.lastEventId || 0)) botState.lastEventId = maxId; // status.json was reset
  const fresh = events.filter((e) => e.id > (botState.lastEventId || 0));
  for (const ev of fresh) {
    const isQuizEvent = ev.kind === 'quiz' || ev.kind === 'quiz_report';
    const shouldNotify = isQuizEvent ? (config.notify && config.quiz_notify) : !!config.notify;
    if (shouldNotify) {
      await sendToOwners(R.eventMessage(ev));
      if (ev.kind === 'quiz_report') {
        const report = R.readQuizReport();
        if (report && report.report_id !== botState.lastQuizReportId) {
          for (const chunk of R.quizReportChunks(report)) await sendToOwners(chunk);
          botState.lastQuizReportId = report.report_id;
        }
      }
    }
    botState.lastEventId = ev.id;
    saveState();
  }
  // Tell the user if the app stops (or comes back).
  const alive = R.appAlive(st);
  if (botState.alive === undefined) botState.alive = alive;
  if (alive !== botState.alive) {
    botState.alive = alive;
    saveState();
    if (config.notify) {
      await sendToOwners(alive
        ? `${R.BOT_MARK} ▶️ The auto-join app is running again.`
        : `${R.BOT_MARK} ⚠️ The auto-join app has stopped responding. Check start.bat on the server.`);
    }
  }
}

log('Starting WhatsApp bot...');
client.initialize().catch((e) => {
  log('Could not start WhatsApp:', e.message);
  process.exit(1);
});
