"""Compile raw transcripts into the wiki: meeting pages + project / person / topic pages."""
import fcntl
import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import llm, wiki
from .config import RAW, WIKI, env

LEDGER = WIKI / ".ingested.json"
SOURCE_EXTENSIONS = {".md", ".txt", ".vtt", ".srt"}
CHUNK_CHARS = 60000
IGNORED_PEOPLE = re.compile(
    r"^(unknown|speaker\s*\d*|(meeting\s+)?participants?\s*\d*|read ai|note ?taker|host|everyone|team|the team)$", re.I
)

EXTRACT_SYSTEM = """You are the knowledge compiler for a project manager's second brain.
You read one meeting transcript or recap and extract the durable knowledge a successor PM would need.

Rules:
- Be specific and factual: names, numbers, dates, commitments, reasons. No fluff.
- Reuse the canonical names from KNOWN ENTITIES when they refer to the same project, person or topic.
- "project" is the single project/client/product this meeting is mainly about. Only reuse a known project name if this
  meeting is clearly about that same project; a meeting series with a different title (e.g. a client discussion or
  another team's DSM) is usually a different project and should get its own name. For recurring team meetings
  (standups, DSMs) that cover many workstreams, use the team/program name as the project and put each workstream in topics.
  Use "General" only if truly none.
- Topics are 2-8 durable subjects (features, systems, models, workstreams, clients, vendors, processes), not generic words.
  Use stable, reusable names (e.g. "YOLO model", "DSS integration") so the same topic is recognised across meetings.
- Participants: include everyone named as speaking, owning an action item, or being discussed. Use full names when known.
- The source may be a Read AI recap (summary, chapters, action items, key questions, talk time) rather than a transcript.
- Do not invent facts. Leave fields empty when unknown.
- Set is_meeting=false for marketing, onboarding or other non-meeting emails.

Return JSON:
{
  "is_meeting": true,
  "title": "short meeting title",
  "date": "YYYY-MM-DD or empty",
  "project": "project name",
  "summary": "2-4 sentence summary of what happened and why it matters",
  "key_points": ["..."],
  "participants": [{"name": "", "role": "", "contributions": ["what they said, asked, argued or committed to"]}],
  "decisions": [{"decision": "", "rationale": "", "owner": ""}],
  "action_items": [{"task": "", "owner": "", "due": ""}],
  "topics": [{"name": "", "notes": "what was said about it in this meeting"}],
  "risks": ["..."],
  "open_questions": ["..."],
  "project_update": "what changed for the project: status, scope, timeline, budget, blockers"
}"""

MERGE_SYSTEM = """You merge several partial extractions of the same long meeting into one extraction.
Deduplicate, keep every distinct fact, and return the same JSON schema."""

PAGE_SECTIONS = {
    "project": "Overview, Current Status, Goals & Scope, Key Decisions, Open Action Items, Risks & Blockers, Open Questions, Key People, History & Changes",
    "person": "Role, Projects, Responsibilities & Commitments, Open Action Items, Views & Working Style, History & Changes",
    "topic": "Overview, Current State, Key Points, Decisions, Open Questions, History & Changes",
}

UPDATE_SYSTEM = """You maintain one page of a project manager's second-brain wiki (Obsidian markdown).
Merge the NEW FACTS into the EXISTING PAGE so the page always reflects the current, complete state of knowledge.

Rules:
- Keep all prior information that is still valid. Never drop facts just because they are old.
- When new facts supersede or contradict old ones, update the current state AND record the change under
  "## History & Changes" as "- YYYY-MM-DD: <what changed> (source link)".
- Mark completed action items as done when the new facts say so.
- Cite meetings with the exact wiki links provided, e.g. [[meetings/2026-01-05-kickoff|Kickoff]].
- Link people, projects and topics using ONLY the exact wiki links listed under AVAILABLE LINKS.
- Use these sections (omit empty ones): {sections}
- Do not include a top-level "# Title", a "Related" section, or YAML frontmatter.

Return JSON: {{"summary": "one-line description of this page for the index", "body": "markdown"}}"""


