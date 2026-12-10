"""Structural health check: broken links, orphans, missing summaries, open action items."""
import re

from . import wiki

OPEN_TASK = re.compile(r"^- \[ \] (.+)$", re.M)


def lint(log=print):
    lookup = wiki.page_lookup()
    inbound = {wiki.rel(p): 0 for p in wiki.iter_pages()}
    broken, missing_summary, open_tasks = [], [], 0

    for path in wiki.iter_pages():
        meta, body = wiki.read_page(path)
        if not meta.get("summary"):
            missing_summary.append(wiki.rel(path))
        if meta.get("type") == "meeting":
            open_tasks += len(OPEN_TASK.findall(body))
        for target in wiki.outgoing_links(body):
            target_path = wiki.resolve(target, lookup)
            if not target_path:
                broken.append((wiki.rel(path), target))
            elif target_path != path:
                inbound[wiki.rel(target_path)] += 1

    orphans = sorted(page for page, count in inbound.items() if count == 0)
    lines = ["Pages: %d" % len(inbound), "Open action items in meetings: %d" % open_tasks]
    lines.append("Broken links (%d):" % len(broken))
    lines += ["  %s -> [[%s]]" % b for b in broken[:50]]
    lines.append("Orphan pages (%d):" % len(orphans))
    lines += ["  %s" % o for o in orphans[:50]]
    lines.append("Pages missing summary (%d):" % len(missing_summary))
    lines += ["  %s" % m for m in missing_summary[:50]]
    for line in lines:
        log(line)
    wiki.append_log("lint", "structural check", "%d broken links, %d orphans" % (len(broken), len(orphans)))
    return {"broken": broken, "orphans": orphans, "missing_summary": missing_summary}
