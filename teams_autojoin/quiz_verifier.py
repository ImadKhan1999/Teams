"""Multi-source independent quiz answer verification, cross-checking, and confidence scoring."""

from __future__ import annotations

import ast
import json
import logging
import math
import operator
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .quiz_extractor import QuizOption, QuizQuestion

log = logging.getLogger("teams_autojoin")

USER_AGENT = "TeamsAutoJoinQuizVerifier/1.0 (+https://github.com/teams-autojoin)"
DEFAULT_TIMEOUT_S = 8

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "can", "could",
    "did", "do", "does", "for", "from", "had", "has", "have", "he", "her", "his", "how",
    "i", "in", "into", "is", "it", "its", "may", "might", "more", "most", "must", "not",
    "of", "on", "or", "our", "out", "over", "she", "should", "so", "some", "such",
    "than", "that", "the", "their", "them", "then", "there", "these", "they", "this",
    "those", "to", "under", "up", "was", "we", "were", "what", "when", "where", "which",
    "who", "whom", "why", "will", "with", "would", "you", "your", "following", "statement",
    "true", "false", "correct", "incorrect", "choose", "select", "answer", "question",
    "called", "known", "refers", "refer", "term", "means", "meaning", "example",
}

NEGATION_CUES = (" not ", " except ", " never ", " false ", " incorrect ", " least likely ", " neither ")


@dataclass
class SourceEvidence:
    source: str
    candidate_answer: str | None = None
    score: float = 0.0
    snippet: str = ""
    url: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VerificationResult:
    question_id: str
    number: int
    prompt: str
    question_type: str
    options: list[dict[str, Any]]
    suggested_answer: str | None
    suggested_label: str | None
    confidence: float
    status: str  # verified | manual_review | conflicting | insufficient_evidence
    manual_review: bool
    review_reason: str
    sources_used: list[str] = field(default_factory=list)
    source_evidences: list[SourceEvidence] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["source_evidences"] = [e.to_dict() for e in self.source_evidences]
        return data


def _tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    out: list[str] = []
    for w in words:
        if len(w) <= 1 or w in STOPWORDS:
            continue
        # Light suffix normalization so plurals / verb inflections match cleanly.
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 4 and w.endswith("es"):
            w = w[:-2]
        elif len(w) > 3 and w.endswith("s"):
            w = w[:-1]
        out.append(w)
    return out


def _extract_key_terms(prompt: str, options: list[QuizOption], limit: int = 5) -> list[str]:
    prompt_tokens = _tokenize(prompt)
    # Prioritize longer/rarer content words from the prompt, plus key option words.
    seen: set[str] = set()
    terms: list[str] = []
    for tok in sorted(prompt_tokens, key=lambda t: (-len(t), prompt_tokens.index(t))):
        if tok not in seen:
            seen.add(tok)
            terms.append(tok)
        if len(terms) >= limit:
            break
    for opt in options:
        for tok in _tokenize(opt.text):
            if tok not in seen and tok not in ("true", "false", "yes", "no"):
                seen.add(tok)
                terms.append(tok)
                if len(terms) >= limit + 3:
                    return terms
    return terms


def _has_negation(prompt: str) -> bool:
    padded = f" {(prompt or '').lower()} "
    return any(cue in padded for cue in NEGATION_CUES)