def _known_entities():
    known = {}
    for kind in ("project", "person", "topic"):
        folder = WIKI / wiki.FOLDERS[kind]
        names = []
        if folder.exists():
            for path in sorted(folder.glob("*.md")):
                meta, _ = wiki.read_page(path)
                names.append(meta.get("title") or path.stem)
        known[kind] = names
    return known


def _chunks(text):
    if len(text) <= CHUNK_CHARS:
        return [text]
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            cut = text.rfind("\n", start + CHUNK_CHARS // 2, end)
            end = cut if cut != -1 else end
        chunks.append(text[start:end])
        start = end
    return chunks


def _series_project(title):
    """Project used by earlier meetings with the same title, so a recurring series stays together."""
    folder = WIKI / wiki.FOLDERS["meeting"]
    if not title or not folder.exists():
        return ""
    for path in sorted(folder.glob("*.md"), reverse=True):
        meta, _ = wiki.read_page(path)
        if str(meta.get("title", "")).strip().lower() == title.strip().lower() and meta.get("project"):
            return meta["project"]
    return ""


def extract(text, raw_meta, project_hint, log=print):
    known = _known_entities()
    header = "KNOWN ENTITIES:\n%s\n\nSOURCE METADATA:\n%s\n" % (
        json.dumps(known, ensure_ascii=False),
        json.dumps({k: v for k, v in raw_meta.items() if k != "body"}, ensure_ascii=False),
    )
    series = _series_project(raw_meta.get("title", ""))
    if project_hint:
        header += "\nThe file is filed under the project folder: %s\n" % project_hint
    elif series:
        header += "\nEarlier meetings in this series (same title) were filed under project: %s. Use it.\n" % series
    elif raw_meta.get("title"):
        header += (
            "\nThis is the first meeting of the series '%s'. Decide its project from the content; "
            "do not merge it into an unrelated known project.\n" % raw_meta["title"]
        )

    chunks = _chunks(text)
    partials = []
    for i, chunk in enumerate(chunks, 1):
        if len(chunks) > 1:
            log("  extracting part %d/%d" % (i, len(chunks)))
        part_note = "\n(Part %d of %d of the transcript)\n" % (i, len(chunks)) if len(chunks) > 1 else ""
        partials.append(llm.chat(
            [
                {"role": "system", "content": EXTRACT_SYSTEM},
                {"role": "user", "content": header + part_note + "\nTRANSCRIPT:\n" + chunk},
            ],
            json_mode=True,
        ))
    if len(partials) == 1:
        return partials[0]
    return llm.chat(
        [
            {"role": "system", "content": MERGE_SYSTEM},
            {"role": "user", "content": json.dumps(partials, ensure_ascii=False)},
        ],
        json_mode=True,
    )


def _entity_path(kind, name, lookups):
    lookup = lookups[kind]
    path = lookup.get(name.strip().lower()) or lookup.get(wiki.slugify(name))
    if not path:
        path = wiki.page_path(kind, wiki.slugify(name))
        lookup[name.strip().lower()] = path
        lookup[wiki.slugify(name)] = path
    return path


def _bullets(items):
    return "\n".join("- %s" % i for i in items if i) or ""


def _render_meeting(ext, raw_rel, raw_meta, links):
    def owner(name):
        return links["person"].get((name or "").strip().lower(), name or "")

    lines = ["# %s" % ext["title"], ""]
    info = ["**Date:** %s" % ext["date"]]
    if links["project_link"]:
        info.append("**Project:** %s" % links["project_link"])
    info.append("**Source:** `raw/%s`" % raw_rel)
    if raw_meta.get("report_url"):
        info.append("[Read AI report](%s)" % raw_meta["report_url"])
    lines += [" · ".join(info), "", "## Summary", "", ext.get("summary", ""), ""]

    if ext.get("key_points"):
        lines += ["## Key Points", "", _bullets(ext["key_points"]), ""]
    if ext.get("participants"):
        lines += ["## Participants", ""]
        for p in ext["participants"]:
            role = " — %s" % p["role"] if p.get("role") else ""
            lines.append("- %s%s" % (owner(p.get("name")), role))
            for c in p.get("contributions") or []:
                lines.append("  - %s" % c)
        lines.append("")
    if ext.get("decisions"):
        lines += ["## Decisions", ""]
        for d in ext["decisions"]:
            text = "- **%s**" % d.get("decision", "")
            if d.get("rationale"):
                text += " — %s" % d["rationale"]
            if d.get("owner"):
                text += " (owner: %s)" % owner(d["owner"])
            lines.append(text)
        lines.append("")
    if ext.get("action_items"):
        lines += ["## Action Items", ""]
        for a in ext["action_items"]:
            text = "- [ ] %s" % a.get("task", "")
            if a.get("owner"):
                text += " — %s" % owner(a["owner"])
            if a.get("due"):
                text += " (due %s)" % a["due"]
            lines.append(text)
        lines.append("")
    if ext.get("topics"):
        lines += ["## Topics", ""]
        for t in ext["topics"]:
            link = links["topic"].get(t.get("name", "").strip().lower(), t.get("name", ""))
            lines.append("- %s — %s" % (link, t.get("notes", "")))
        lines.append("")
    if ext.get("risks"):
        lines += ["## Risks", "", _bullets(ext["risks"]), ""]
    if ext.get("open_questions"):
        lines += ["## Open Questions", "", _bullets(ext["open_questions"]), ""]
    return "\n".join(lines)


def _update_entity(kind, path, name, facts, available_links, meeting_rel, related):
    existing_meta, existing_body = wiki.read_page(path) if path.exists() else ({}, "")
    existing_body = re.split(r"\n## Related\n", existing_body)[0]
    existing_body = re.sub(r"^# .*\n", "", existing_body).strip()

    result = llm.chat(
        [
            {"role": "system", "content": UPDATE_SYSTEM.format(sections=PAGE_SECTIONS[kind])},
            {"role": "user", "content": (
                "PAGE TYPE: %s\nPAGE TITLE: %s\n\nAVAILABLE LINKS:\n%s\n\nEXISTING PAGE:\n%s\n\nNEW FACTS:\n%s"
                % (kind, name, "\n".join(available_links), existing_body or "(new page)", facts)
            )},
        ],
        json_mode=True,
    )
    body = re.split(r"\n#+ Related\s*\n", result.get("body", ""))[0].strip()

    sources = list(existing_meta.get("sources") or [])
    if meeting_rel not in sources:
        sources.append(meeting_rel)
    related_all = list(existing_meta.get("related") or [])
    for r in related:
        if r not in related_all and r != wiki.rel(path):
            related_all.append(r)
    aliases = list(existing_meta.get("aliases") or [])
    title = existing_meta.get("title") or name
    if name != title and name not in aliases:
        aliases.append(name)

    meta = {
        "type": kind,
        "title": title,
        "summary": result.get("summary") or existing_meta.get("summary", ""),
        "aliases": aliases,
        "sources": sources,
        "related": related_all,
        "created": existing_meta.get("created") or wiki.today(),
        "updated": wiki.today(),
    }
    related_lines = ["- [[%s]]" % r for r in related_all] + ["- [[%s]]" % s for s in sources if s not in related_all]
    wiki.write_page(path, meta, "# %s\n\n%s\n\n## Related\n\n%s\n" % (title, body, "\n".join(related_lines)))


def _facts_for(kind, name, ext, meeting_link, links):
    lines = ["Meeting: %s on %s" % (meeting_link, ext["date"])]
    if links["project_link"]:
        lines.append("Project: %s" % links["project_link"])
    if kind == "project":
        lines.append("Meeting summary: %s" % ext.get("summary", ""))
        if ext.get("project_update"):
            lines.append("Project update: %s" % ext["project_update"])
        for key in ("key_points", "decisions", "action_items", "risks", "open_questions"):
            if ext.get(key):
                lines.append("%s: %s" % (key, json.dumps(ext[key], ensure_ascii=False)))
        lines.append("Participants: %s" % ", ".join(p.get("name", "") for p in ext.get("participants") or []))
    elif kind == "person":
        me = name.strip().lower()
        for p in ext.get("participants") or []:
            if p.get("name", "").strip().lower() == me:
                lines.append("Role: %s" % p.get("role", ""))
                lines.append("Contributions: %s" % json.dumps(p.get("contributions") or [], ensure_ascii=False))
        owned = [a for a in ext.get("action_items") or [] if a.get("owner", "").strip().lower() == me]
        decided = [d for d in ext.get("decisions") or [] if d.get("owner", "").strip().lower() == me]
        if owned:
            lines.append("Action items owned: %s" % json.dumps(owned, ensure_ascii=False))
        if decided:
            lines.append("Decisions owned: %s" % json.dumps(decided, ensure_ascii=False))
        lines.append("Meeting summary (context): %s" % ext.get("summary", ""))
    else:
        for t in ext.get("topics") or []:
            if t.get("name", "").strip().lower() == name.strip().lower():
                lines.append("Discussion: %s" % t.get("notes", ""))
        related = [d for d in ext.get("decisions") or [] if name.lower() in json.dumps(d).lower()]
        if related:
            lines.append("Related decisions: %s" % json.dumps(related, ensure_ascii=False))
        lines.append("Meeting summary (context): %s" % ext.get("summary", ""))
    return "\n".join(lines)


def ingest_file(path, ledger, log=print):
    raw_rel = path.relative_to(RAW).as_posix()
    text = path.read_text(encoding="utf-8", errors="replace")
    raw_meta, body = wiki.parse_frontmatter(text)
    parts = path.relative_to(RAW).parts
    project_hint = parts[0] if len(parts) > 1 and parts[0].lower() not in ("meetings", "inbox") else ""

    log("Ingesting %s" % raw_rel)
    ext = extract(body, raw_meta, project_hint, log=log)
    if not ext.get("is_meeting", True):
        log("  skipped (not a meeting)")
        wiki.append_log("skip", raw_rel, "Not a meeting.")
        return None

    ext["title"] = ext.get("title") or raw_meta.get("title") or path.stem
    ext["date"] = ext.get("date") or raw_meta.get("date") or wiki.today()
    project_name = (ext.get("project") or project_hint or "General").strip()

    lookups = {k: wiki.entity_lookup(k) for k in ("project", "person", "topic")}
    previous = ledger.get(raw_rel, {}).get("page")
    meeting_path = WIKI / (previous + ".md") if previous else wiki.page_path(
        "meeting", "%s-%s" % (ext["date"], wiki.slugify(ext["title"])[:60])
    )
    n = 2
    while not previous and meeting_path.exists():
        meeting_path = wiki.page_path("meeting", "%s-%s-%d" % (ext["date"], wiki.slugify(ext["title"])[:60], n))
        n += 1
    meeting_rel = wiki.rel(meeting_path)
    meeting_link = wiki.wikilink(meeting_path, ext["title"])

    project_path = _entity_path("project", project_name, lookups)
    entities = {project_path: ("project", project_name)}
    links = {"person": {}, "topic": {}, "project_link": wiki.wikilink(project_path, project_name)}
    for p in ext.get("participants") or []:
        name = (p.get("name") or "").strip()
        if name and not IGNORED_PEOPLE.match(name):
            pp = _entity_path("person", name, lookups)
            entities.setdefault(pp, ("person", name))
            links["person"][name.lower()] = wiki.wikilink(pp, name)
    for t in ext.get("topics") or []:
        name = (t.get("name") or "").strip()
        if name:
            tp = _entity_path("topic", name, lookups)
            entities.setdefault(tp, ("topic", name))
            links["topic"][name.lower()] = wiki.wikilink(tp, name)

    meeting_meta = {
        "type": "meeting",
        "title": ext["title"],
        "date": ext["date"],
        "project": project_name,
        "summary": (ext.get("summary") or "").split("\n")[0][:300],
        "source_file": "raw/" + raw_rel,
        "report_url": raw_meta.get("report_url", ""),
        "updated": wiki.today(),
    }
    wiki.write_page(meeting_path, meeting_meta, _render_meeting(ext, raw_rel, raw_meta, links))

    available = [meeting_link, links["project_link"]] + list(links["person"].values()) + list(links["topic"].values())
    people_rels = [wiki.rel(p) for p, (k, _) in entities.items() if k == "person"]
    topic_rels = [wiki.rel(p) for p, (k, _) in entities.items() if k == "topic"]
    project_rel = wiki.rel(project_path)

    def related_for(kind):
        if kind == "project":
            return people_rels + topic_rels
        if kind == "person":
            return [project_rel]
        return [project_rel]

    workers = int(env("INGEST_WORKERS", "4"))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(
                _update_entity, kind, epath, name,
                _facts_for(kind, name, ext, meeting_link, links),
                available, meeting_rel, related_for(kind),
            )
            for epath, (kind, name) in entities.items()
        ]
        for f in futures:
            f.result()

    touched = [meeting_rel] + [wiki.rel(p) for p in entities]
    wiki.append_log(
        "ingest", ext["title"],
        "Source: raw/%s\nPages touched (%d): %s" % (raw_rel, len(touched), ", ".join("[[%s]]" % t for t in touched)),
    )
    log("  -> %s (+%d entity pages)" % (meeting_rel, len(entities)))
    return meeting_rel


