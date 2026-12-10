# PM Second Brain — wiki schema

This repo is a Karpathy-style LLM Wiki built from meeting transcripts (mostly Read AI) across many projects.
The LLM compiles knowledge once at ingest time and keeps it current; chat answers come from the compiled wiki, not from re-searching raw transcripts.

## Layers

- `raw/` — immutable sources. Never edit. `raw/meetings/` is filled by the Gmail fetcher; `raw/<Project Name>/...` holds manually added transcripts (the folder name is used as a project hint).
- `wiki/` — LLM-owned markdown (Obsidian-compatible). Humans read it; the LLM writes it.
- `brain/` — the ingest / chat / graph code. `AGENTS.md` (this file) — conventions.

## Page types (`wiki/<folder>/<slug>.md`)

| type | folder | purpose |
|---|---|---|
| meeting | `meetings/` | one page per meeting: summary, participants, decisions, action items, topics, risks |
| project | `projects/` | current status, scope, decisions, open actions, risks, people, history of changes |
| person | `people/` | role, projects, commitments, open actions, views |
| topic | `topics/` | durable subjects (features, systems, clients, vendors) across meetings |
| synthesis | `syntheses/` | chat answers filed back into the wiki |

Every page has JSON-valued YAML frontmatter: `type`, `title`, `summary` (one line, used by `index.md`), plus `sources`, `related`, `aliases`, `created`, `updated` for entities.

## Conventions

- Links use `[[folder/slug|Title]]`. Every entity page ends with a `## Related` section that the code regenerates.
- When new facts contradict old ones: update the current state and add a dated line under `## History & Changes` citing the meeting.
- Never drop still-valid facts. Never invent facts.
- `wiki/index.md` is regenerated after every ingest; `wiki/log.md` is append-only with `## [YYYY-MM-DD] <op> | <title>` entries.
- `wiki/.ingested.json` tracks the SHA-256 of each ingested raw file, so changed files are re-ingested and unchanged ones are skipped.

## Operations

- `python3 brain.py fetch` / `ingest` / `sync` / `serve` / `lint`
- When asked to answer from the brain inside Cursor: read `wiki/index.md` first, then open the relevant pages, cite with wiki links.
