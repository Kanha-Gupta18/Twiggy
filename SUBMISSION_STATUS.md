# Submission status — 27 December 2026

## Included
- FastAPI commerce API, authenticated Streamable HTTP MCP endpoint, Genie web client and LLM tool-calling agent.
- All eight required MCP tools plus cart-edit and high-value confirmation helpers.
- Server-side allergen, diet, closed-restaurant, prompt-injection, confirmation-id, high-value and per-user isolation controls.
- Guardrail, confirmation, MCP and policy tests.
- Docker/Render deployment configuration, README, architecture notes and evaluation harness.

## Validation truth
- Local server startup, web UI, REST token endpoint and MCP transport/tool discovery/calls have been observed working.
- Automated test suite is included but was not successfully rerun in this packaging environment because the extracted runtime did not have the `mcp` dependency installed. Run `pip install -r requirements-dev.txt` then `pytest` in the project environment.
- The recorded 25-intent eval is **inconclusive**: the free OpenRouter provider returned upstream HTTP 429 errors and the agent surfaced `ExceptionGroup`; 4/25 apparent passes, zero tool calls. See `evals/results/latest.md`. Do not represent this as a valid model-quality score. A working provider quota is required for a meaningful end-to-end agent eval.

## Before publishing
1. Create a **new public GitHub repository** for this event (the brief requires a repo created after unlock).
2. Push this clean source tree; do not upload `.env`, API keys, `.venv`, or local database files.
3. Set `LLM_API_KEY` and a working LLM endpoint in the deployment environment.
4. Deploy one instance with persistent Postgres, then verify `/healthz`, `/docs`, `/mcp`, and the web UI.
5. Run `pytest` and at least 25 end-to-end eval intents with a working provider; update the README only with the actual generated results.

## Security
An API key was pasted into the chat during debugging. Treat that key as exposed and revoke/rotate it before deployment. The clean source archive intentionally excludes `.env`.
