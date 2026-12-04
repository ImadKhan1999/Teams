"""Detect and extract quiz metadata, questions, and choices from LMS, quiz portals, Teams, and HTML."""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from typing import Any

log = logging.getLogger("teams_autojoin")

TRUE_FALSE_PAIRS = (
    {"true", "false"},
    {"t", "f"},
    {"yes", "no"},
    {"correct", "incorrect"},
    {"right", "wrong"},
)


@dataclass
class QuizOption:
    label: str
    text: str
    value: str = ""
    input_type: str = "radio"


@dataclass
class QuizQuestion:
    question_id: str
    number: int
    prompt: str
    question_type: str  # multiple_choice | multi_select | true_false | short_answer | numerical | dropdown
    options: list[QuizOption] = field(default_factory=list)
    selected: str | None = None
    context: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data


@dataclass
class QuizInfo:
    quiz_id: str
    title: str
    course: str
    url: str
    source_type: str  # moodle_quiz | lti_quiz | teams_form | html | active_page
    status: str = "available"  # available | in_progress | completed | closed | unknown
    open_time: str = ""
    close_time: str = ""
    duration: str = ""
    attempts_info: str = ""
    solved: bool = False
    score_display: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _strip_option_prefix(text: str) -> tuple[str, str]:
    """Split an optional 'a.' / 'A)' prefix from option text."""
    cleaned = _clean_text(text)
    m = re.match(r"^([A-Za-z0-9]{1,2})[.)]\s+(.+)$", cleaned)
    if m:
        return m.group(1).upper(), _clean_text(m.group(2))
    return "", cleaned


def classify_question_type(prompt: str, options: list[QuizOption], raw_type: str = "") -> str:
    """Determine normalized question format from raw metadata, inputs, and choices."""
    rt = (raw_type or "").lower().strip()
    if rt in ("truefalse", "true_false", "boolean"):
        return "true_false"
    if rt in ("numerical", "numeric"):
        return "numerical"
    if rt in ("shortanswer", "short_answer", "essay"):
        return "short_answer"
    if rt in ("match", "matching", "dropdown", "select"):
        return "dropdown"

    if not options:
        if any(tok in (prompt or "").lower() for tok in ("calculate", "how many", "value of", "number of", "sum", "percentage")):
            return "numerical"
        return "short_answer"

    input_types = {o.input_type.lower() for o in options if o.input_type}
    if "select" in input_types:
        return "dropdown"
    if "checkbox" in input_types:
        return "multi_select"
    if "text" in input_types or "number" in input_types:
        return "numerical" if "number" in input_types else "short_answer"

    norm_opts = {_clean_text(o.text).lower().rstrip(".") for o in options}
    if len(norm_opts) == 2 and any(norm_opts == pair for pair in TRUE_FALSE_PAIRS):
        return "true_false"

    if len(options) > 1 and any(
        phrase in (prompt or "").lower()
        for phrase in ("select all", "choose all", "all that apply", "multiple correct")
    ):
        return "multi_select"

    return "multiple_choice"


