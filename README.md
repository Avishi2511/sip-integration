# sip-connect

One-click SIP connect: links a customer's Vobiz account to their voice AI partner in one action.
The user enters a Vobiz Auth ID and Token and the partner's API key, picks a number and an agent,
and presses **Connect**. The server creates the SIP trunk on Vobiz, registers the matching trunk
and number on the partner, attaches the agent and cross-checks both sides. The page shows each
step live with what is happening and why.

Implements the PRD "SIP integrations PRD: one-click Vobiz × partner connect" for **Vapi**,
**Retell AI** and **ElevenLabs**, all in full mode.

ElevenLabs takes inbound calls over TCP, and the Vobiz API can't yet set a forwarding address's
transport. So for inbound, step 3.1 pauses with a Vobiz Console deep link and the exact value
(TCP). The user sets it, then presses **Check again**, which reads the transport back, or
**I've set it**, for when Vobiz doesn't report the field. The 4.1 cross-check flags the
transport whenever Vobiz reports it. Outbound-only ElevenLabs needs no manual step.
ElevenLabs data-residency workspaces (EU, IN) are picked on the Connect form.

## Setup

```sh
uv sync
cp .env.example .env
# Fill in SIP_CONNECT_SECRET_KEY (command in .env.example) and VOBIZ_SIGNALING_IPS
# (from the Vobiz IP whitelisting page; there is no machine-readable feed yet).
uv run sip-connect            # http://127.0.0.1:8000/?partner=vapi  (or retell, elevenlabs)
```

`uv run sip-connect --host 0.0.0.0 --port 8000 --env-file .env` changes the bind address and env file.

## How it works

| Piece | Module |
|---|---|
| Steps, UI copy and per-direction plan | `steps.py` |
| Orchestrator: run, save after every step, retry, undo, disconnect, resume, test call | `orchestrator.py` |
| Step implementations and the 4.1 cross-check | `step_runner.py` |
| Checks 0.1–0.3 (keys, numbers, agents, preflight) | `checks.py` |
| Vobiz / Vapi / Retell / ElevenLabs adapters | `adapters/` |
| Encrypted secrets with expiry (keys, 24 h SIP password) | `secret_store.py`, `security.py` |
| HTTP API + SSE, rate limits | `api.py`, `ratelimit.py` |
| Connect, Progress and Connected screens | `static/` |

Endpoints: `POST /connect/validate`, `POST /connections`, `GET /runs/{id}/events` (SSE),
`POST /runs/{id}/retry`, `POST /runs/{id}/undo`, `POST /connections/{id}/test-call`,
`DELETE /connections/{id}`; plus `GET /runs/{id}` (support run log), `GET /connections/{id}`
(summary and JSON download), `POST /connections/{id}/forget-keys` and `GET /partners`.

Every object is named `vobiz-connect-{partner}-{connection id}`. A re-run finds and reuses those
objects, and Undo/Disconnect delete only them. Keys are dropped after a run unless the user
opts to save them. Run logs keep status codes, request IDs and timings, never keys or bodies.

## Assumptions to confirm before going live

The PRD names the Vobiz endpoints but not every detail. These are isolated in
`adapters/vobiz.py` and should be pinned down with contract tests against a Vobiz sandbox:

- Auth headers `X-Auth-ID` / `X-Auth-Token`; list/read/update/delete at `/{collection}/{id}`.
- Balance from `GET /Account/{auth_id}/`; unlinking with `POST /numbers/{number}/unassign`.
- Response field names (read tolerantly: `trunk_id`/`trunk_domain`, `credential_uuid`, …).
- CDR fields used by the inbound test call (`to_number`, `start_time`, `hangup_cause`).
- PRD open risks remain open: trunk create attaching `credential_uuid`/`primary_uri_uuid`
  (the 4.1 cross-check reads these back and flags a mismatch), URI transport, and the signaling
  IP feed.

## Development

```sh
uv run pytest                                   # fakes of Vobiz, Vapi and Retell; no network
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

## Deploy on Render

`render.yaml` describes one web service on Render's free plan. The free plan has no persistent
disk, so the SQLite database is wiped on every restart, redeploy or idle spin-down: finish or undo
each run in one sitting. For lasting data, switch to a paid plan with a disk (see the comments in
`render.yaml`).
In the Render dashboard choose **New → Blueprint**, pick this repository, and set
`SIP_CONNECT_SECRET_KEY` (generate it with the command in `.env.example`, and keep it: losing it
makes saved keys unreadable). The service must run as a single process, because live step
events and running steps are held in memory. The app has no login of its own, so anyone with the
URL can use it.