def _http_get_json(url: str, timeout: int = DEFAULT_TIMEOUT_S, headers: dict[str, str] | None = None) -> Any:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int = 15) -> Any:
    body = json.dumps(payload).encode("utf-8")
    hdrs = {"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json", **headers}
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _score_evidence_against_choices(
    question: QuizQuestion,
    passages: list[str],
    source_name: str,
    url: str = "",
) -> SourceEvidence:
    """Match retrieved reference passages against a question's choices or true/false polarity."""
    combined = " ".join(p for p in passages if p).strip()
    if not combined:
        return SourceEvidence(source=source_name, score=0.0, url=url)

    snippet = re.sub(r"\s+", " ", combined)[:260]
    passage_tokens = set(_tokenize(combined))
    prompt_tokens = set(_tokenize(question.prompt))
    negated = _has_negation(question.prompt)

    if question.question_type == "true_false" and len(question.options) == 2:
        # Check sentence-level overlap with prompt keywords and presence of negation cues.
        sentences = re.split(r"(?<=[.!?])\s+", combined)
        best_sent = ""
        best_overlap = 0.0
        for sent in sentences:
            stoks = set(_tokenize(sent))
            if not stoks or not prompt_tokens:
                continue
            ov = len(prompt_tokens & stoks) / max(len(prompt_tokens), 1)
            if ov > best_overlap:
                best_overlap = ov
                best_sent = sent
        if best_overlap < 0.25:
            return SourceEvidence(source=source_name, score=0.0, snippet=snippet, url=url)
        sent_neg = _has_negation(best_sent)
        is_true = (negated == sent_neg)
        target_words = {"true", "yes", "correct", "right", "t"} if is_true else {"false", "no", "incorrect", "wrong", "f"}
        for opt in question.options:
            if opt.text.strip().lower().rstrip(".") in target_words:
                return SourceEvidence(
                    source=source_name,
                    candidate_answer=opt.text,
                    score=round(min(0.9, 0.45 + best_overlap * 0.5), 3),
                    snippet=best_sent[:240] or snippet,
                    url=url,
                )
        return SourceEvidence(source=source_name, score=0.0, snippet=snippet, url=url)

    if question.options:
        scores: list[tuple[float, QuizOption]] = []
        low_combined = combined.lower()
        for opt in question.options:
            opt_clean = opt.text.strip().lower()
            if not opt_clean:
                continue
            opt_toks = set(_tokenize(opt_clean))
            short_tok = re.sub(r"[^a-z0-9]", "", opt_clean)
            if opt_toks:
                overlap = len(opt_toks & passage_tokens) / len(opt_toks)
                exact_phrase = 0.35 if len(opt_clean) > 2 and opt_clean in low_combined else 0.0
                # Context bonus if option terms appear near prompt terms in the same sentence.
                near_bonus = 0.0
                for sent in re.split(r"(?<=[.!?])\s+", low_combined):
                    stoks = set(_tokenize(sent))
                    if (opt_toks & stoks) and (prompt_tokens & stoks):
                        near_bonus = max(near_bonus, 0.25 * (len(prompt_tokens & stoks) / max(len(prompt_tokens), 1)))
                raw = min(1.0, overlap * 0.55 + exact_phrase + near_bonus)
            elif short_tok:
                hit = bool(re.search(rf"(?<![a-z0-9]){re.escape(short_tok)}(?![a-z0-9])", low_combined))
                raw = 0.7 if hit else 0.0
            else:
                continue
            scores.append((raw, opt))

        if not scores:
            return SourceEvidence(source=source_name, score=0.0, snippet=snippet, url=url)

        if negated:
            # For "Which is NOT ..." questions, pick the option least supported if others are strongly supported.
            scores.sort(key=lambda x: x[0])
            lowest_score, lowest_opt = scores[0]
            highest_score = scores[-1][0]
            if highest_score >= 0.45 and (highest_score - lowest_score) >= 0.25:
                return SourceEvidence(
                    source=source_name,
                    candidate_answer=lowest_opt.text,
                    score=round(min(0.85, 0.45 + (highest_score - lowest_score)), 3),
                    snippet=snippet,
                    url=url,
                )
            return SourceEvidence(source=source_name, score=0.0, snippet=snippet, url=url)

        scores.sort(key=lambda x: -x[0])
        best_score, best_opt = scores[0]
        second_score = scores[1][0] if len(scores) > 1 else 0.0
        if best_score < 0.35 or (best_score - second_score) < 0.08:
            return SourceEvidence(source=source_name, score=round(best_score, 3), snippet=snippet, url=url)
        return SourceEvidence(
            source=source_name,
            candidate_answer=best_opt.text,
            score=round(best_score, 3),
            snippet=snippet,
            url=url,
        )

    return SourceEvidence(source=source_name, score=0.0, snippet=snippet, url=url)