class _DOMNode:
    """Minimal HTML tree node built on Python stdlib HTMLParser (no external bs4 dependency)."""

    def __init__(self, tag: str, attrs: dict[str, str] | None = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[_DOMNode | str] = []

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def text(self) -> str:
        parts: list[str] = []
        for ch in self.children:
            if isinstance(ch, str):
                parts.append(ch)
            elif ch.tag not in ("script", "style", "noscript"):
                parts.append(ch.text())
        return _clean_text(" ".join(parts))

    def multiline_text(self) -> str:
        block_tags = {"p", "div", "li", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
        parts: list[str] = []
        for ch in self.children:
            if isinstance(ch, str):
                parts.append(ch)
            elif ch.tag not in ("script", "style", "noscript"):
                inner = "\n" if ch.tag == "br" else ch.multiline_text()
                parts.append(f"\n{inner}\n" if ch.tag in block_tags else inner)
        return "".join(parts)

    def find_all(self, predicate) -> list[_DOMNode]:
        out: list[_DOMNode] = []
        for ch in self.children:
            if isinstance(ch, _DOMNode):
                if predicate(ch):
                    out.append(ch)
                out.extend(ch.find_all(predicate))
        return out

    def find_first(self, predicate) -> _DOMNode | None:
        for ch in self.children:
            if isinstance(ch, _DOMNode):
                if predicate(ch):
                    return ch
                hit = ch.find_first(predicate)
                if hit:
                    return hit
        return None


class _TreeBuilder(HTMLParser):
    VOID_TAGS = {"input", "br", "hr", "img", "meta", "link"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _DOMNode("root")
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        node = _DOMNode(tag.lower(), attr_map)
        self.stack[-1].children.append(node)
        if tag.lower() not in self.VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag: str):
        t = tag.lower()
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == t:
                del self.stack[idx:]
                break

    def handle_data(self, data: str):
        if data:
            self.stack[-1].children.append(data)


def _parse_html_tree(html: str) -> _DOMNode:
    parser = _TreeBuilder()
    parser.feed(html or "")
    parser.close()
    return parser.root


def _extract_moodle_blocks(root: _DOMNode) -> list[QuizQuestion]:
    """Extract Moodle `.que` blocks or standalone `.qtext` + `.answer` containers."""
    que_nodes = root.find_all(lambda n: "que" in n.classes)
    if not que_nodes and root.find_first(lambda n: "qtext" in n.classes):
        que_nodes = [root]

    questions: list[QuizQuestion] = []
    for idx, qnode in enumerate(que_nodes, start=1):
        qtext_node = qnode.find_first(lambda n: "qtext" in n.classes)
        prompt = qtext_node.text() if qtext_node else ""
        if not prompt:
            continue

        qno_node = qnode.find_first(lambda n: "qno" in n.classes)
        num_match = re.search(r"\d+", qno_node.text()) if qno_node else None
        number = int(num_match.group(0)) if num_match else idx
        qid = qnode.attrs.get("id") or f"q{number}"

        raw_type = ""
        for cls in qnode.classes:
            if cls in ("multichoice", "truefalse", "shortanswer", "numerical", "match", "essay"):
                raw_type = cls
                break

        options: list[QuizOption] = []
        answer_box = qnode.find_first(lambda n: "answer" in n.classes) or qnode

        # Radio / checkbox choices inside `.answer > div` or `label`
        inputs = answer_box.find_all(
            lambda n: n.tag == "input" and n.attrs.get("type", "").lower() in ("radio", "checkbox", "text", "number")
        )
        selects = answer_box.find_all(lambda n: n.tag == "select")

        if selects:
            for sel in selects:
                for opt in sel.find_all(lambda n: n.tag == "option"):
                    val = opt.attrs.get("value", "")
                    txt = opt.text()
                    if txt and val not in ("", "0", "-1") and "choose" not in txt.lower():
                        options.append(QuizOption(label=str(len(options) + 1), text=txt, value=val, input_type="select"))
        elif inputs:
            text_inputs = [i for i in inputs if i.attrs.get("type", "").lower() in ("text", "number")]
            choice_inputs = [i for i in inputs if i.attrs.get("type", "").lower() in ("radio", "checkbox")]

            if choice_inputs:
                # Find enclosing option rows (e.g. `.answer > div`)
                rows = answer_box.find_all(
                    lambda n: n.tag in ("div", "label", "li")
                    and n.find_first(lambda c: c.tag == "input" and c.attrs.get("type", "").lower() in ("radio", "checkbox")) is not None
                )
                # Keep leaf-most rows that contain exactly one choice input
                leaf_rows = [
                    r for r in rows
                    if len(r.find_all(lambda c: c.tag == "input" and c.attrs.get("type", "").lower() in ("radio", "checkbox"))) == 1
                ]
                seen_texts: set[str] = set()
                for row in leaf_rows:
                    inp = row.find_first(lambda c: c.tag == "input")
                    if not inp:
                        continue
                    val = inp.attrs.get("value", "")
                    if val == "-1":
                        continue  # Moodle's "Clear my choice" hidden/reset option
                    lbl_node = row.find_first(lambda c: "flex-fill" in c.classes or c.attrs.get("data-region") == "answer-label")
                    raw_txt = lbl_node.text() if lbl_node else row.text()
                    ans_num_node = row.find_first(lambda c: "answernumber" in c.classes)
                    prefix = ans_num_node.text().rstrip(". )").upper() if ans_num_node else ""
                    parsed_prefix, clean_opt = _strip_option_prefix(raw_txt)
                    label = prefix or parsed_prefix or chr(65 + len(options))
                    if not clean_opt or clean_opt.lower() == "clear my choice":
                        continue
                    if clean_opt not in seen_texts:
                        seen_texts.add(clean_opt)
                        options.append(
                            QuizOption(
                                label=label,
                                text=clean_opt,
                                value=val,
                                input_type=inp.attrs.get("type", "radio").lower(),
                            )
                        )
            elif text_inputs:
                itype = text_inputs[0].attrs.get("type", "text").lower()
                raw_type = "numerical" if itype == "number" else (raw_type or "short_answer")

        qtype = classify_question_type(prompt, options, raw_type)
        questions.append(
            QuizQuestion(
                question_id=qid,
                number=number,
                prompt=prompt,
                question_type=qtype,
                options=options,
            )
        )
    return questions


def _extract_accessible_blocks(root: _DOMNode) -> list[QuizQuestion]:
    """Extract Microsoft Forms, Teams polls, and generic fieldset/radiogroup quiz blocks."""
    containers = root.find_all(
        lambda n: n.attrs.get("data-automation-id") == "questionItem"
        or n.attrs.get("role") in ("radiogroup", "group")
        or n.tag == "fieldset"
        or "quiz-question" in n.classes
    )
    # Avoid nested duplicate containers
    filtered: list[_DOMNode] = []
    for c in containers:
        if any(other is not c and c in other.find_all(lambda _: True) for other in containers):
            continue
        filtered.append(c)

    questions: list[QuizQuestion] = []
    for idx, block in enumerate(filtered, start=1):
        prompt_node = block.find_first(
            lambda n: n.tag in ("legend", "h1", "h2", "h3", "h4", "p")
            or n.attrs.get("data-automation-id") == "questionTitle"
            or "question-text" in n.classes
            or "prompt" in n.classes
        )
        prompt = prompt_node.text() if prompt_node else ""
        if not prompt:
            aria = block.attrs.get("aria-label", "")
            prompt = _clean_text(aria)
        if not prompt:
            continue

        options: list[QuizOption] = []
        choice_rows = block.find_all(
            lambda n: (
                (n.tag == "label" and n.find_first(lambda c: c.tag == "input") is not None)
                or n.attrs.get("role") in ("radio", "checkbox")
            )
        )
        seen: set[str] = set()
        for row in choice_rows:
            inp = row if row.tag == "input" else row.find_first(lambda c: c.tag == "input")
            itype = (
                inp.attrs.get("type", "radio").lower()
                if inp
                else ("checkbox" if row.attrs.get("role") == "checkbox" else "radio")
            )
            txt = row.text() or _clean_text(row.attrs.get("aria-label", ""))
            parsed_prefix, clean_opt = _strip_option_prefix(txt)
            if not clean_opt or clean_opt in seen:
                continue
            seen.add(clean_opt)
            options.append(
                QuizOption(
                    label=parsed_prefix or chr(65 + len(options)),
                    text=clean_opt,
                    value=inp.attrs.get("value", "") if inp else "",
                    input_type=itype,
                )
            )

        has_text_input = block.find_first(
            lambda n: n.tag == "input" and n.attrs.get("type", "").lower() in ("text", "number")
        ) is not None or block.find_first(lambda n: n.tag == "textarea") is not None
        if not options and not has_text_input:
            continue

        qtype = classify_question_type(prompt, options)
        questions.append(
            QuizQuestion(
                question_id=block.attrs.get("id") or f"q{idx}",
                number=idx,
                prompt=prompt,
                question_type=qtype,
                options=options,
            )
        )
    return questions


def extract_questions_from_text(text: str) -> list[QuizQuestion]:
    """Fallback extractor for plain-text quizzes (e.g. numbered questions with A/B/C/D options)."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    questions: list[QuizQuestion] = []
    cur_prompt = ""
    cur_num = 0
    cur_opts: list[QuizOption] = []

    def _flush():
        nonlocal cur_prompt, cur_num, cur_opts
        if cur_prompt and (cur_opts or cur_prompt.endswith("?")):
            questions.append(
                QuizQuestion(
                    question_id=f"q{cur_num or len(questions) + 1}",
                    number=cur_num or (len(questions) + 1),
                    prompt=cur_prompt,
                    question_type=classify_question_type(cur_prompt, cur_opts),
                    options=cur_opts,
                )
            )
        cur_prompt = ""
        cur_num = 0
        cur_opts = []

    q_pat = re.compile(r"^(?:Q(?:uestion)?\s*)?(\d+)[.):]\s+(.+)$", re.I)
    opt_pat = re.compile(r"^([A-Ha-h])[.)\]:]\s+(.+)$")

    for line in lines:
        qm = q_pat.match(line)
        if qm:
            _flush()
            cur_num = int(qm.group(1))
            cur_prompt = _clean_text(qm.group(2))
            continue
        om = opt_pat.match(line)
        if om and cur_prompt:
            cur_opts.append(QuizOption(label=om.group(1).upper(), text=_clean_text(om.group(2))))
            continue
        if cur_prompt and not cur_opts:
            cur_prompt = _clean_text(f"{cur_prompt} {line}")
    _flush()
    return questions


def extract_questions_from_html(html: str) -> list[QuizQuestion]:
    """Extract quiz questions from Moodle, quiz.aiou.edu.pk, Forms, or generic HTML."""
    root = _parse_html_tree(html)
    moodle = _extract_moodle_blocks(root)
    if moodle:
        return moodle
    accessible = _extract_accessible_blocks(root)
    if accessible:
        return accessible
    return extract_questions_from_text(root.multiline_text())


# Extracts the active question card from quiz.aiou.edu.pk React SPA ("Question X of Y", h1, option divs).
AIOU_PORTAL_CARD_JS = """
() => {
  const bodyText = (document.body && document.body.innerText) || '';
  const m = bodyText.match(/Question\\s+(\\d+)\\s+of\\s+(\\d+)/i);
  if (!m) return null;
  const current = parseInt(m[1], 10);
  const total = parseInt(m[2], 10);
  const h1 = document.querySelector('h1');
  const prompt = h1 ? h1.innerText.trim() : '';
  if (!prompt) return null;

  const opts = [];
  const optionBox = document.querySelector('div.space-y-3');
  if (optionBox) {
    for (const card of optionBox.children) {
      const spans = [...card.querySelectorAll('span')].map(s => (s.innerText || '').trim()).filter(Boolean);
      if (spans.length >= 2) {
        opts.push({ label: spans[0].toUpperCase(), text: spans.slice(1).join(' ').trim() });
      } else if (spans.length === 1) {
        opts.push({ label: String.fromCharCode(65 + opts.length), text: spans[0] });
      }
    }
  }
  return { current, total, prompt, options: opts, url: location.href, title: document.title || '' };
}
"""

REVIEW_SCORE_JS = """
() => {
  const text = (document.body && document.body.innerText) || '';
  const url = location.href;
  const rows = [];
  let gradeHeader = '';
  for (const table of document.querySelectorAll('table')) {
    const headers = [...table.querySelectorAll('thead th, tr th')].map(th => (th.innerText || '').trim());
    for (const h of headers) {
      if (/grade|marks|score/i.test(h)) gradeHeader = h;
    }
    for (const tr of table.querySelectorAll('tbody tr')) {
      const cells = [...tr.querySelectorAll('td')].map(td => (td.innerText || '').replace(/\\s+/g, ' ').trim());
      if (cells.length >= 2) rows.push(cells);
    }
  }
  const reBtn = [...document.querySelectorAll('button, a, input[type="submit"]')]
    .map(e => (e.innerText || e.value || '').trim())
    .find(t => /re-?attempt|attempt quiz again|start attempt/i.test(t)) || '';
  return { url, text: text.slice(0, 5000), gradeHeader, rows, reattemptButton: reBtn };
}
"""


# Runs inside a Playwright Page (main frame or child frames) to collect quiz metadata and DOM questions.
PAGE_QUIZ_PROBE_JS = """
() => {
  const title = document.title || '';
  const url = location.href;
  const path = location.pathname || '';
  const bodyText = (document.body && document.body.innerText) || '';

  // Never misclassify Moodle landing/course/dashboard pages as active quiz attempts.
  const isMoodleLanding = /\\/mod\\/(quiz|lti)\\/view\\.php/i.test(path) || /\\/course\\/view\\.php/i.test(path) || /\\/my\\//i.test(path);
  const isAiouPortalLanding = location.hostname.includes('quiz.aiou.edu.pk') && /\\/mod\\/quiz\\/view\\//i.test(path);
  if (isMoodleLanding || isAiouPortalLanding) {
    return { kind: 'none', url, title, html: '', text: bodyText.slice(0, 2000) };
  }

  // 0. quiz.aiou.edu.pk React SPA question card ("Question X of Y").
  if (location.hostname.includes('quiz.aiou.edu.pk') && /Question\\s+\\d+\\s+of\\s+\\d+/i.test(bodyText)) {
    const h1 = document.querySelector('h1');
    const optionBox = document.querySelector('div.space-y-3');
    if (h1 && optionBox) {
      const m = bodyText.match(/Question\\s+(\\d+)\\s+of\\s+(\\d+)/i);
      const opts = [...optionBox.children].map((card, idx) => {
        const spans = [...card.querySelectorAll('span')].map(s => (s.innerText || '').trim()).filter(Boolean);
        return {
          label: spans.length >= 2 ? spans[0].toUpperCase() : String.fromCharCode(65 + idx),
          text: spans.length >= 2 ? spans.slice(1).join(' ').trim() : (spans[0] || '').trim(),
        };
      }).filter(o => o.text);
      if (opts.length) {
        return {
          kind: 'aiou_card',
          url,
          title,
          current: m ? parseInt(m[1], 10) : 1,
          total: m ? parseInt(m[2], 10) : 1,
          prompt: h1.innerText.trim(),
          options: opts,
          text: bodyText.slice(0, 4000),
        };
      }
    }
  }

  // 1. Collect Moodle `.que` blocks or quiz.aiou.edu.pk `.qtext` blocks directly if present.
  const moodleQues = [...document.querySelectorAll('.que')].map(q => q.outerHTML);
  if (moodleQues.length) {
    return { kind: 'moodle_html', url, title, html: moodleQues.join('\\n'), text: bodyText.slice(0, 4000) };
  }

  // 2. quiz.aiou.edu.pk React SPA attempt view or Moodle embedded HTML fragment.
  if (document.querySelector('.qtext') && document.querySelector('.answer')) {
    const main = document.querySelector('#region-main, main, #root') || document.body;
    return { kind: 'moodle_html', url, title, html: main.innerHTML, text: bodyText.slice(0, 4000) };
  }

  // 3. Microsoft Forms / Teams polls / generic accessible quiz forms (visible items only).
  const isVisible = (el) => {
    if (!el || el.closest('[aria-hidden="true"], [hidden], nav, header, footer, .drawer')) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden' && el.getClientRects().length > 0;
  };
  const formItems = [...document.querySelectorAll('[data-automation-id="questionItem"], [role="radiogroup"], fieldset')]
    .filter(el => isVisible(el) && el.querySelector('input, [role="radio"], [role="checkbox"], textarea, select'));
  if (formItems.length) {
    return {
      kind: 'accessible_html',
      url,
      title,
      html: formItems.map(el => el.outerHTML).join('\\n'),
      text: bodyText.slice(0, 4000),
    };
  }

  // 4. quiz.aiou.edu.pk React SPA rendered cards (visible radios/checkboxes without `.qtext`).
  const visibleRadios = [...document.querySelectorAll('input[type="radio"], input[type="checkbox"]')].filter(isVisible);
  if (visibleRadios.length >= 2) {
    const main = document.querySelector('#region-main, main, #root') || document.body;
    return { kind: 'generic_html', url, title, html: main.innerHTML, text: bodyText.slice(0, 4000) };
  }

  return { kind: 'none', url, title, html: '', text: bodyText.slice(0, 2000) };
}
"""


def parse_quiz_landing_text(text: str, url: str, course_name: str, default_title: str = "QUIZ") -> QuizInfo:
    """Parse read-only landing page metadata for Moodle mod/quiz and quiz.aiou.edu.pk."""
    clean = text or ""
    course_match = re.search(r"Course Title:\s*(.+)", clean)
    course = _clean_text(course_match.group(1)) if course_match else course_name
    if "|" in course:
        course = course.split("|")[-1].strip().title() or course

    open_m = re.search(r"Quiz Open Time:\s*\n*(.+)", clean)
    close_m = re.search(r"Quiz Close Time:\s*\n*(.+)", clean)
    dur_m = re.search(r"(?:Duration|Time limit):\s*\n*(.+)", clean, re.I)
    att_m = re.search(r"(?:Total attempts|Attempts allowed):\s*\n*(.+)", clean, re.I)

    status = "available"
    low = clean.lower()
    if "continue attempt" in low or "continue your attempt" in low or "in progress" in low:
        status = "in_progress"
    elif "no more attempts" in low or "quiz closed" in low or "quiz not started" in low:
        status = "closed"
    elif "finished" in low and "start attempt" not in low and "attempt quiz" not in low:
        status = "completed"

    id_m = re.search(r"(?:id=|/view/)(\d+)", url)
    quiz_id = id_m.group(1) if id_m else url
    source_type = "lti_quiz" if "quiz.aiou.edu.pk" in url or "/mod/lti/" in url else "moodle_quiz"

    return QuizInfo(
        quiz_id=f"{source_type}:{quiz_id}",
        title=default_title,
        course=course,
        url=url,
        source_type=source_type,
        status=status,
        open_time=_clean_text(open_m.group(1)) if open_m else "",
        close_time=_clean_text(close_m.group(1)) if close_m else "",
        duration=_clean_text(dur_m.group(1)) if dur_m else "",
        attempts_info=_clean_text(att_m.group(1)) if att_m else "",
    )


def extract_quiz_from_page(page, course_hint: str = "", title_hint: str = "") -> tuple[QuizInfo | None, list[QuizQuestion]]:
    """Inspect a Playwright Page (and its frames) to extract active quiz questions without mutating state."""
    frames = [page.main_frame, *[f for f in page.frames if f != page.main_frame]]
    for frame in frames:
        try:
            probe = frame.evaluate(PAGE_QUIZ_PROBE_JS)
        except Exception:  # noqa: BLE001 - cross-origin or navigating frame
            continue
        if not probe or probe.get("kind") == "none":
            continue
        if probe.get("kind") == "aiou_card":
            opts = [QuizOption(label=o["label"], text=o["text"]) for o in (probe.get("options") or [])]
            num = int(probe.get("current") or 1)
            questions = [
                QuizQuestion(
                    question_id=f"q{num}",
                    number=num,
                    prompt=_clean_text(probe.get("prompt", "")),
                    question_type=classify_question_type(probe.get("prompt", ""), opts),
                    options=opts,
                )
            ]
        else:
            questions = extract_questions_from_html(probe.get("html", ""))
        if not questions:
            continue
        url = probe.get("url") or page.url
        info = parse_quiz_landing_text(
            probe.get("text", ""),
            url=url,
            course_name=course_hint or _clean_text(probe.get("title", "")) or "Unknown Course",
            default_title=title_hint or _clean_text(probe.get("title", "")) or "Quiz",
        )
        info.status = "in_progress"
        if "teams.microsoft.com" in url or "forms.office.com" in url or "forms.cloud.microsoft" in url:
            info.source_type = "teams_form"
        return info, questions
    return None, []


def extract_aiou_portal_card(page) -> tuple[int, int, QuizQuestion] | None:
    """Extract the currently rendered question card (index, total, QuizQuestion) on quiz.aiou.edu.pk."""
    try:
        card = page.evaluate(AIOU_PORTAL_CARD_JS)
    except Exception:  # noqa: BLE001
        return None
    if not card or not card.get("prompt"):
        return None
    num = int(card.get("current") or 1)
    total = int(card.get("total") or 1)
    opts = [QuizOption(label=o["label"], text=o["text"]) for o in (card.get("options") or []) if o.get("text")]
    q = QuizQuestion(
        question_id=f"q{num}",
        number=num,
        prompt=_clean_text(card["prompt"]),
        question_type=classify_question_type(card["prompt"], opts),
        options=opts,
    )
    return num, total, q


def parse_review_score_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize extracted review/attempts table and remaining attempts into a score summary."""
    text = payload.get("text") or ""
    rows = payload.get("rows") or []
    grade_header = payload.get("gradeHeader") or ""
    re_btn = payload.get("reattemptButton") or ""

    max_grade = None
    max_m = re.search(r"Grade\s*/\s*(\d+(?:\.\d+)?)", grade_header, re.I)
    if max_m:
        max_grade = max_m.group(1)

    attempts: list[dict[str, str]] = []
    latest_grade = ""
    for row in rows:
        att_id = row[0] if len(row) > 0 else ""
        status = row[1] if len(row) > 1 else ""
        grade = row[-1] if row else ""
        attempts.append({"attempt": att_id, "status": status, "grade": grade, "cells": row})
        if grade and "not graded" not in grade.lower():
            latest_grade = grade

    # Fallback Moodle review summary ("Grade  18.00 out of 20.00 (90%)" or "Marks  18.00/20.00")
    if not latest_grade:
        m = re.search(r"Grade\s+([0-9]+(?:\.[0-9]+)?\s+out\s+of\s+[0-9]+(?:\.[0-9]+)?(?:\s*\([^)]+\))?)", text, re.I)
        if m:
            latest_grade = _clean_text(m.group(1))
        else:
            m2 = re.search(r"Marks\s+([0-9]+(?:\.[0-9]+)?\s*/\s*[0-9]+(?:\.[0-9]+)?)", text, re.I)
            if m2:
                latest_grade = _clean_text(m2.group(1))

    rem_m = re.search(r"\((\d+)\s+left\)", re_btn, re.I)
    remaining = int(rem_m.group(1)) if rem_m else (None if not re_btn else 1)

    return {
        "score_display": (f"{latest_grade}/{max_grade}" if latest_grade and max_grade and "/" not in latest_grade else latest_grade) or "Pending / Not graded",
        "grade": latest_grade,
        "max_grade": max_grade or "",
        "attempts": attempts,
        "can_reattempt": bool(re_btn),
        "remaining_attempts": remaining,
        "reattempt_label": re_btn,
        "review_url": payload.get("url") or "",
    }


def extract_review_scores(page) -> dict[str, Any]:
    """Read final score, attempt history, and re-attempt availability from a review/landing page."""
    try:
        payload = page.evaluate(REVIEW_SCORE_JS)
        return parse_review_score_payload(payload or {})
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not extract review score: %s", exc)
        return {"score_display": "Unavailable", "attempts": [], "can_reattempt": False, "remaining_attempts": None}
