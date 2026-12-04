# Teams Class Auto-Join

A small Windows app that joins your Microsoft Teams classes for you at class time.

- Reads your class times from the **AIOU / AAGHI LMS** (`lms.aiou.edu.pk`): every course's
  `WORKSHOP01|…|Mon-30-Nov-2026 08:40 PM` link is treated as a class.
- At class time it opens the class link in its own Edge window, picks **Continue on this browser**,
  turns your **camera and microphone off**, clicks **Join now**, waits in the lobby if needed,
  stays until the class ends, then leaves.
- If you get dropped it rejoins (up to 3 times). If the class link isn't open yet it keeps checking.
- You can also add extra weekly classes with a Teams link by hand in `timetable.json`.
- **Everything runs on Pakistan time (PKT, UTC+5)**, whatever time zone the PC or server is set to.
  Class times, the schedule and the log all use PKT.

## Setup (once)

1. Install **Python 3.10+** from <https://www.python.org/downloads/> and tick **Add python.exe to PATH**.
2. Download this folder (Code → Download ZIP) and unzip it somewhere, e.g. `Documents\Teams`.
3. Double-click **`install.bat`**.
4. Double-click **`login.bat`**. A browser window opens with two tabs, the LMS and Teams.
   Sign in to the LMS with your Microsoft account (tick *Stay signed in*), check the Teams tab is signed in,
   then **close the browser window**. This sign-in is saved in the `browser-profile` folder
   and is separate from your normal browser.

## Every day

Double-click **`start.bat`** and leave the window open (you can minimise it). It prints your upcoming
classes, re-reads the LMS every 3 hours, and joins each class 2 minutes before it starts.
If it ever stops it restarts itself after 30 seconds. Everything it does is written to `autojoin.log`
(kept to about 8 MB in total).

## Running 24/7 on a Windows server

1. Do the setup above on the server, including `login.bat`, signed in as the Windows account that will run it.
2. Double-click **`install-autostart.bat`** and pick:
   - **1 – when I log in** (recommended). The browser is visible, which Teams handles best. On a server,
     also turn on automatic sign-in (for example with Microsoft's free *Autologon* tool) so it logs in and
     starts after every reboot. If you connect with Remote Desktop, disconnect instead of signing out.
   - **2 – at server start, nobody logged in**. Runs with the browser hidden. Windows asks for the account's
     password once to save the task. Try a test class with `start.bat --headless` first to check Teams
     accepts the hidden browser on your server.
3. Make sure the server never sleeps: `powercfg /change standby-timeout-ac 0`.
4. Check `autojoin.log` after the first class. If it says *Not signed in to the LMS*, run `login.bat` again.

## WhatsApp bot

Check on the app from your phone, and get a WhatsApp message when it joins, leaves, gets dropped or hits a problem.
Needs [Node.js](https://nodejs.org) 18+ on the PC/server.

1. Double-click **`whatsapp.bat`** (first time it installs itself). A QR code appears in the window
   (also saved as `whatsapp-bot\qr.png`).
2. On your phone: WhatsApp → Settings → **Linked devices** → **Link a device**, and scan it.
3. Open your **"Message yourself"** chat in WhatsApp and send **help**.

| Send | You get |
| --- | --- |
| `status` | Is it in class right now, since when, next class |
| `today` | Today's classes |
| `schedule` | All upcoming classes |
| `next` | The next class and how long until it |
| `history` | Recent joins / leaves / problems |
| `ss` or `screenshot` | A picture of the class window right now |
| `log` | Last lines of `autojoin.log` |

The bot only answers in your own "Message yourself" chat. To control it from another number, put that
number in `whatsapp-bot\config.json`, e.g. `"owners": ["923001234567"]`. Leave `whatsapp.bat` running
next to `start.bat`. WhatsApp's linked-devices feature is used through WhatsApp Web; this is not an
official WhatsApp API.

### Quiz alerts

Every 30 minutes the app checks both courses for quizzes and WhatsApps you once for each of these:

- 📝 a new quiz appears, with when it opens and closes (Pakistan time) and its link,
- 📝 the quiz opens,
- ⏰ it closes within 12 hours and is still open.

It only reads the quiz's information page (dates). It never starts an attempt, reads questions or answers
anything. What it already told you is kept in `quizzes_seen.json`. Turn it off with `"quiz_alerts": false`.

## Keeping it light on a shared server

`start.bat` and `whatsapp.bat` run the app, the bot and their Chrome windows at **below-normal priority**,
so other programs on the server always get the CPU first. With the `low_resource`, `mute_audio` and
`incoming_video_off` settings on (the default), Chrome only draws a small, muted, video-free meeting window.
Chrome is closed between classes. The LMS is checked in a short hidden window every 30 minutes (for quiz alerts;
every 3 hours with `"quiz_alerts": false`).

## Commands

Run these in the folder after `install.bat` (`.venv\Scripts\activate` first):

| Command | What it does |
| --- | --- |
| `python -m teams_autojoin list` | Show the upcoming classes it found |
| `python -m teams_autojoin run` | Wait and join classes automatically (what `start.bat` does) |
| `python -m teams_autojoin join morphology --minutes 5` | Join the current/next matching class now, to test |
| `python -m teams_autojoin login` | Sign in again |

## Settings (`timetable.json`)

`install.bat` creates `timetable.json` from `timetable.example.json`. Without it, the defaults below are used.

| Setting | Default | Meaning |
| --- | --- | --- |
| `use_lms` | `true` | Read classes from the LMS |
| `lms_class_pattern` | `WORKSHOP` | LMS links whose name contains this are classes |
| `lms_class_minutes` | `120` | Class length when the LMS doesn't say when it ends |
| `quiz_alerts` | `true` | WhatsApp you when a quiz appears, opens, and is about to close |
| `quiz_check_minutes` | `30` | How often to check the LMS for quizzes |
| `quiz_remind_hours` | `12` | Send the "closing soon" reminder this many hours before a quiz closes |
| `join_minutes_early` | `2` | Join this many minutes before start |
| `leave_minutes_late` | `0` | Stay this many minutes after the end |
| `browser` | `msedge` | `msedge`, `chrome`, or a full path to a Chromium-based browser |
| `camera_off` / `mic_off` | `true` | Turn camera / microphone off before joining |
| `headless` | `false` | Keep the browser hidden (same as `start.bat --headless`). Not yet tested with a live Teams class |
| `low_resource` | `true` | Lighter Chrome: smaller 1280×720 window, no GPU emulation, fewer background services and processes |
| `mute_audio` | `true` | Don't play the class sound (set `false` if you want to listen in over Remote Desktop) |
| `incoming_video_off` | `true` | After joining, pick Teams' *Turn off incoming video* so other people's video isn't downloaded or drawn |

Extra classes not on the LMS go under `"classes"` with `name`, `days` (`Mon`…`Sun`), `start`, `end` (24-hour, Pakistan time)
and the Teams `link`. The example entry with `PASTE-YOUR-CLASS-LINK-HERE` is ignored.

## Notes

- Teams changes its web page from time to time. If joining stops working, check `autojoin.log` for the
  step it got stuck on; the button names it looks for are at the top of `teams_autojoin/joiner.py`.
- The app only joins and listens. Answering roll calls, quizzes or questions is still up to you.

## Development

```
pip install -r requirements.txt pytest
python -m pytest
```

`tests/test_joiner_fake_teams.py` runs the join flow against fake Teams pages in a real Chromium
(set `TEST_CHROMIUM` to a Chromium executable).