def _score_option_definitions(
    question: QuizQuestion,
    option_docs: dict[str, str],
    source_name: str,
    url: str = "",
) -> SourceEvidence | None:
    """Compare each candidate option's own definition/article against the question prompt."""
    prompt_tokens = set(_tokenize(question.prompt))
    if not prompt_tokens or not option_docs:
        return None
    negated = _has_negation(question.prompt)
    scored: list[tuple[float, QuizOption, str]] = []
    for opt in question.options:
        doc = option_docs.get(opt.text, "")
        if not doc:
            continue
        doc_toks = set(_tokenize(doc))
        if not doc_toks:
            continue
        overlap = len(prompt_tokens & doc_toks) / len(prompt_tokens)
        # Boost when prompt tokens co-occur in the same sentence of the option's definition.
        best_sent_ov = 0.0
        best_sent = ""
        for sent in re.split(r"(?<=[.!?])\s+", doc):
            stoks = set(_tokenize(sent))
            if not stoks:
                continue
            ov = len(prompt_tokens & stoks) / len(prompt_tokens)
            if ov > best_sent_ov:
                best_sent_ov = ov
                best_sent = sent
        val = min(1.0, overlap * 0.55 + best_sent_ov * 0.45)
        scored.append((val, opt, best_sent or doc[:220]))

    if len(scored) < 2:
        return None
    if negated:
        scored.sort(key=lambda x: x[0])
        low_val, low_opt, low_snip = scored[0]
        high_val = scored[-1][0]
        if high_val >= 0.35 and (high_val - low_val) >= 0.15:
            return SourceEvidence(
                source=source_name,
                candidate_answer=low_opt.text,
                score=round(min(0.9, 0.45 + (high_val - low_val)), 3),
                snippet=low_snip[:240],
                url=url,
            )
        return None

    scored.sort(key=lambda x: -x[0])
    best_val, best_opt, best_snip = scored[0]
    second_val = scored[1][0]
    if best_val < 0.3 or (best_val - second_val) < 0.08:
        return None
    return SourceEvidence(
        source=source_name,
        candidate_answer=best_opt.text,
        score=round(min(0.95, 0.45 + best_val * 0.55), 3),
        snippet=best_snip[:240],
        url=url,
    )


def _concise_options(question: QuizQuestion) -> list[QuizOption]:
    if question.question_type == "true_false" or not question.options or len(question.options) > 5:
        return []
    return [o for o in question.options if 1 <= len(o.text.split()) <= 3]


class WikipediaSource:
    name = "wikipedia"

    def __init__(self, cache: dict[str, Any]):
        self.cache = cache

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        try:
            concise = _concise_options(question)
            if concise:
                opt_key = "wiki_opts:" + "|".join(o.text for o in concise)
                if opt_key not in self.cache:
                    titles_param = urllib.parse.quote("|".join(o.text for o in concise))
                    ext_url = (
                        "https://en.wikipedia.org/w/api.php?action=query&prop=extracts"
                        f"&exintro=1&explaintext=1&redirects=1&titles={titles_param}&format=json"
                    )
                    ext_data = _http_get_json(ext_url)
                    pages = ((ext_data.get("query") or {}).get("pages") or {}).values()
                    by_title = {p.get("title", "").lower(): p.get("extract", "") for p in pages if p.get("extract")}
                    norm_map: dict[str, str] = {}
                    for opt in concise:
                        txt = by_title.get(opt.text.strip().lower(), "")
                        if not txt:
                            for t, ext in by_title.items():
                                if opt.text.strip().lower() in t:
                                    txt = ext
                                    break
                        if txt:
                            norm_map[opt.text] = txt
                    self.cache[opt_key] = norm_map
                def_hit = _score_option_definitions(
                    question,
                    self.cache[opt_key],
                    self.name,
                    "https://en.wikipedia.org/",
                )
                if def_hit and def_hit.candidate_answer:
                    return def_hit

            terms = _extract_key_terms(question.prompt, question.options, limit=4)
            query = " ".join(terms[:3]) or question.prompt[:80]
            cache_key = f"wiki:{query}"
            if cache_key not in self.cache:
                q = urllib.parse.quote(query)
                search_url = f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={q}&format=json&srlimit=3"
                sr = _http_get_json(search_url)
                hits = (sr.get("query") or {}).get("search") or []
                titles = [h["title"] for h in hits if h.get("title")]
                extracts: list[str] = []
                page_url = ""
                if titles:
                    t_param = urllib.parse.quote("|".join(titles[:2]))
                    ext_url = (
                        "https://en.wikipedia.org/w/api.php?action=query&prop=extracts"
                        f"&exintro=1&explaintext=1&titles={t_param}&format=json"
                    )
                    ext_data = _http_get_json(ext_url)
                    pages = ((ext_data.get("query") or {}).get("pages") or {}).values()
                    extracts = [p.get("extract", "") for p in pages if p.get("extract")]
                    page_url = f"https://en.wikipedia.org/wiki/{urllib.parse.quote(titles[0].replace(' ', '_'))}"
                if not extracts:
                    extracts = [re.sub(r"<[^>]+>", " ", h.get("snippet", "")) for h in hits]
                self.cache[cache_key] = (extracts, page_url)
            extracts, page_url = self.cache[cache_key]
            return _score_evidence_against_choices(question, extracts, self.name, page_url)
        except Exception as exc:  # noqa: BLE001
            return SourceEvidence(source=self.name, error=str(exc))


