# Vera — Merchant Assistant

### Better conversations start with better context.

Vera is a context-grounded messaging engine built for the **magicpin AI Challenge**. It helps a business choose a useful next message by bringing together what the business is, what is happening now, and which facts matter to the conversation.

The goal is simple: **one relevant message, one clear next step, and a reason you can inspect.**

> This project creates previews and API responses. It does not send real messages.

## Live deployment

- **Dashboard:** [Vera Merchant Studio](https://vera-magicpin-6gm4.onrender.com)
- **Health check:** [`/v1/healthz`](https://vera-magicpin-6gm4.onrender.com/v1/healthz)
- **Submission metadata:** [`/v1/metadata`](https://vera-magicpin-6gm4.onrender.com/v1/metadata)

The Render free instance can spin down after inactivity. The first request after idle time may take 50 seconds or longer.

![Vera Merchant Studio overview: the workspace, scenario preview, and engine status](docs/images/vera-dashboard.png)

## At a glance

- **Four context signals:** category, merchant, trigger, and optional customer.
- **Grounded composition:** uses supplied facts and calls out missing details instead of inventing them.
- **Safe event handling:** checks expiry, duplicate suppression, and customer consent.
- **Conversation handling:** recognizes questions, deferrals, opt-outs, repeated replies, and likely auto-replies.
- **Predictable challenge API:** judge-facing decisions use deterministic rules and templates.
- **Inspectable previews:** the dashboard shows the scenario, composed message, CTA, and rationale.

## How Vera turns context into a message

```text
Category ─┐
Merchant ─┼──> Select relevant facts ──> Check consent, expiry, and duplicates
Trigger ──┤                                      │
Customer ─┘                                      v
                                  Message + CTA + sender + rationale
```

Vera prioritizes the signal that matters for this moment. It avoids unsupported prices, performance claims, customer demand, availability, and research. When the supplied context does not contain an answer, Vera says so rather than guessing.

## Explore the dashboard

### 1. Compose a grounded preview

Choose a supplied challenge scenario to see the business, category, trigger, relevant source facts, and proposed message together. The preview is for review; it does not send a message.

![Message Studio showing scenario inputs and a grounded message preview](docs/images/message-studio.png)

### 2. Simulate the event flow

Load a sample business context, then run a tick to see which eligible triggers become actions. Expired or suppressed events are skipped; customer-facing events also need compatible consent.

![Live Traffic showing sample context loading and the tick runner](docs/images/live-traffic.png)

### 3. Understand the four inputs

The Context Library explains what each signal contributes: category voice and knowledge, merchant identity and performance, the trigger’s “why now,” and optional customer-specific context.

![Context Library describing category, merchant, trigger, and customer signals](docs/images/context-library.png)

## API

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/v1/healthz` | Check service health and loaded context counts. |
| `GET` | `/v1/metadata` | Read participant identity, approach, and version. |
| `POST` | `/v1/context` | Store a versioned category, merchant, customer, or trigger context. |
| `POST` | `/v1/tick` | Evaluate available triggers and return eligible actions. |
| `POST` | `/v1/reply` | Handle an inbound message in a conversation. |
| `POST` | `/v1/teardown` | Clear in-memory state for local use. |

### Example: load context

```json
{
  "scope": "merchant",
  "context_id": "m_example",
  "version": 1,
  "payload": {
    "merchant_id": "m_example",
    "category_slug": "restaurants",
    "identity": {
      "name": "Example Restaurant",
      "city": "Jaipur"
    }
  },
  "delivered_at": "2026-09-25T10:00:00Z"
}
```

The same version can be safely sent again. An older version is rejected so it cannot overwrite newer context.

### Example: run a tick

```json
{
  "now": "2026-09-25T10:05:00Z",
  "available_triggers": ["trigger_id_from_context"]
}
```

The response contains an `actions` array. Each action includes the message body, CTA, sender, trigger, suppression key, and rationale. A tick returns no more than 20 actions.

Replies can result in `send`, `wait`, or `end`. Vera pauses on a deferral or likely auto-reply and respects explicit opt-outs.

## Run locally

**Requirements:** Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn bot:app --host 0.0.0.0 --port 8080
```

Open the dashboard at `http://localhost:8080`.

Check the service:

```bash
curl http://localhost:8080/v1/healthz
curl http://localhost:8080/v1/metadata
```

The API keeps contexts, conversations, and suppression state in memory. They reset when the server restarts, so keep the service running during an evaluation.

## Optional Gemini preview

The challenge-facing `/v1` API and `submission.jsonl` use deterministic rules; they do **not** call Gemini. The dashboard can optionally use Gemini for private preview conversations. Without a working key, it falls back to local replies.

- **Local:** set `GEMINI_API_KEY` in an ignored `.env` file.
- **Render:** add `GEMINI_API_KEY` under the service’s Environment settings and redeploy.
- Keep the key out of source code, browser code, screenshots, and Git.

## Challenge data and submission output

The `dataset/` folder contains sample data for five business categories: **dentists, salons, restaurants, gyms, and pharmacies**, along with merchant, customer, and trigger records.

`submission.jsonl` contains generated outputs for the 30 canonical challenge pairs. After changing composition logic, regenerate the file:

```bash
python generate_submission.py
```

## Deploy with Docker

The included `Dockerfile` runs the FastAPI service and listens on the host-provided `PORT`, falling back to `8080`. For Render, use this project folder as the service’s root directory/build context and configure:

| Environment variable | Purpose |
|---|---|
| `VERA_TEAM_NAME` | Name shown in submission metadata. |
| `VERA_TEAM_MEMBERS` | Comma-separated participant names; use one name for a solo entry. |
| `VERA_CONTACT_EMAIL` | Contact email shown in submission metadata. |
| `GEMINI_API_KEY` | Optional; dashboard preview replies only. |

After deployment, check `/v1/healthz` and `/v1/metadata` on the public HTTPS service and keep it reachable during evaluation.

## Project structure

```text
bot_project/
├── bot.py                  # FastAPI endpoints and message logic
├── Dockerfile              # Container configuration
├── requirements.txt        # Python dependencies
├── generate_submission.py  # Regenerates canonical outputs
├── submission.jsonl        # Outputs for challenge test pairs
├── dataset/                # Category, merchant, customer, and trigger data
├── docs/images/            # README screenshots
└── static/                 # Vera Merchant Studio dashboard
```

## The Vera principles

**Relevant over generic.** Choose the signal that matters now.

**Grounded over guessed.** Use the facts provided; make uncertainty clear.

**Respectful by default.** Honor expiry, consent, opt-outs, and duplicate protection.

**Clear enough to inspect.** Return the action and the reason behind it.
