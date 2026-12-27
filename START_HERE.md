# START HERE: handoff checklist

This folder is a complete codebase for the Twiggy Genie brief. **It was written but never installed or run**, so
the first job is to run the tests and fix anything environment-specific. The order below gets you to a
gradeable submission fastest.

## 0. Repo rule (important)
The brief needs a **new public GitHub repo created after the brief unlocks**. Create a fresh repo, copy these
files in, and commit. Don't reuse an older repo.

```bash
git init && git add . && git commit -m "Twiggy Genie: commerce API, MCP server, Genie agent"
git branch -M main && git remote add origin https://github.com/<you>/twiggy-genie.git && git push -u origin main
```

## 1. Local run (about 15 min)
```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest                                               # guardrails, confirmation id, MCP-over-HTTP, policy (no LLM needed)
cp .env.example .env                                 # put a Gemini key (aistudio.google.com) in LLM_API_KEY
uvicorn app.main:app --reload --port 8000            # open http://localhost:8000
```
If a test fails, it's most likely an MCP SDK version difference in `app/mcp_server.py` (FastMCP constructor
kwargs). `requirements.txt` pins `mcp>=1.13,<2`.

## 2. Deploy (about 20 min)
Neon Postgres (free), then Render → New → Blueprint → this repo (`render.yaml`). Set `DATABASE_URL` and `LLM_API_KEY`.
Check `https://<app>/healthz`. Put the URLs at the top of README.md.

## 3. Prove MCP works from a real client (graded)
`npx @modelcontextprotocol/inspector` → Streamable HTTP → `https://<app>/mcp` with the header
`Authorization: Bearer <token from /api/eval/token>`. Run `get_menu R001`, `add_to_cart D0001`, and
`place_order` with a fake id (expect a refusal). Save a screenshot to `docs/mcp-inspector.png`.

## 4. Evals (graded; also the source for walkthrough Q3)
```bash
python -m evals.run_evals --base-url https://<app> --extra
```
- Paste `evals/results/latest.md` into README → Results.
- **Log at least one real failure in EVAL_NOTES.md as it happens**, then fix it, re-run, and commit both runs.

## 5. Walkthrough
Read `docs/WALKTHROUGH.md`. It has the answers to the three questions the evaluators ask, with file pointers and a demo script.

## What maps to which score
| Area | Where |
|---|---|
| MCP server (20) | `app/mcp_server.py`, `tests/test_mcp.py` |
| Commerce API (15) | `app/services/*`, `app/api/routes.py` |
| Agent quality (20) | `app/agent/*`, `web/` |
| Guardrails (15) | `app/services/guardrails.py`, `orders.py`, `sanitize.py`, `tests/test_guardrails.py`, `tests/test_confirmation.py` |
| Evals (10) | `evals/run_evals.py`, README results, EVAL_NOTES.md |
| Engineering (10) | README, ARCHITECTURE.md, tests, Dockerfile/render.yaml, CI workflow |
| Auth & data model (10) | `app/models.py`, `app/security.py`, isolation tests |
| Bonus | streaming trace, preference memory, live tracking (SSE), voice, Hinglish |