class WiktionarySource:
    name = "wiktionary"

    def __init__(self, cache: dict[str, Any]):
        self.cache = cache

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        try:
            concise = [o for o in _concise_options(question) if len(o.text.split()) <= 2]
            if concise:
                opt_key = "wikt_opts:" + "|".join(o.text.lower() for o in concise)
                if opt_key not in self.cache:
                    titles_param = urllib.parse.quote("|".join(o.text.lower() for o in concise))
                    ext_url = (
                        "https://en.wiktionary.org/w/api.php?action=query&prop=extracts"
                        f"&explaintext=1&exchars=3500&titles={titles_param}&format=json"
                    )
                    ext_data = _http_get_json(ext_url)
                    pages = ((ext_data.get("query") or {}).get("pages") or {}).values()
                    by_title = {p.get("title", "").lower(): p.get("extract", "") for p in pages if p.get("extract")}
                    norm_map = {o.text: by_title.get(o.text.strip().lower(), "") for o in concise if by_title.get(o.text.strip().lower())}
                    self.cache[opt_key] = norm_map
                def_hit = _score_option_definitions(
                    question,
                    self.cache[opt_key],
                    self.name,
                    "https://en.wiktionary.org/",
                )
                if def_hit and def_hit.candidate_answer:
                    return def_hit

            terms = _extract_key_terms(question.prompt, question.options, limit=4)
            query = " ".join(terms[:2]) or question.prompt[:60]
            cache_key = f"wikt:{query}"
            if cache_key not in self.cache:
                q = urllib.parse.quote(query)
                search_url = f"https://en.wiktionary.org/w/api.php?action=query&list=search&srsearch={q}&format=json&srlimit=3"
                sr = _http_get_json(search_url)
                hits = (sr.get("query") or {}).get("search") or []
                snippets = [re.sub(r"<[^>]+>", " ", h.get("snippet", "")) for h in hits]
                titles = [h["title"] for h in hits if h.get("title")]
                if titles:
                    t_param = urllib.parse.quote(titles[0])
                    ext_url = f"https://en.wiktionary.org/w/api.php?action=query&prop=extracts&explaintext=1&exchars=1500&titles={t_param}&format=json"
                    ext_data = _http_get_json(ext_url)
                    pages = ((ext_data.get("query") or {}).get("pages") or {}).values()
                    snippets.extend(p.get("extract", "") for p in pages if p.get("extract"))
                url = f"https://en.wiktionary.org/wiki/{urllib.parse.quote(titles[0].replace(' ', '_'))}" if titles else ""
                self.cache[cache_key] = (snippets, url)
            snippets, url = self.cache[cache_key]
            return _score_evidence_against_choices(question, snippets, self.name, url)
        except Exception as exc:  # noqa: BLE001
            return SourceEvidence(source=self.name, error=str(exc))


