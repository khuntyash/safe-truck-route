# Rules for Claude Code in this repo

- This is a take-home: React (Vite + TS) + Django 5.2 + DRF. How the app works and every design decision is in `README.md`; the exact risk rules, rounding, ranking and their test tables are in `docs/risk-logic.md`. If the code and `docs/risk-logic.md` disagree, ask before changing either.
- Work in small steps. After each step, show a diff summary and the exact command to verify it. Commands are for Git Bash on Windows.
- Never write real API keys anywhere. Keys come only from the `.env` file at the repo root. Commit only `.env.example` with placeholders. Never print or log a URL that contains the key; mask it as `key=***`. Never call `raise_for_status()` on a TomTom response.
- Backend services in `backend/planner/services/` are pure Python where possible (no Django imports in `risk.py`, `geo.py`, `checkpoints.py`, `hour_pick.py`, `heatmap.py`, `timeutil.py`; `test_purity.py` checks this).
- Every backend change needs pytest tests, and `cd backend && pytest -q` must pass.
- Keep the code simple enough for a junior developer to explain. Prefer a plain loop over a clever trick.
- Explain the code in simple English. The developer is not a native English speaker.
- No new dependencies unless they are needed and named. Use exact versions for frontend packages.

## Commands (Git Bash)
- Backend tests: `cd backend && ../.venv/Scripts/python -m pytest -q`
- Backend server: `cd backend && ../.venv/Scripts/python manage.py runserver`
- Frontend dev: `cd frontend && npm run dev` (port 5173, proxies `/api` to Django on 8000)
- Frontend checks: `cd frontend && npm run build && npm run lint`
- Real API checks (need the TomTom key in `.env`): `.venv/Scripts/python scripts/smoke_tomtom.py`, `.venv/Scripts/python scripts/smoke_openmeteo.py`, `.venv/Scripts/python scripts/try_plan.py`
