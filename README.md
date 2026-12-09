# PM Agent

A web app that turns the daily standup into Taiga updates and a status email for the account manager, and gives the team a place to raise blockers at any time.

How it works:

1. Read.ai emails a recap after the Google Meet standup. The app finds it in the PM's Gmail (every 10 minutes on weekdays, or with **Check inbox now**).
2. The agent reads the recap together with the live Taiga board and proposes changes: new tasks, status or assignee updates, blocked flags, comments, and the status email for the account manager.
3. The PM reviews the proposal in the app, edits or switches off anything, and presses **Apply**. Taiga changes are made first; the email goes out last and lists what was actually changed.
4. Anyone on the team can sign in with Google and report a blocker. The agent proposes marking the task blocked, a comment, a follow-up task, and an escalation email for high or critical blockers. These also wait for the PM's approval.

## Layout

- `backend/`: FastAPI app, the LangGraph agent, and the Taiga and Gmail clients. Data is stored in SQLite under `data/`.
- `frontend/`: React (Vite) app. The production build is served by the backend.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env            # then fill in OpenAI, Taiga, and Google values

cd frontend && npm install && npm run build && cd ..

cd backend
../.venv/bin/python -m pm_agent auth     # once: connect the PM mailbox (Gmail read + send)
../.venv/bin/python -m pm_agent serve    # http://localhost:8765
```

Sign-in uses the Desktop OAuth client in `GOOGLE_OAUTH_CLIENT`. People listed in `PM_ADMINS` get the review queue, standups, and settings. Everyone else in `PM_ALLOWED_DOMAIN` can see the dashboard and report blockers.

For frontend development, run the backend as above and `npm run dev` in `frontend/`, then open http://localhost:5173. API and sign-in requests are proxied to port 8765.

## Tests

```bash
cd backend && ../.venv/bin/python -m unittest discover -s tests -t .
```