class DictionaryApiSource:
    name = "dictionary"

    def __init__(self, cache: dict[str, Any]):
        self.cache = cache

    def _lookup_word(self, word: str) -> tuple[list[str], str]:
        cache_key = f"dict:{word.lower()}"
        if cache_key in self.cache:
            return self.cache[cache_key]
        try:
            url = f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(word.lower())}"
            data = _http_get_json(url)
            texts: list[str] = []
            if isinstance(data, list):
                for entry in data[:2]:
                    for meaning in entry.get("meanings", []):
                        pos = meaning.get("partOfSpeech", "")
                        for df in meaning.get("definitions", [])[:3]:
                            texts.append(f"{word} ({pos}): {df.get('definition', '')}")
            self.cache[cache_key] = (texts, url)
        except Exception:  # noqa: BLE001 - 404 is normal for non-headwords
            self.cache[cache_key] = ([], "")
        return self.cache[cache_key]

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        concise = [o for o in _concise_options(question) if len(o.text.split()) == 1]
        if concise:
            opt_docs: dict[str, str] = {}
            used_url = ""
            for opt in concise:
                texts, url = self._lookup_word(opt.text)
                if texts:
                    opt_docs[opt.text] = " ".join(texts)
                    if not used_url:
                        used_url = url
            def_hit = _score_option_definitions(question, opt_docs, self.name, used_url)
            if def_hit and def_hit.candidate_answer:
                return def_hit

        terms = _extract_key_terms(question.prompt, question.options, limit=3)
        if not terms:
            return SourceEvidence(source=self.name)
        passages: list[str] = []
        used_url = ""
        for word in terms[:2]:
            texts, url = self._lookup_word(word)
            passages.extend(texts)
            if texts and not used_url:
                used_url = url
        return _score_evidence_against_choices(question, passages, self.name, used_url)


class WikidataSource:
    name = "wikidata"

    def __init__(self, cache: dict[str, Any]):
        self.cache = cache

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        terms = _extract_key_terms(question.prompt, question.options, limit=3)
        if not terms:
            return SourceEvidence(source=self.name)
        query = " ".join(terms[:2])
        cache_key = f"wd:{query}"
        try:
            if cache_key not in self.cache:
                url = (
                    "https://www.wikidata.org/w/api.php?action=wbsearchentities"
                    f"&search={urllib.parse.quote(query)}&language=en&limit=4&format=json"
                )
                data = _http_get_json(url)
                texts = [
                    f"{item.get('label', '')}: {item.get('description', '')}"
                    for item in (data.get("search") or [])
                    if item.get("description")
                ]
                item_url = (data.get("search") or [{}])[0].get("concepturi", "")
                self.cache[cache_key] = (texts, item_url)
            texts, item_url = self.cache[cache_key]
            return _score_evidence_against_choices(question, texts, self.name, item_url)
        except Exception as exc:  # noqa: BLE001
            return SourceEvidence(source=self.name, error=str(exc))


class DuckDuckGoSource:
    name = "duckduckgo"

    def __init__(self, cache: dict[str, Any]):
        self.cache = cache

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        terms = _extract_key_terms(question.prompt, question.options, limit=4)
        query = " ".join(terms[:3]) or question.prompt[:80]
        cache_key = f"ddg:{query}"
        try:
            if cache_key not in self.cache:
                url = f"https://api.duckduckgo.com/?q={urllib.parse.quote(query)}&format=json&no_html=1&skip_disambig=1"
                data = _http_get_json(url)
                texts = [
                    data.get("AbstractText", ""),
                    data.get("Answer", ""),
                    data.get("Definition", ""),
                ]
                for rel in (data.get("RelatedTopics") or [])[:4]:
                    if isinstance(rel, dict) and rel.get("Text"):
                        texts.append(rel["Text"])
                self.cache[cache_key] = ([t for t in texts if t], data.get("AbstractURL", ""))
            texts, abs_url = self.cache[cache_key]
            return _score_evidence_against_choices(question, texts, self.name, abs_url)
        except Exception as exc:  # noqa: BLE001
            return SourceEvidence(source=self.name, error=str(exc))