def pending_sources():
    ledger = wiki.load_json(LEDGER, {})
    result = []
    if not RAW.exists():
        return result, ledger
    for path in sorted(RAW.rglob("*")):
        rel_parts = path.relative_to(RAW).parts
        if not path.is_file() or path.suffix.lower() not in SOURCE_EXTENSIONS:
            continue
        if any(part.startswith(".") for part in rel_parts) or "assets" in rel_parts:
            continue
        digest = wiki.sha256(path.read_text(encoding="utf-8", errors="replace"))
        if ledger.get(path.relative_to(RAW).as_posix(), {}).get("sha") != digest:
            result.append((path, digest))
    result.sort(key=lambda item: item[0].name)
    return result, ledger


def is_running():
    lock_path = WIKI / ".ingest.lock"
    if not lock_path.exists():
        return False
    with open(str(lock_path), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(lock, fcntl.LOCK_UN)
        return False


def ingest_all(limit=None, log=print):
    WIKI.mkdir(parents=True, exist_ok=True)
    with open(str(WIKI / ".ingest.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Another ingest is already running; wait for it to finish.")
        return _ingest_all(limit, log)


def _ingest_all(limit, log):
    todo, ledger = pending_sources()
    if limit:
        todo = todo[:limit]
    log("%d source(s) to ingest" % len(todo))
    done = 0
    for path, digest in todo:
        try:
            page = ingest_file(path, ledger, log=log)
        except Exception as e:
            log("  FAILED %s: %s" % (path.name, e))
            continue
        ledger[path.relative_to(RAW).as_posix()] = {"sha": digest, "page": page, "ingested": wiki.today()}
        wiki.save_json(LEDGER, ledger)
        wiki.rebuild_index()
        done += 1
    wiki.rebuild_index()
    log("Ingested %d source(s)" % done)
    return done
