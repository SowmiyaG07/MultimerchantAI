# MunomerchantAI

The AI chat API behind the **chat tab of the Muno merchant mobile app**.
A customer asks a question in plain English ("offers with 20% off",
"Dreamland BBQ phone number", "nearest Supercuts", "what did I redeem last
month?"). The API picks the right helper agents, searches SQL Server
(and Google Routes for distances), and answers in plain text.

Stack: **FastAPI**, **LangGraph** agents, **Ollama** or **Gemini** LLM,
**SQL Server**, **Redis**.

---

## 1. How a chat request works

```mermaid
flowchart LR
    App[Mobile app] -->|POST /api/v1/chat + JWT| API[chat.py]
    API --> Sup[Supervisor<br/>munomultiagent.py]
    Sup -->|picks 1 or more| M[merchant_agent]
    Sup --> O[offer_agent]
    Sup --> N[nearby_agent]
    Sup --> R[redemption_agent]
    M --> Resp[response_agent]
    O --> Resp
    N --> Resp
    R --> Resp
    Resp -->|answer| API
    Sup -.->|not about merchants,<br/>or needs clarification| API
```

1. **Check the caller** (`chat.py`, `dependencies.py`): the customer ID comes from the JWT.
   The body's `customer_id` must match it, otherwise the API returns 403.
   The customer must exist and be active, and the rate limit is checked here.
   The session ID is the one the app sends; without one, a new UUID is created.
2. **Supervisor** (`munomultiagent.py`):
   - loads recent chat history (Redis first, then SQL);
   - asks the LLM which agents are needed and with which search parameters;
   - rule-based checks then correct that choice (`queryexpansion.py`).
   Off-topic questions, or questions about another customer, are answered here and the graph stops.
3. **Agents** (run in parallel when more than one is chosen). Each one calls its tool, which runs a SQL query:

   | Agent | Answers | Tool |
   |---|---|---|
   | `merchant_agent` | merchant details: phone, address, hours, category | `merchant_tool.py` |
   | `offer_agent` | offers: by merchant, city, type, percentage | `offer_search_tool.py` |
   | `nearby_agent` | merchants near the user, distance and route | `near_bymerchant_tool.py` (SQL + Google Routes) |
   | `redemption_agent` | the customer's own redemption history | `redemption_tool.py` |

4. **Response agent** (`response_agent.py`): the LLM turns all agent results
   into one answer. If the LLM fails, a readable text answer is built
   without it.
5. **Save** (`chat.py`): the question and answer go to `dbo.ConversationHistory`
   and the Redis cache, so follow-up questions work. Failed turns are saved
   with `status="error"` and are never used as history.

---

## 2. Folder and file map

```
app/
├── api/                      HTTP layer
│   ├── main.py               FastAPI app, routers, request logging, shutdown
│   ├── dependencies.py       JWT → customer ID, chat rate limit
│   ├── jwt.py                create / check JWT tokens (HS256)
│   ├── route/
│   │   ├── auth.py           POST /api/v1/auth/login
│   │   ├── chat.py           POST /api/v1/chat
│   │   └── health.py         GET  /api/v1/health, /api/v1/health/ready
│   └── schema/               request / response models
│       ├── chatrequest.py
│       └── loginrequest.py
├── agent/                    the AI part
│   ├── graph/
│   │   ├── workflow.py       LangGraph graph: supervisor → agents → response
│   │   └── state.py          Agentstate: data shared between graph nodes
│   ├── munomultiagent.py     Supervisor agent + its LLM prompt
│   ├── merchant_agent.py
│   ├── offer_agent.py
│   ├── nearby_agent.py
│   ├── redemption_agent.py
│   ├── response_agent.py     writes the final answer
│   ├── llm_provider.py       creates the Ollama or Gemini LLM
│   ├── llm_limits.py         max parallel LLM calls, queue and call timeouts
│   ├── percent_parser.py     reads "20% off" from the message
│   └── models/search_params.py   search parameter models for each agent
├── Query_understanding/
│   └── queryexpansion.py     rule-based query plan, follow-up detection
├── tools/                    SQL and Google calls (no LLM)
│   ├── merchant_tool.py
│   ├── offer_search_tool.py
│   ├── near_bymerchant_tool.py
│   └── redemption_tool.py
├── services/
│   ├── customer_service.py   look up customer by email or ID
│   └── history_service.py    save / load chat history in SQL
├── cache/redis_cache.py      history cache + rate limit (falls back to memory)
├── database/database.py      SQLAlchemy engine for SQL Server
├── guardrails/inputguardrails.py   drops invalid US state values
├── utilities/
│   ├── log.py                one log file per worker
│   ├── server_settings.py    worker count, per-worker share of limits
│   └── StateMapping.py       US state names ↔ codes
├── evaluation/               routing / extraction scorers + test datasets
└── tests/                    pytest tests
```

---

## 3. Main functions by file

### API

| File | Function | What it does |
|---|---|---|
| `api/main.py` | `lifespan` | at shutdown, closes the shared Google HTTP client |
| | `log_request` | middleware: one log line per request with status and duration |
| `api/route/auth.py` | `loginrequest` | checks email and password, returns a JWT. Gives the same message for an unknown email or a wrong password |
| | `_verify_password`, `_encrypt_password` | 3DES password check against the stored value |
| `api/route/chat.py` | `chat` | the chat endpoint: checks the customer, runs the graph, saves history |
| `api/route/health.py` | `health_check` | liveness: the process is up |
| | `readiness_check` | checks SQL, Redis and the LLM, each with a timeout |
| `api/dependencies.py` | `get_current_customer_id` | reads `CustomerId` from the Bearer JWT |
| | `check_chat_rate_limit` | per-customer request limit, returns 429 when exceeded |
| `api/jwt.py` | `create_access_token`, `decode_access_token` | sign and verify tokens (checks issuer, audience, expiry) |

### Agents and graph

| File | Function | What it does |
|---|---|---|
| `agent/graph/workflow.py` | `route_to_agent` | sends the state to the agents the supervisor chose, or ends the graph |
| `agent/munomultiagent.py` | `SupervisorAgent` | loads history, calls the LLM, builds each agent's parameters |
| | `decide_supervisor` | the LLM call that returns a `SupervisorDecision` |
| `agent/merchant_agent.py` | `MerchantAgent` | merchant search → records for the answer |
| `agent/offer_agent.py` | `offer_agent` | offer search for each parameter set |
| `agent/nearby_agent.py` | `nearby_merchanagent` | nearby search or route to one merchant |
| `agent/redemption_agent.py` | `redemptionagent` | redemption history for the logged-in customer only |
| | `resolve_date_range`, `limit_date_range` | default and maximum date range |
| `agent/response_agent.py` | `ResponseAgent` | final answer from the LLM |
| | `_fallback_text` | readable answer when the LLM fails |
| `agent/llm_provider.py` | `create_llm` | Ollama or Gemini, chosen by `LLM_PROVIDER` |
| `agent/llm_limits.py` | `call_llm` | waits for a free LLM slot and applies the timeout. Raises `LLMBusyError`, which becomes a 503 |
| `agent/percent_parser.py` | `percent_bounds_from_message` | "20% off" → (20, 20), "at least 30%" → (30, None) |
| `Query_understanding/queryexpansion.py` | `build_query_plan` | final agent list, follow-up handling, clarification |
| | `history_is_sufficient`, `resolve_follow_up` | decide whether earlier turns answer "that one", "it" and similar references |

### Tools, services and infrastructure

| File | Function | What it does |
|---|---|---|
| `tools/merchant_tool.py` | `searchmerchant` | SQL merchant search (name, category, city, state, country) |
| `tools/offer_search_tool.py` | `searchoffer_data` | SQL offer search (merchant, type, percentage range, city) |
| `tools/near_bymerchant_tool.py` | `search_nearbymerchant` | merchants within a radius of the user |
| | `find_merchant_location`, `get_route` | merchant coordinates, and distance and time from Google Routes |
| | `get_google_client`, `close_google_client` | one shared HTTP client per worker |
| `tools/redemption_tool.py` | `get_redemption_history` | at most 20 rows, plus the total count |
| `services/customer_service.py` | `getcustomerid_email`, `getcustomerid` | customer lookup (active flag, ExternalID) |
| `services/history_service.py` | `save_conversation_to_sql`, `load_relevant_history_from_sql` | `dbo.ConversationHistory`. Only `success` rows are loaded |
| `cache/redis_cache.py` | `load_history_from_redis`, `append_conversation_to_redis` | history cache |
| | `check_rate_limit` | Redis counter, or a memory counter when Redis is down |
| `database/database.py` | `get_connection` | SQLAlchemy connection to SQL Server |
| `utilities/log.py` | `Applogger.setup`, `get_loggerdata` | `logs/app-worker<N>.log`, one file per worker |
| `utilities/server_settings.py` | `per_worker` | splits server-wide limits across workers |

---

## 4. API endpoints

| Method | URL | Auth | Body |
|---|---|---|---|
| POST | `/api/v1/auth/login` | none | `{ "email": "...", "password": "..." }` |
| POST | `/api/v1/chat` | Bearer JWT | `{ "customer_id"?, "session_id"?, "message": "...", "latitude"?, "longitude"?, "from_date"?, "to_date"? }` |
| GET | `/api/v1/health` | none | liveness |
| GET | `/api/v1/health/ready` | none | SQL / Redis / LLM status |

**Customer and session**
- `customer_id` is optional. When it's sent, it **must equal the customer in the JWT**, otherwise
  the API returns 403 `CUSTOMER_MISMATCH`. When it's missing or empty, the JWT's customer is used.
  The agents (for example, redemptions) always use the JWT's customer.
- These spellings are also accepted, as in the deployed GiftcardAgent:
  - `customerId`, `CustomerId`;
  - `sessionId`, `SessionId`;
  - `fromDate`, `FromDate`, `toDate`, `ToDate`.
- An empty `""` value counts as not sent.
- `session_id` is optional and identifies one conversation.
  - Leave it out to start a new conversation: the server creates a UUID and returns it.
  - Send the returned value with each follow-up message.
  - It may contain only letters, digits, `-` and `_`, up to 100 characters.
- History is stored and loaded by **customer ID and session ID together**:
  - SQL: `dbo.ConversationHistory` filtered on `customer_id` and `session_id`;
  - Redis: the key `chat_history:{customer_id}:{session_id}`.

  So the same session ID never shows one customer's turns to another customer.

Start a new conversation:
```json
{ "customer_id": 10572, "message": "offers with 20% off" }
```
Follow-up:
```json
{ "customer_id": 10572, "session_id": "3f0c9a7e-5b1d-4c2e-9a41-2d7e8f6b1c03", "message": "which of those is in New Orleans?" }
```
Response:
```json
{ "answer": "...", "session_id": "3f0c9a7e-5b1d-4c2e-9a41-2d7e8f6b1c03", "trace_id": "..." }
```

| Error code | Meaning |
|---|---|
| 401 | missing, invalid or expired token |
| 403 | customer inactive, or `customer_id` does not match the token (`CUSTOMER_MISMATCH`) |
| 422 | invalid `customer_id` (not a positive number), invalid `session_id`, or `from_date` after `to_date` |
| 404 | customer not found |
| 429 | rate limit reached (has a `Retry-After` header) |
| 503 | the LLM is busy (all slots taken) |

Swagger (`/docs`) is only available when `ENABLE_API_DOCS=true`. Keep it off in production.

---

## 5. Setup

**Requirements**
- Python 3.12
- Microsoft ODBC Driver 17 (or 18) for SQL Server. Driver 17 is used when both are installed; set `DB_DRIVER` to choose one.
- Redis (optional: the app works without it, with memory fallbacks)
- Ollama, or a Gemini API key

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows
pip install -r requirements.txt    # server
pip install -r requirements-dev.txt  # + pytest, for development
```

**`.env` settings** (names only; never commit the values):

| Group | Variables |
|---|---|
| Database | `DB_SERVER`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_DRIVER` (optional, default: Driver 17, else 18), `DB_LOGIN_TIMEOUT_SECONDS` (10), `DB_QUERY_TIMEOUT_SECONDS` (30), `DB_LOCK_TIMEOUT_MS` (5000) |
| JWT | `ISSUER_SIGNING_KEY`, `VALID_ISSUER`, `VALID_AUDIENCE`, `ALGORITHM` (HS256), `ACCESS_TOKEN_EXPIRE_MINUTES` |
| Password check | `_CRYPTO_SECRET` |
| LLM | `LLM_PROVIDER` (`ollama` or `gemini`), `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_NUM_CTX`, `GOOGLE_API_KEY`, `GEMINI_MODEL`, `LLM_MAX_OUTPUT_TOKENS` |
| LLM limits | `LLM_MAX_CONCURRENT_CALLS` (server total), `LLM_TIMEOUT_SECONDS`, `LLM_QUEUE_TIMEOUT_SECONDS` |
| Google Routes | `GOOGLE_MAPS_API_KEY` |
| Redis / rate limit | `REDIS_URL`, `CHAT_RATE_LIMIT`, `CHAT_RATE_WINDOW` |
| Server | `WEB_CONCURRENCY` (same as `--workers`), `LOG_DIR`, `HEALTH_CHECK_TIMEOUT_SECONDS`, `ENABLE_API_DOCS` |
| Tracing | `LANGSMITH_TRACING` (set to `false` in production) |

`LLM_PROVIDER` must appear in `.env` **only once**. If it's listed twice, the last value wins.

**Run**
```bash
# development (works with or without the SonicWall VPN) -> http://[::1]:8000/docs
python -m app.dev_server

# SonicWall VPN on a developer PC: install this ONCE per .venv, so Python,
# pytest and the VS Code debugger (F5) use ::1 when 127.0.0.1 is blocked
copy tools\sitecustomize.py .venv\Lib\site-packages\sitecustomize.py

# development without the VPN, the plain way -> http://127.0.0.1:8000/docs
uvicorn app.api.main:app --reload --reload-dir app

# server (WEB_CONCURRENCY must match --workers)
uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --workers 2
```

Logs: `logs/app-worker1.log`, `logs/app-worker2.log`, … (one file per worker).

---

## 6. Tests

```bash
python -m pytest app/tests -q
```

- **No LLM or database needed** (they use fakes): limits, JWT config, login
  security, health, Google client, worker logs, response fallback, error
  history, percent offers, session history (customer + session ID).
- **Need the real LLM and database**: `test_evaluation.py` (supervisor
  routing, dataset `evaluation/datasets/supervisor_routing_tests.json`),
  `test_cross_customer.py`, `test_load.py`, `test_rate_limit_load.py`,
  `test_redemption_limits.py`. Run them with `LANGSMITH_TRACING=false`.