_SAFE_OPS: dict[type, Callable[..., Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
    ast.USub: operator.neg,
}


def _eval_math_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_eval_math_ast(node.left), _eval_math_ast(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_eval_math_ast(node.operand))
    raise ValueError("Unsupported math expression")


class DeterministicEvaluatorSource:
    """Evaluates unambiguous arithmetic expressions and matches numeric/boolean answers."""

    name = "deterministic"

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        expr_m = re.search(r"(-?\d+(?:\.\d+)?(?:\s*[+\-*/^%]\s*-?\d+(?:\.\d+)?)+)", question.prompt)
        if not expr_m:
            return SourceEvidence(source=self.name)
        expr = expr_m.group(1).replace("^", "**")
        try:
            val = _eval_math_ast(ast.parse(expr, mode="eval").body)
        except Exception:  # noqa: BLE001
            return SourceEvidence(source=self.name)
        formatted = str(int(val)) if math.isclose(val, round(val)) else f"{val:.4g}"
        if question.options:
            for opt in question.options:
                num_m = re.search(r"-?\d+(?:\.\d+)?", opt.text)
                if num_m and math.isclose(float(num_m.group(0)), val, rel_tol=1e-6):
                    return SourceEvidence(
                        source=self.name,
                        candidate_answer=opt.text,
                        score=0.95,
                        snippet=f"Evaluated {expr_m.group(1)} = {formatted}",
                    )
            return SourceEvidence(source=self.name)
        return SourceEvidence(
            source=self.name,
            candidate_answer=formatted,
            score=0.95,
            snippet=f"Evaluated {expr_m.group(1)} = {formatted}",
        )


def _build_ai_prompt(question: QuizQuestion) -> str:
    opts_text = "\n".join(f"{o.label}. {o.text}" for o in question.options) if question.options else "(Open/short answer)"
    return (
        "Answer the quiz question accurately. Respond strictly with JSON: "
        '{"answer": "<exact option text or short answer>", "confidence": <0.0-1.0>, "reason": "<brief>"}\n'
        f"Type: {question.question_type}\nQuestion: {question.prompt}\nOptions:\n{opts_text}"
    )


def _parse_ai_json(raw_text: str, question: QuizQuestion, source_name: str) -> SourceEvidence:
    m = re.search(r"\{.*\}", raw_text or "", re.S)
    if not m:
        return SourceEvidence(source=source_name, error="No JSON in AI response")
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError as exc:
        return SourceEvidence(source=source_name, error=f"Invalid AI JSON: {exc}")
    ans = str(obj.get("answer") or "").strip()
    conf = max(0.0, min(1.0, float(obj.get("confidence", 0.7))))
    reason = str(obj.get("reason") or "")[:200]
    if question.options and ans:
        stripped = re.sub(r"^[A-Za-z0-9]{1,2}[.)]\s+", "", ans).strip()
        pref_m = re.match(r"^([A-Za-z0-9]{1,2})[.)]\s+", ans)
        pref_lbl = pref_m.group(1).upper() if pref_m else ""
        norm_q = lambda s: re.sub(r"[\u201c\u201d\"']", "", s).strip().lower()
        matched = False
        for opt in question.options:
            if (
                norm_q(ans) == norm_q(opt.text)
                or norm_q(stripped) == norm_q(opt.text)
                or ans.upper().rstrip(".") == opt.label.upper()
            ):
                ans = opt.text
                matched = True
                break
        if not matched and pref_lbl:
            for opt in question.options:
                if opt.label.upper() == pref_lbl:
                    ans = opt.text
                    break
    return SourceEvidence(source=source_name, candidate_answer=ans or None, score=conf, snippet=reason)


class ConfiguredAISource:
    """Optional AI provider voter (Gemini / OpenAI-compatible / Anthropic / Ollama)."""

    def __init__(self, provider: str, cfg: dict[str, Any]):
        self.name = f"ai:{provider}"
        self.provider = provider
        self.cfg = cfg

    def verify(self, question: QuizQuestion) -> SourceEvidence:
        prompt = _build_ai_prompt(question)
        try:
            if self.provider == "gemini":
                key = self.cfg.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
                model = self.cfg.get("model", "gemini-2.5-flash")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={urllib.parse.quote(key)}"
                res = _http_post_json(url, {"contents": [{"parts": [{"text": prompt}]}]}, {})
                txt = res["candidates"][0]["content"]["parts"][0]["text"]
                return _parse_ai_json(txt, question, self.name)
            if self.provider == "openai":
                key = self.cfg.get("api_key") or os.environ.get("OPENAI_API_KEY", "")
                base = (self.cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
                model = self.cfg.get("model", "gpt-4o-mini")
                res = _http_post_json(
                    f"{base}/chat/completions",
                    {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0},
                    {"Authorization": f"Bearer {key}"},
                )
                txt = res["choices"][0]["message"]["content"]
                return _parse_ai_json(txt, question, self.name)
            if self.provider == "anthropic":
                key = self.cfg.get("api_key") or os.environ.get("ANTHROPIC_API_KEY", "")
                model = self.cfg.get("model", "claude-sonnet-4-6")
                res = _http_post_json(
                    "https://api.anthropic.com/v1/messages",
                    {"model": model, "max_tokens": 256, "messages": [{"role": "user", "content": prompt}]},
                    {"x-api-key": key, "anthropic-version": "2023-06-01"},
                )
                txt = res["content"][0]["text"]
                return _parse_ai_json(txt, question, self.name)
            if self.provider == "ollama":
                base = (self.cfg.get("base_url") or os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
                model = self.cfg.get("model", "llama3.1")
                res = _http_post_json(
                    f"{base}/api/generate",
                    {"model": model, "prompt": prompt, "stream": False},
                    {},
                )
                return _parse_ai_json(res.get("response", ""), question, self.name)
        except Exception as exc:  # noqa: BLE001
            return SourceEvidence(source=self.name, error=str(exc))
        return SourceEvidence(source=self.name, error=f"Unsupported AI provider: {self.provider}")


def build_default_sources(
    enabled_sources: list[str] | None = None,
    ai_providers: dict[str, Any] | None = None,
    cache: dict[str, Any] | None = None,
) -> list[Any]:
    """Build independent verification sources from settings and environment variables."""
    shared_cache = cache if cache is not None else {}
    requested = enabled_sources or ["wikipedia", "wiktionary", "dictionary", "wikidata", "duckduckgo"]
    factory = {
        "wikipedia": lambda: WikipediaSource(shared_cache),
        "wiktionary": lambda: WiktionarySource(shared_cache),
        "dictionary": lambda: DictionaryApiSource(shared_cache),
        "wikidata": lambda: WikidataSource(shared_cache),
        "duckduckgo": lambda: DuckDuckGoSource(shared_cache),
        "deterministic": lambda: DeterministicEvaluatorSource(),
    }
    sources = [factory[name]() for name in requested if name in factory]
    if "deterministic" not in requested:
        sources.append(DeterministicEvaluatorSource())

    ai_cfg = dict(ai_providers or {})
    env_map = {
        "gemini": "GEMINI_API_KEY",
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "ollama": "OLLAMA_URL",
    }
    for prov, env_var in env_map.items():
        if prov in ai_cfg or os.environ.get(env_var):
            cfg = ai_cfg.get(prov, {}) if isinstance(ai_cfg.get(prov), dict) else {}
            sources.append(ConfiguredAISource(prov, cfg))
    return sources


def cross_check_and_score(
    question: QuizQuestion,
    evidences: list[SourceEvidence],
    confidence_threshold: float = 0.65,
    min_sources: int = 2,
    require_manual_review: bool = False,
) -> VerificationResult:
    """Cross-check independent source evidence, detect conflicts, and compute confidence."""
    valid = [e for e in evidences if e.candidate_answer and e.score >= 0.35 and not e.error]
    sources_used = [e.source for e in valid]

    opt_dicts = [asdict(o) for o in question.options]
    label_by_text = {o.text.strip().lower(): o.label for o in question.options}

    if not valid:
        return VerificationResult(
            question_id=question.question_id,
            number=question.number,
            prompt=question.prompt,
            question_type=question.question_type,
            options=opt_dicts,
            suggested_answer=None,
            suggested_label=None,
            confidence=0.0,
            status="insufficient_evidence" if require_manual_review else "unverified",
            manual_review=require_manual_review,
            review_reason="No independent source produced reliable evidence.",
            sources_used=[],
            source_evidences=evidences,
            conflicts=[],
        )

    grouped: dict[str, list[SourceEvidence]] = {}
    canonical: dict[str, str] = {}
    for ev in valid:
        key = ev.candidate_answer.strip().lower()
        canonical.setdefault(key, ev.candidate_answer.strip())
        grouped.setdefault(key, []).append(ev)

    def _group_weight(evs: list[SourceEvidence]) -> float:
        total = 0.0
        for e in evs:
            mult = 2.5 if (e.source.startswith("ai:") or e.source == "deterministic") else 1.0
            total += e.score * mult
        return total

    ranked = sorted(
        grouped.items(),
        key=lambda kv: (_group_weight(kv[1]), len(kv[1])),
        reverse=True,
    )
    top_key, top_evs = ranked[0]
    top_answer = canonical[top_key]
    top_weight = _group_weight(top_evs)

    conflicts: list[str] = []
    runner_weight = 0.0
    if len(ranked) > 1:
        runner_key, runner_evs = ranked[1]
        runner_weight = _group_weight(runner_evs)
        for c_key, c_evs in ranked[1:]:
            c_names = ", ".join(e.source for e in c_evs)
            conflicts.append(f"'{canonical[c_key]}' supported by {c_names} ({len(c_evs)} source(s))")

    agreement_ratio = len(top_evs) / len(valid)
    margin_ratio = (top_weight - runner_weight) / max(top_weight, 1e-6)
    breadth_ratio = min(1.0, len(top_evs) / max(min_sources, 2))
    avg_strength = sum(e.score for e in top_evs) / len(top_evs)

    confidence = (
        0.35 * agreement_ratio
        + 0.25 * max(0.0, margin_ratio)
        + 0.20 * breadth_ratio
        + 0.20 * avg_strength
    )
    if conflicts:
        conflict_severity = min(0.4, 0.35 * (runner_weight / max(top_weight, 1e-6)))
        confidence = max(0.0, confidence - conflict_severity)
    confidence = round(min(1.0, max(0.0, confidence)), 3)

    tie_or_heavy_conflict = bool(
        len(ranked) > 1 and (len(ranked[1][1]) >= len(top_evs) or runner_weight >= 0.75 * top_weight)
    )

    note = ""
    status = "verified"
    if tie_or_heavy_conflict:
        status = "conflicting"
        note = f"Conflicting answers across independent sources ({'; '.join(conflicts)})."
    elif len(top_evs) < min_sources:
        status = "insufficient_evidence" if require_manual_review else "low_confidence"
        note = f"Only {len(top_evs)}/{min_sources} independent source(s) agreed on '{top_answer}'."
    elif confidence < confidence_threshold:
        status = "manual_review" if require_manual_review else "low_confidence"
        note = f"Confidence {confidence:.0%} is below threshold {confidence_threshold:.0%}."

    if require_manual_review and status != "verified":
        return VerificationResult(
            question_id=question.question_id,
            number=question.number,
            prompt=question.prompt,
            question_type=question.question_type,
            options=opt_dicts,
            suggested_answer=None,
            suggested_label=None,
            confidence=confidence,
            status=status,
            manual_review=True,
            review_reason=f"{note} Manual review required instead of guessing.",
            sources_used=sources_used,
            source_evidences=evidences,
            conflicts=conflicts,
        )

    return VerificationResult(
        question_id=question.question_id,
        number=question.number,
        prompt=question.prompt,
        question_type=question.question_type,
        options=opt_dicts,
        suggested_answer=top_answer,
        suggested_label=label_by_text.get(top_key),
        confidence=confidence,
        status=status,
        manual_review=False,
        review_reason=note,
        sources_used=sources_used,
        source_evidences=evidences,
        conflicts=conflicts,
    )


def verify_question(
    question: QuizQuestion,
    sources: list[Any] | None = None,
    confidence_threshold: float = 0.65,
    min_sources: int = 2,
    require_manual_review: bool = False,
) -> VerificationResult:
    """Query multiple independent sources concurrently and cross-check the answer."""
    active_sources = sources if sources is not None else build_default_sources()
    evidences: list[SourceEvidence] = []
    if not active_sources:
        return cross_check_and_score(
            question, evidences, confidence_threshold, min_sources, require_manual_review=require_manual_review
        )

    with ThreadPoolExecutor(max_workers=min(5, len(active_sources))) as pool:
        futures = {pool.submit(src.verify, question): src for src in active_sources}
        for fut in as_completed(futures):
            src = futures[fut]
            try:
                evidences.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                log.warning("Verification source %s failed: %s", getattr(src, "name", src), exc)
                evidences.append(SourceEvidence(source=getattr(src, "name", "unknown"), error=str(exc)))

    # Keep deterministic order matching active_sources
    order = {getattr(s, "name", str(i)): i for i, s in enumerate(active_sources)}
    evidences.sort(key=lambda e: order.get(e.source, 999))
    return cross_check_and_score(
        question, evidences, confidence_threshold, min_sources, require_manual_review=require_manual_review
    )
