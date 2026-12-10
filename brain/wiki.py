import datetime
import hashlib
import json
import re
import threading
from collections import defaultdict

from .config import WIKI

FOLDERS = {
    "project": "projects",
    "meeting": "meetings",
    "person": "people",
    "topic": "topics",
    "synthesis": "syntheses",
}
SECTION_TITLES = [
    ("project", "Projects"),
    ("meeting", "Meetings"),
    ("person", "People"),
    ("topic", "Topics"),
    ("synthesis", "Syntheses"),
]
LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")

_log_lock = threading.Lock()


def today():
    return datetime.date.today().isoformat()


def slugify(text):
    text = re.sub(r"[^\w\s-]", "", (text or "").lower()).strip()
    text = re.sub(r"[\s_-]+", "-", text).strip("-")
    return text[:80] or "untitled"


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def parse_frontmatter(text):
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            meta = {}
            for line in text[4:end].splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                value = value.strip()
                try:
                    meta[key.strip()] = json.loads(value)
                except ValueError:
                    meta[key.strip()] = value
            return meta, text[end + 4:].lstrip("\n")
    return {}, text


def read_page(path):
    return parse_frontmatter(path.read_text(encoding="utf-8"))


def write_page(path, meta, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["---"]
    lines += ["%s: %s" % (k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()]
    lines += ["---", ""]
    path.write_text("\n".join(lines) + body.strip() + "\n", encoding="utf-8")


def page_path(kind, slug):
    return WIKI / FOLDERS[kind] / (slug + ".md")


def rel(path):
    return path.relative_to(WIKI).with_suffix("").as_posix()


def wikilink(path, title):
    return "[[%s|%s]]" % (rel(path), title)


def iter_pages():
    if not WIKI.exists():
        return []
    return sorted(
        p for p in WIKI.rglob("*.md")
        if not any(part.startswith((".", "_")) for part in p.relative_to(WIKI).parts)
        and p.name not in ("index.md", "log.md")
    )


def entity_lookup(kind):
    """Map lowercase title / alias / slug -> page path for one entity type."""
    lookup = {}
    folder = WIKI / FOLDERS[kind]
    if not folder.exists():
        return lookup
    for path in folder.glob("*.md"):
        meta, _ = read_page(path)
        names = [path.stem, meta.get("title", "")] + list(meta.get("aliases") or [])
        for name in names:
            if name:
                lookup[name.strip().lower()] = path
                lookup[slugify(name)] = path
    return lookup


def page_lookup():
    """Resolve any link target (rel path, stem or title) to a page path."""
    lookup = {}
    for path in iter_pages():
        meta, _ = read_page(path)
        lookup.setdefault(path.stem.lower(), path)
        if meta.get("title"):
            lookup.setdefault(str(meta["title"]).lower(), path)
        for alias in meta.get("aliases") or []:
            lookup.setdefault(str(alias).lower(), path)
    for path in iter_pages():
        lookup[rel(path).lower()] = path
    return lookup


def resolve(target, lookup=None):
    lookup = lookup if lookup is not None else page_lookup()
    target = (target or "").strip().lower()
    if target.endswith(".md"):
        target = target[:-3]
    return lookup.get(target) or lookup.get(target.split("/")[-1])


def rebuild_index():
    groups = defaultdict(list)
    for path in iter_pages():
        meta, _ = read_page(path)
        groups[meta.get("type", "other")].append((path, meta))

    lines = [
        "# Index",
        "",
        "Catalog of every page in the second brain. Updated automatically on every ingest.",
        "",
    ]
    for kind, heading in SECTION_TITLES + [("other", "Other")]:
        items = groups.get(kind)
        if not items:
            continue
        if kind == "meeting":
            items.sort(key=lambda item: str(item[1].get("date", "")), reverse=True)
        else:
            items.sort(key=lambda item: str(item[1].get("title", item[0].stem)).lower())
        lines += ["## %s (%d)" % (heading, len(items)), ""]
        for path, meta in items:
            title = meta.get("title") or path.stem
            extra = []
            if meta.get("date"):
                extra.append(str(meta["date"]))
            if meta.get("project"):
                extra.append("project: %s" % meta["project"])
            if meta.get("sources"):
                extra.append("%d sources" % len(meta["sources"]))
            suffix = " (%s)" % ", ".join(extra) if extra else ""
            lines.append("- %s — %s%s" % (wikilink(path, title), meta.get("summary", ""), suffix))
        lines.append("")
    WIKI.mkdir(parents=True, exist_ok=True)
    (WIKI / "index.md").write_text("\n".join(lines), encoding="utf-8")


def append_log(kind, title, details=""):
    path = WIKI / "log.md"
    with _log_lock:
        WIKI.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("# Log\n\nAppend-only record of operations on the wiki.\n\n", encoding="utf-8")
        entry = "## [%s] %s | %s\n" % (today(), kind, title)
        if details:
            entry += details.strip() + "\n"
        with path.open("a", encoding="utf-8") as f:
            f.write(entry + "\n")


def outgoing_links(body):
    return [m.group(1).strip() for m in LINK_RE.finditer(body)]


def build_graph():
    lookup = page_lookup()
    nodes, edges, seen = {}, [], set()
    for path in iter_pages():
        meta, body = read_page(path)
        node_id = rel(path)
        nodes[node_id] = {
            "id": node_id,
            "label": meta.get("title") or path.stem,
            "type": meta.get("type", "other"),
            "summary": meta.get("summary", ""),
            "degree": 0,
        }
        for target in outgoing_links(body):
            target_path = resolve(target, lookup)
            if not target_path or target_path == path:
                continue
            pair = tuple(sorted((node_id, rel(target_path))))
            if pair not in seen:
                seen.add(pair)
                edges.append({"from": pair[0], "to": pair[1]})
    for edge in edges:
        for end in (edge["from"], edge["to"]):
            if end in nodes:
                nodes[end]["degree"] += 1
    return {"nodes": list(nodes.values()), "edges": edges}
