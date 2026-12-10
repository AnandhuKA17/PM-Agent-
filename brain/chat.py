"""Answer questions from the compiled wiki (index -> relevant pages -> cited answer)."""
import re

from . import llm, wiki
from .config import WIKI

INDEX_CHARS = 80000
CONTEXT_CHARS = 90000
MAX_PAGES = 10
STOPWORDS = set("what when where which who whom whose why how does did do the and for with that this from have has were was are about into over under than then them they their there our your you all any can could would should will".split())

SELECT_SYSTEM = """You route questions to pages of a project manager's second-brain wiki.
Given the wiki INDEX and a QUESTION (plus recent conversation), choose up to 8 page ids most useful to answer it.
Prefer project and person pages for status/ownership questions, meeting pages for "what was said when" questions.
Return JSON: {"pages": ["projects/example", "meetings/2026-01-05-kickoff"]}"""

ANSWER_SYSTEM = """You are the second brain of a project manager: you remember every meeting across every project.
Answer using ONLY the wiki pages provided. Be direct and specific (names, dates, owners, numbers, decisions).
Cite sources inline with the exact wiki links, e.g. [[meetings/2026-01-05-kickoff|Kickoff, 5 Jan]].
If pages disagree, say so and prefer the most recent source. If the wiki does not contain the answer, say what is missing.
Use markdown: short paragraphs, bullet lists or tables where they help."""


def _keyword_pages(question, limit=4):
    words = [w for w in re.findall(r"[a-z0-9]{3,}", question.lower()) if w not in STOPWORDS]
    if not words:
        return []
    scored = []
    for path in wiki.iter_pages():
        meta, body = wiki.read_page(path)
        title = str(meta.get("title", "")).lower()
        text = body.lower()
        score = sum(text.count(w) + 10 * title.count(w) for w in words)
        if score:
            scored.append((score, wiki.rel(path)))
    scored.sort(reverse=True)
    return [rel for _, rel in scored[:limit]]


def answer(question, history=None):
    history = [m for m in (history or []) if m.get("role") in ("user", "assistant")][-8:]
    index_path = WIKI / "index.md"
    if not index_path.exists():
        return {"answer": "The wiki is empty. Fetch or add transcripts, then run ingest.", "pages": []}
    index = index_path.read_text(encoding="utf-8")[:INDEX_CHARS]
    convo = "\n".join("%s: %s" % (m["role"], m["content"][:500]) for m in history[-4:])

    selection = llm.chat(
        [
            {"role": "system", "content": SELECT_SYSTEM},
            {"role": "user", "content": "INDEX:\n%s\n\nRECENT CONVERSATION:\n%s\n\nQUESTION: %s" % (index, convo, question)},
        ],
        json_mode=True,
    )
    lookup = wiki.page_lookup()
    chosen = []
    for candidate in list(selection.get("pages") or []) + _keyword_pages(question):
        path = wiki.resolve(str(candidate), lookup)
        if path and wiki.rel(path) not in chosen:
            chosen.append(wiki.rel(path))
        if len(chosen) >= MAX_PAGES:
            break

    context, used = [], 0
    for page_id in chosen:
        text = (WIKI / (page_id + ".md")).read_text(encoding="utf-8")
        text = wiki.parse_frontmatter(text)[1]
        if used + len(text) > CONTEXT_CHARS:
            text = text[: max(0, CONTEXT_CHARS - used)]
        if not text:
            break
        context.append("=== PAGE [[%s]] ===\n%s" % (page_id, text))
        used += len(text)

    messages = [{"role": "system", "content": ANSWER_SYSTEM}]
    messages += [{"role": m["role"], "content": m["content"]} for m in history]
    messages.append({
        "role": "user",
        "content": "WIKI PAGES:\n\n%s\n\nQUESTION: %s" % ("\n\n".join(context) or "(no relevant pages found)", question),
    })
    return {"answer": llm.chat(messages), "pages": chosen}


def save_synthesis(question, answer_text):
    title = question.strip().rstrip("?")[:90] or "Saved answer"
    path = wiki.page_path("synthesis", "%s-%s" % (wiki.today(), wiki.slugify(title)[:60]))
    sources = sorted(set(m.group(1).strip() for m in wiki.LINK_RE.finditer(answer_text)))
    meta = {
        "type": "synthesis",
        "title": title,
        "summary": "Saved answer: %s" % question.strip()[:200],
        "sources": sources,
        "created": wiki.today(),
        "updated": wiki.today(),
    }
    body = "# %s\n\n**Question:** %s\n\n%s\n" % (title, question.strip(), answer_text.strip())
    wiki.write_page(path, meta, body)
    wiki.rebuild_index()
    wiki.append_log("query", title, "Filed answer as [[%s]]" % wiki.rel(path))
    return wiki.rel(path)
