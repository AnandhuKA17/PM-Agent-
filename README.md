# PM Agent

A web app for running several Taiga projects from one place. It turns a standup — even one that covers more than one project — into reviewed Taiga updates and a status email for the account manager, and gives the team a place to raise blockers at any time.

Roles:

- **PM admin** assigns roles and sees every project the Taiga account can open.
- **Project manager** reviews proposals, manages members, and sees every project.
- **Account manager** can view every project. The same person receives the status email.
- **Developer** can report blockers and create tasks on the projects they belong to.

How it works:

1. Read.ai emails a recap after the Google Meet standup. The app finds it in the PM's Gmail (every 10 minutes on weekdays, or with **Check inbox now**).
2. The agent reads the recap together with every active project's Taiga board and proposes changes, each tagged with a project: new tasks, status or assignee updates, blocked flags, comments, and one status email for the account manager. If it cannot tell which project something belongs to, the review screen asks you to choose.
3. The PM reviews the proposal in the app, edits or switches off anything, and presses **Apply**. Taiga changes are made first; the email goes out last and lists what was actually changed.
4. Anyone on the team can sign in with Google and report a blocker, optionally naming the project and task. The agent proposes marking the task blocked, a comment, a follow-up task, and an escalation email for high or critical blockers. A project manager can also draft an escalation email later. These wait for review before anything is posted to Taiga.
5. Projects are loaded from the Taiga account in `.env`. Every project that login can open is listed; there is no project id to configure. From a project page you can create a task and assign it, or add and remove members.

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

Sign-in uses the Desktop OAuth client in `GOOGLE_OAUTH_CLIENT`. Emails in `PM_ADMINS` start as administrators. Assign project managers and the account manager from the People page. Developers only see projects they belong to in Taiga. Anyone else in `PM_ALLOWED_DOMAIN` who is not on a project gets a no-access page.

For frontend development, run the backend as above and `npm run dev` in `frontend/`, then open http://localhost:5173. API and sign-in requests are proxied to port 8765.

## Tests

```bash
cd backend && ../.venv/bin/python -m unittest discover -s tests -t .
```
