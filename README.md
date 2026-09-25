# Vera Merchant Assistant — magicpin AI Challenge

This submission implements the challenge API and a deterministic, context-grounded message composer. It uses the supplied category, merchant, trigger, and optional customer contexts to choose a relevant next message, CTA, sender, suppression key, and rationale. Customer-facing messages are sent only when recorded consent covers the trigger. The private dashboard can use Gemini for preview conversations; `/v1` responses and `submission.jsonl` do not use an LLM, so repeated inputs stay deterministic.

## Run locally

Python 3.10+ is required.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn bot:app --host 0.0.0.0 --port 8080
```

Open `http://localhost:8080/` for the local dashboard. The in-memory judge state lasts for the process lifetime; do not restart during an evaluation.

## API and artifacts

- `POST /v1/context` stores versioned context and rejects stale versions.
- `POST /v1/tick` returns up to 20 eligible, unexpired actions and applies suppression keys.
- `POST /v1/reply` handles opt-outs, defer requests, likely auto-replies, intent, and context-backed questions.
- `GET /v1/healthz` and `GET /v1/metadata` expose service health and participant identity.
- `POST /v1/teardown` clears in-memory state for local use.

`compose(category, merchant, trigger, customer=None)` is the shared deterministic composer. `submission.jsonl` contains one result for each of the 30 canonical pairs. Regenerate it after changing composition logic with `python generate_submission.py`.

## Approach and trade-offs

Trigger-specific rules select relevant facts from the supplied contexts and avoid inventing prices, performance, research, or availability. Rules are fast and repeatable, but less flexible than a language model. The judge-facing API stays deterministic. The dashboard's optional Gemini integration is only for private synthetic previews; it needs `GEMINI_API_KEY` and falls back to local replies if unavailable.

## Before submission

Deploy this folder as the build context. The container listens on `PORT` or 8080. Keep the public HTTPS URL reachable through evaluation. Set `VERA_TEAM_NAME`, `VERA_TEAM_MEMBERS`, and `VERA_CONTACT_EMAIL` in the host environment; participant identity is not set in this local copy. The challenge asks for a solo entry. Submit the public bot URL through the challenge portal and include the requested code/artifacts if the portal asks for them.
