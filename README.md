# PM Second Brain (LLM Wiki)

A Karpathy-style [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) built from Read AI meeting transcripts.
Instead of searching raw transcripts on every question (RAG), the LLM reads each meeting once and folds it into linked
markdown pages for projects, people, topics and meetings. Chat answers come from those compiled pages, and the
knowledge graph is drawn from the `[[links]]` between them.

See [`AGENTS.md`](AGENTS.md) for the wiki schema and conventions, and [`docs/WORKLOG.md`](docs/WORKLOG.md) for how this was built.

## Setup

Requires Python 3.8+ and no third-party packages.

```bash
cp .env.example .env        # fill in OPENAI_API_KEY, GMAIL_USER, GMAIL_PASS
python3 brain.py sync       # pull Read AI emails from Gmail and compile them into wiki/
python3 brain.py serve      # chat + graph UI at http://127.0.0.1:8765
```

## Commands

| command | what it does |
|---|---|
| `python3 brain.py fetch [--limit N]` | pull Read AI emails from Gmail (IMAP) into `raw/meetings/` |
| `python3 brain.py ingest [--limit N]` | compile new or changed raw files into `wiki/` |
| `python3 brain.py sync` | fetch, then ingest |
| `python3 brain.py serve [--port 8765]` | local chat, graph and page preview UI |
| `python3 brain.py lint` | report broken links and orphan pages |
| `python3 brain.py readai-setup` / `readai-login` / `readai-fetch` | optional Read AI API connection for full transcripts |

Transcripts can also be added by hand under `raw/<Project Name>/`; the folder name is used as a project hint.

## Layout

```
brain.py        CLI entry point
brain/          fetch (Gmail, Read AI), ingest, chat, graph, lint, web server
web/index.html  chat + vis-network graph UI
AGENTS.md       wiki schema the LLM follows
raw/            immutable sources (git-ignored)
wiki/           LLM-compiled pages (git-ignored)
```

`raw/`, `wiki/`, `.env` and `.readai.json` are not committed because they contain meeting content and credentials.
