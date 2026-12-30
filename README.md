# Vobiz Connect

**Connect a Vobiz phone number to a voice AI agent in one click.**

**Live demo: [sip-connect.onrender.com](https://sip-connect.onrender.com)**

**Resume Link: https://drive.google.com/file/d/1Ez5cumNAJopXqlUNS4JI2wOMFUKPs_q4/view?usp=drivesdk**

> The demo runs on Render's free plan. The first visit after a quiet spell can take about a
> minute while the server wakes up, and run history is wiped whenever it sleeps or redeploys.

Hooking a Vobiz number up to Vapi, Retell AI or ElevenLabs usually takes a dozen manual steps
across two dashboards: SIP logins, trunks, IP allow-lists, number imports, inbound routing and
agent assignment. Any typo breaks calls without a clear error. Vobiz Connect does all of it for
you, and shows each step as it happens.

| Platform | Outbound calls | Inbound calls | Direct link |
|---|---|---|---|
| Vapi | ✅ | ✅ | [/?partner=vapi](https://sip-connect.onrender.com/?partner=vapi) |
| Retell AI | ✅ | ✅ | [/?partner=retell](https://sip-connect.onrender.com/?partner=retell) |
| ElevenLabs | ✅ | ✅ (one guided Console step, see below) | [/?partner=elevenlabs](https://sip-connect.onrender.com/?partner=elevenlabs) |

## What it does

1. **Pick a platform** on the dashboard.
2. **Enter your keys.** That's your Vobiz Auth ID and Auth Token, plus the platform's API key.
   Each key is checked before anything is created.
3. **Choose a number and an agent.** Your Vobiz numbers and the platform's agents load into
   dropdowns. Choose inbound, outbound or both.
4. **Press Connect.** A live call-path map builds up beside the form while the steps run:

   | Step | What it does |
   |---|---|
   | Vobiz | Creates a SIP login and an outbound trunk |
   | Platform | Registers the trunk, allow-lists Vobiz's signaling IPs, imports the number, attaches the agent |
   | Vobiz | Points inbound calls at the platform and links the number |
   | Check | Reads both sides back and flags anything that doesn't match |
   | Test | Places a real test call, if you want one |

5. **Done, or undone.** Every object is named `vobiz-connect-{platform}-{id}`, so **Undo
   everything** removes exactly what this tool created and nothing else.

### Built to fail safely

- **Looks before it creates.** Re-running a step finds and reuses what's already there instead
  of making duplicates. That includes leftovers from an earlier run whose history was lost.
- **Unknown outcomes are checked.** After a timeout or server error, it reads the state back
  before retrying, so a lost response never leads to a double create.
- **Plain-English errors.** Each failure says what went wrong, quotes the platform's own message
  and gives a fix, such as "this number is already registered on Vapi".
- **Keys stay private.** Keys are encrypted at rest and dropped when the run ends, unless you
  choose to save them. Logs keep status codes and timings, never keys or request bodies.

### The ElevenLabs inbound step

ElevenLabs takes inbound calls over TCP, and the Vobiz API can't set a forwarding address's
transport yet. For inbound, step 3.1 pauses with a deep link to the Vobiz Console and the exact
value to set. Press **Check again** to read it back, or **I've set it** if Vobiz doesn't report
that field. Outbound-only setups need no manual step. Data-residency workspaces (EU, IN) can be
picked on the form.

## Run it locally

You need [uv](https://docs.astral.sh/uv/) and Python 3.12.

```sh
uv sync
cp .env.example .env
```

In `.env`, set:

- `SIP_CONNECT_SECRET_KEY`: generate one with
  `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- `VOBIZ_SIGNALING_IPS`: comma-separated, from the
  [Vobiz IP whitelisting page](https://www.vobiz.ai/docs/concepts/ip-whitelisting). Only needed
  for Vapi inbound.

Then:

```sh
uv run sip-connect                # http://127.0.0.1:8000
```

Your API keys go into the browser form, not into `.env`. To change the bind address or env file,
run `uv run sip-connect --host 0.0.0.0 --port 8000 --env-file .env`.

## How it's built

FastAPI, httpx, SQLAlchemy and SQLite on the server, with live step updates over Server-Sent
Events. The front end is plain HTML, CSS and JavaScript with no build step.

| Piece | Where |
|---|---|
| Steps, UI copy and the per-direction plan | `steps.py` |
| Orchestrator: run, save after every step, retry, undo, disconnect, resume, test call | `orchestrator.py` |
| Step implementations and the cross-check | `step_runner.py` |
| Pre-flight checks (keys, numbers, agents) | `checks.py` |
| Vobiz, Vapi, Retell and ElevenLabs API adapters | `adapters/` |
| Error mapping to plain-English messages and fixes | `errors.py` |
| Encrypted secrets with expiry | `secret_store.py`, `security.py` |
| HTTP API, SSE and rate limits | `api.py`, `ratelimit.py` |
| Dashboard, Connect wizard and live call-path map | `static/` |

<details>
<summary>HTTP API</summary>

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/partners` | Supported platforms and their key fields |
| `POST` | `/connect/validate` | Check keys, list numbers and agents |
| `POST` | `/connections` | Start a connect run |
| `GET` | `/runs/{id}/events` | Live step events (SSE) |
| `GET` | `/runs/{id}` | Run log for support |
| `POST` | `/runs/{id}/retry` | Retry the failed step |
| `POST` | `/runs/{id}/undo` | Undo everything the run created |
| `GET` | `/connections/{id}` | Summary and JSON download |
| `POST` | `/connections/{id}/test-call` | Place a test call |
| `POST` | `/connections/{id}/forget-keys` | Drop saved keys |
| `DELETE` | `/connections/{id}` | Disconnect |

</details>

## Development

```sh
uv run pytest                                        # fakes of every API, no network needed
uv run ruff check . && uv run ruff format --check .
uv run mypy src
```

The test suite runs every flow against in-memory fakes of the Vobiz, Vapi, Retell and ElevenLabs
APIs. That covers happy paths, retries, lost responses, undo, leftovers and error messages. The
Vobiz adapter follows Vobiz's published OpenAPI spec and has been checked against the live API.

## Deploy your own

`render.yaml` is a Render Blueprint for one web service on the free plan.

1. In Render, choose **New → Blueprint** and pick this repository.
2. Set `SIP_CONNECT_SECRET_KEY` to a newly generated key, and keep it safe: losing it makes saved
   keys unreadable.
3. Deploy.

Notes:

- **Single process only.** Live step events and running steps are held in memory.
- **No lasting storage on the free plan.** The SQLite database lives in `/tmp`, so finish or undo
  each run in one sitting. For lasting data, use a paid plan with a disk (see the comments in
  `render.yaml`).
- **No login.** Anyone with the URL can use the app. Each user's own API keys are what grant
  access to their accounts.
