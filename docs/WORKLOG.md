# Work log

How this project was built, request by request. Meeting content is not included here because the repository is public;
the wiki itself (`wiki/`) and the sources (`raw/`) stay on the local machine.

## 1. Research the idea

**Request:** look through Karpathy's LLM Wiki gist and the projects that implement it.

- The gist is a pattern rather than an app: an LLM compiles raw sources into a persistent, interlinked markdown wiki,
  instead of re-retrieving chunks on every question as RAG does.
- Three layers: `raw/` (immutable sources), `wiki/` (LLM-owned pages), and a schema file (`AGENTS.md`).
- Three operations: **ingest**, **query** (good answers are filed back as pages), and **lint**.

## 2. Decide what to build

**Request:** a "second brain" over many meeting transcripts across projects, with memory that works better than RAG,
a simple chat, and an Obsidian-style graph shown inside Cursor. Use an OpenAI key from `.env`.

Design:

- `raw/` holds transcripts; `wiki/` holds compiled pages (Obsidian-compatible).
- Page types: meeting, project, person, topic, synthesis (see `AGENTS.md`).
- New facts update existing pages; contradictions are recorded under `## History & Changes` with a date and source.

## 3. Pull Read AI meetings from Gmail

**Request:** use `GMAIL_USER` and `GMAIL_PASS` to pull Read AI transcripts.

- `brain/fetch_gmail.py` searches Gmail over IMAP (`from:read.ai` by default) and saves each meeting to `raw/meetings/`.
- Read AI recap emails embed their data as a Go map dump; `readai_recap()` turns it into clean markdown
  (summary, chapters, topics, action items, key questions, speakers).
- Pre-read reminders, welcome emails, "report is ready" teasers and duplicates are skipped and recorded in
  `raw/.fetched.json`, so each email is processed once.
- `GMAIL_PASS` must be a Google App Password with IMAP enabled.
- Recap emails don't contain the verbatim transcript, so `brain/readai.py` adds optional Read AI API commands
  (`readai-setup`, `readai-login`, `readai-fetch`) for full transcripts. This connection isn't working yet: the OAuth
  token exchange returned `invalid_client`.

## 4. Build it

**Request:** build it now.

- `brain/ingest.py`: one LLM call per transcript extracts JSON (project, participants, decisions, action items,
  topics, risks). The meeting page is rendered from that JSON, then one LLM call per affected project, person or topic
  page merges the new facts into it. `wiki/index.md` and `wiki/log.md` are rebuilt afterwards.
- `wiki/.ingested.json` stores the SHA-256 of each raw file, so only new or changed files are ingested.
- Entity names are matched against existing pages and aliases so the graph doesn't fill up with duplicates.
- `brain/chat.py`: reads `wiki/index.md`, picks up to 10 relevant pages, and answers only from them with wiki links.
  Answers can be saved to `wiki/syntheses/`.
- `brain/wiki.py` `build_graph()`: every page is a node and every `[[link]]` is an edge. No graph database.
- `brain/server.py` + `web/index.html`: local chat, vis-network graph and page preview at `http://127.0.0.1:8765`.
- `brain/lint.py`: reports broken links and orphan pages.

## 5. Configure `.env`

**Requests:** what goes in `.env`, fill it in, where the app password goes.

- `.env` was filled with every setting; the three secrets (`OPENAI_API_KEY`, `GMAIL_USER`, `GMAIL_PASS`) were added
  by the user. `.env.example` in this repo lists all settings.
- `.env` is re-read on every call, so edits apply without restarting the server.

## 6. First sync and fixes

**Request:** everything is done, do what is necessary.

- Gmail had 80 Read AI emails; 35 became meetings and 45 were skipped as reminders, welcome mail or duplicates.
- Two ingests ran at the same time and produced duplicate meeting pages. Fixes:
  - an ingest lock (`wiki/.ingest.lock`, `fcntl`) so a second ingest from the web app is refused;
  - 12 duplicate meeting pages merged and their links remapped (logged as a `cleanup` entry).
- A clean rebuild was started and then stopped at the user's request ("don't ingest more, use what we have");
  the complete wiki was restored.

Result: 147 pages from 35 meetings (2 projects, 22 people, about 80 topics, one page per meeting), no broken links.
Known flaws: two meetings filed under the wrong project, and 12 topics without incoming links.

## 7. Working chat and the graph

**Request:** a working chat, what to expect, and an explanation of graphs and nodes.

- Tested the chat with real questions. Fixed three UI issues: an "empty wiki" message drawn over the graph, a stale
  error in the status bar, and the graph zooming in too far when focusing on the pages behind an answer.
- Node colours: meetings blue, projects orange, people green, topics purple. Edges are the `[[links]]` between pages.

## 8. Why this beats RAG

**Requests:** why it works better than RAG, how to present it, examples where RAG fails, how the graph is created.

- RAG retrieves the top few chunks per question and forgets afterwards. The wiki connects facts once at ingest, and
  every later question benefits.
- Examples from the data: a person who appears in 28 of 35 meetings (RAG sees about 5 of them, while their person page
  holds everything); a metric that changes over time (the wiki keeps current state plus dated history); open versus
  closed action items; cross-project questions.
- A talk outline: problem, idea, live demo on the real meetings, comparison with search, honest limits.

## 9. How a transcript becomes the graph, and LLM call counts

**Requests:** walk through a transcript turning into the graph; how many times the LLM is called.

- Fetch, then hash check, then extraction (1 call per 60,000-character part, plus 1 merge call if split), then the
  meeting page (no call), then 1 call per touched project, person or topic page, then index, log and ledger (no call).
- About 9 calls per transcript on this data. A chat question makes exactly 2 calls.
- All calls go through `chat()` in `brain/llm.py` (`gpt-4o-mini` unless `OPENAI_MODEL` is set).

## 10. Add more meetings to show the graph updating

**Request:** ingest a few more meetings so the graph visibly changes.

- Gmail had nothing new: all 80 emails were already processed, and the Read AI API isn't connected.
- Four Read AI reports exported earlier (outside this repo) were converted with the fetcher's own `readai_recap()`
  so they match the existing raw format, and saved to `raw/meetings/`: an Aadhaar masking discussion, a bank DCAMs
  Aadhaar masking call, a monthly BU meeting, and a Team 3 standup.
- Graph before: 148 nodes, 445 edges.
- The ingest was interrupted after the first of the four; it added a new Aadhaar Masking project, its meeting page,
  one new person and three topics, and linked an existing person. Graph after: 155 nodes, 458 edges.
- The other three are still pending and will be picked up by the next `python3 brain.py ingest`.

## 11. Make the repo git-ready and push

**Request:** create a branch called "second branch", make the code git-ready, push it, and document every step.

- Branch name is `second-brain` (git branch names can't contain spaces; first pushed as `second-branch`, then
  renamed), pushed to `AnandhuKA17/PM-Agent-` as a separate history from the existing branches.
- Commits use the personal GitHub account and SSH key, set in this repo's local git config only.
- Only code and docs are committed. `.gitignore` excludes `.env`, `.readai.json`, `raw/`, `wiki/` and wiki backups.
- Added `README.md`, `.env.example` and this work log.
