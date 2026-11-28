"""
Chat history per customer AND session.

- The body's customer_id must match the JWT's customer, otherwise 403.
- session_id from the body is reused; without one a new UUID is created.
- History (SQL and Redis) is read and written with BOTH IDs, so one
  customer can never load another customer's turns, even with the
  same session ID.
- The agents (redemption) get the customer ID from the JWT.

Fake LLM, DB and Redis: no Ollama, SQL Server or Redis needed.
"""
from dotenv import load_dotenv

load_dotenv()

import asyncio  # noqa: E402
import uuid  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.agent.llm_limits as llm_limits  # noqa: E402
import app.agent.munomultiagent as munomultiagent  # noqa: E402
import app.api.dependencies as dependencies  # noqa: E402
import app.api.route.chat as chat_route  # noqa: E402
import app.cache.redis_cache as redis_cache  # noqa: E402
import app.services.history_service as history_service  # noqa: E402
from app.api.jwt import create_access_token  # noqa: E402
from app.api.main import app  # noqa: E402
from app.api.schema.chatrequest import chatrequest  # noqa: E402

CUSTOMER = 90001
OTHER_CUSTOMER = 90002


def token_for(customer_id):
    return create_access_token(
        {"customer_id": customer_id, "first_name": "T", "last_name": "T"}
    )


def headers(customer_id=CUSTOMER):
    return {"Authorization": f"Bearer {token_for(customer_id)}"}


# ---------------------------------------------------------------
# /chat API: fake graph, customer lookup, SQL save and Redis append
# ---------------------------------------------------------------

class FakeGraph:
    """Stands in for the LangGraph workflow; records the initial state."""

    def __init__(self):
        self.states = []

    async def ainvoke(self, state, config=None):
        self.states.append(state)
        return {"response": "ok", "selected_agent": [], "errors": []}


@pytest.fixture
def api(monkeypatch):
    calls = {"looked_up": [], "saved": [], "cached": []}
    graph = FakeGraph()

    def fake_customer(customer_id):
        calls["looked_up"].append(customer_id)
        return {"active": True, "external_id": f"EXT-{customer_id}"}

    async def fake_save(**kwargs):
        calls["saved"].append(kwargs)

    async def fake_append(**kwargs):
        calls["cached"].append(kwargs)

    async def allowed(*args, **kwargs):
        return 0

    monkeypatch.setattr(chat_route, "multiagent", graph)
    monkeypatch.setattr(chat_route, "getcustomerid", fake_customer)
    monkeypatch.setattr(chat_route, "save_conversation_to_sql", fake_save)
    monkeypatch.setattr(chat_route, "append_conversation_to_redis", fake_append)
    monkeypatch.setattr(dependencies, "check_rate_limit", allowed)
    calls["graph"] = graph
    return calls


def chat(body, customer_id=CUSTOMER):
    return TestClient(app).post("/api/v1/chat", json=body, headers=headers(customer_id))


def test_schema_has_customer_and_session_fields():
    assert "customer_id" in chatrequest.model_fields
    assert "session_id" in chatrequest.model_fields


def test_matching_customer_is_allowed(api):
    response = chat({"customer_id": CUSTOMER, "session_id": "session-12345",
                     "message": "hello there"})

    assert response.status_code == 200
    assert response.json()["session_id"] == "session-12345"
    assert api["looked_up"] == [CUSTOMER]


def test_other_customer_in_body_is_403_and_nothing_runs(api):
    response = chat({"customer_id": OTHER_CUSTOMER, "session_id": "session-12345",
                     "message": "Show my redemption history"})

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "CUSTOMER_MISMATCH"
    assert api["looked_up"] == []          # no DB lookup
    assert api["graph"].states == []       # no agents, no LLM
    assert api["saved"] == [] and api["cached"] == []


@pytest.mark.parametrize("missing", [{}, {"customer_id": None}, {"customer_id": ""},
                                     {"customerId": " "}])
def test_missing_customer_id_uses_the_jwt_customer(api, missing):
    response = chat({**missing, "session_id": "session-12345", "message": "hello there"})

    assert response.status_code == 200
    assert api["looked_up"] == [CUSTOMER]
    assert api["graph"].states[0]["authenticated_customer_id"] == CUSTOMER
    assert api["saved"][0]["authenticated_customer_id"] == CUSTOMER


@pytest.mark.parametrize("field", ["customer_id", "customerId", "CustomerId"])
def test_every_customer_id_spelling_is_accepted(api, field):
    response = chat({field: CUSTOMER, "message": "hello there"})
    assert response.status_code == 200


def test_customer_id_as_string_is_accepted(api):
    response = chat({"customerId": str(CUSTOMER), "message": "hello there"})
    assert response.status_code == 200


@pytest.mark.parametrize("field", ["customer_id", "customerId", "CustomerId"])
def test_other_customer_is_403_in_every_spelling(api, field):
    response = chat({field: OTHER_CUSTOMER, "message": "Show my redemption history"})

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "CUSTOMER_MISMATCH"
    assert api["graph"].states == []


@pytest.mark.parametrize("bad_customer", ["abc", 0, -5, "10572x"])
def test_invalid_customer_id_is_422(api, bad_customer):
    response = chat({"customer_id": bad_customer, "message": "hello there"})
    assert response.status_code == 422


@pytest.mark.parametrize("field", ["session_id", "sessionId", "SessionId"])
def test_every_session_id_spelling_is_reused(api, field):
    response = chat({"customer_id": CUSTOMER, field: "session-12345", "message": "hello there"})
    assert response.json()["session_id"] == "session-12345"


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_blank_session_id_starts_a_new_conversation(api, blank):
    response = chat({"customer_id": CUSTOMER, "session_id": blank, "message": "hello there"})

    assert response.status_code == 200
    uuid.UUID(response.json()["session_id"])


@pytest.mark.parametrize("from_field, to_field", [
    ("from_date", "to_date"), ("fromDate", "toDate"), ("FromDate", "ToDate"),
])
def test_every_date_spelling_reaches_the_agents(api, from_field, to_field):
    chat({"customer_id": CUSTOMER, from_field: "2026-10-01", to_field: "2026-10-31",
          "message": "Show my redemption history"})

    state = api["graph"].states[0]
    assert str(state["from_date"]) == "2026-10-01"
    assert str(state["to_date"]) == "2026-10-31"


def test_blank_dates_are_ignored(api):
    response = chat({"customer_id": CUSTOMER, "FromDate": "", "ToDate": "",
                     "message": "Show my redemption history"})

    assert response.status_code == 200
    assert api["graph"].states[0]["from_date"] is None


def test_from_after_to_is_422(api):
    response = chat({"customer_id": CUSTOMER, "fromDate": "2026-11-01",
                     "toDate": "2026-10-01", "message": "Show my redemption history"})
    assert response.status_code == 422


@pytest.mark.parametrize("bad_session", ["has space", "a:b", "x" * 101, "<script>"])
def test_invalid_session_id_is_422(api, bad_session):
    response = chat({"customer_id": CUSTOMER, "session_id": bad_session,
                     "message": "hello there"})
    assert response.status_code == 422


def test_no_session_id_starts_a_new_conversation(api):
    first = chat({"customer_id": CUSTOMER, "message": "hello there"}).json()
    second = chat({"customer_id": CUSTOMER, "message": "hello there"}).json()

    uuid.UUID(first["session_id"])                       # a real UUID
    assert first["session_id"] != second["session_id"]   # new each time
    assert first["session_id"] != f"EXT-{CUSTOMER}"      # not the ExternalID


def test_follow_up_reuses_the_session_id(api):
    session = chat({"customer_id": CUSTOMER, "message": "Offers at Supercuts"}).json()["session_id"]
    follow_up = chat({"customer_id": CUSTOMER, "session_id": session,
                      "message": "which of those is in New Orleans?"})

    assert follow_up.json()["session_id"] == session
    assert [s["session_id"] for s in api["graph"].states] == [session, session]


def test_login_session_id_still_works(api):
    """Old app behaviour: the ExternalID from login used as session_id."""
    response = chat({"customer_id": CUSTOMER, "session_id": f"EXT-{CUSTOMER}",
                     "message": "hello there"})
    assert response.json()["session_id"] == f"EXT-{CUSTOMER}"


def test_history_is_saved_with_both_ids(api):
    chat({"customer_id": CUSTOMER, "session_id": "session-12345", "message": "hello there"})

    saved = api["saved"][0]
    assert saved["authenticated_customer_id"] == CUSTOMER
    assert saved["session_id"] == "session-12345"
    # Redis key carries the customer too.
    assert api["cached"][0]["session_id"] == f"{CUSTOMER}:session-12345"


def test_agents_get_the_jwt_customer_id(api):
    """The redemption agent reads authenticated_customer_id from the state."""
    chat({"customer_id": CUSTOMER, "session_id": "session-12345",
          "message": "Show my redemption history"})

    state = api["graph"].states[0]
    assert state["authenticated_customer_id"] == CUSTOMER
    assert state["session_id"] == "session-12345"


def test_failed_turn_is_saved_as_error_but_not_cached(api, monkeypatch):
    async def failing(state, config=None):
        return {"response": "sorry", "errors": ["offer_search_failed"]}

    monkeypatch.setattr(api["graph"], "ainvoke", failing)
    chat({"customer_id": CUSTOMER, "session_id": "session-12345", "message": "hello there"})

    assert api["saved"][0]["status"] == "error"
    assert api["cached"] == []


# ---------------------------------------------------------------
# SQL: load_relevant_history_from_sql filters on both IDs
# ---------------------------------------------------------------

class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows


class FakeDB:
    """Keeps rows for many customers; applies the WHERE the query asks for."""

    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    def execute(self, sql, params):
        self.queries.append((str(sql), params))
        found = [
            r for r in self.rows
            if r["session_id"] == params["session_id"]
            and ("customer_id" not in params or r["customer_id"] == params["customer_id"])
            and r["status"] == "success"
        ]
        found.sort(key=lambda r: r["created_at"], reverse=True)
        return FakeResult(found[: params["limit"]])


ROWS = [
    # Same session ID used by two customers.
    {"customer_id": CUSTOMER, "session_id": "S1", "created_at": 1,
     "status": "success", "question": "Offers at Supercuts", "answer": "Supercuts 20% off"},
    {"customer_id": CUSTOMER, "session_id": "S1", "created_at": 2,
     "status": "success", "question": "Any in Austin?", "answer": "Yes, one in Austin"},
    {"customer_id": OTHER_CUSTOMER, "session_id": "S1", "created_at": 3,
     "status": "success", "question": "My secret question", "answer": "Other customer's answer"},
    {"customer_id": CUSTOMER, "session_id": "S1", "created_at": 4,
     "status": "error", "question": "failed turn", "answer": "sorry"},
    {"customer_id": CUSTOMER, "session_id": "S2", "created_at": 5,
     "status": "success", "question": "Other conversation", "answer": "..."},
]


@pytest.fixture
def fake_db(monkeypatch):
    db = FakeDB(ROWS)

    def fake_connection():
        yield db

    monkeypatch.setattr(history_service, "get_connection", fake_connection)
    return db


def load_sql(customer_id, session_id="S1"):
    return asyncio.run(history_service.load_relevant_history_from_sql(
        session_id=session_id, message="x", customer_id=customer_id,
    ))


def test_sql_query_filters_on_customer_and_session(fake_db):
    load_sql(CUSTOMER)

    sql, params = fake_db.queries[0]
    assert "customer_id = :customer_id" in sql
    assert "session_id = :session_id" in sql
    assert params["customer_id"] == CUSTOMER and params["session_id"] == "S1"


def test_sql_returns_only_this_customers_turns_oldest_first(fake_db):
    history = load_sql(CUSTOMER)

    assert [m["content"] for m in history] == [
        "Offers at Supercuts", "Supercuts 20% off",
        "Any in Austin?", "Yes, one in Austin",
    ]
    assert "Other customer's answer" not in str(history)   # other customer
    assert "failed turn" not in str(history)               # error rows
    assert "Other conversation" not in str(history)        # other session


def test_same_session_id_other_customer_sees_only_their_own(fake_db):
    history = load_sql(OTHER_CUSTOMER)
    assert [m["content"] for m in history] == ["My secret question", "Other customer's answer"]


def test_unknown_session_gives_no_history(fake_db):
    assert load_sql(CUSTOMER, session_id="never-used") == []


@pytest.mark.parametrize("customer_id, session_id", [(None, "S1"), (0, "S1"), (CUSTOMER, None)])
def test_missing_id_gives_no_history_and_no_query(fake_db, customer_id, session_id):
    assert load_sql(customer_id, session_id) == []
    assert fake_db.queries == []            # fails closed before the DB


def test_customer_id_is_required_by_the_function():
    with pytest.raises(TypeError):
        asyncio.run(history_service.load_relevant_history_from_sql("S1", "x"))


# ---------------------------------------------------------------
# Redis: the cached history key includes the customer
# ---------------------------------------------------------------

class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key] = value

    async def delete(self, key):
        self.data.pop(key, None)


@pytest.fixture
def fake_redis(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(redis_cache, "redis_client", redis)
    monkeypatch.setattr(redis_cache, "_redis_down_until", 0.0)
    monkeypatch.setattr(redis_cache, "_stale_sessions", set())
    return redis


def test_history_cache_key_format():
    assert redis_cache.history_cache_key(10572, "session-12345") == "10572:session-12345"


def test_redis_history_is_separate_per_customer(fake_redis):
    mine = redis_cache.history_cache_key(CUSTOMER, "S1")
    theirs = redis_cache.history_cache_key(OTHER_CUSTOMER, "S1")

    async def run():
        await redis_cache.append_conversation_to_redis(mine, "Offers at Supercuts", "Supercuts 20% off")
        return (await redis_cache.load_history_from_redis(mine),
                await redis_cache.load_history_from_redis(theirs))

    my_history, their_history = asyncio.run(run())

    assert [m["content"] for m in my_history] == ["Offers at Supercuts", "Supercuts 20% off"]
    assert their_history == []
    assert list(fake_redis.data) == [f"chat_history:{CUSTOMER}:S1"]


# ---------------------------------------------------------------
# Supervisor: loads history with the JWT customer and the session
# ---------------------------------------------------------------

class FakeSupervisor:
    """A follow-up question: the LLM asks for history."""

    async def ainvoke(self, prompt):
        return munomultiagent.SupervisorDecision.model_validate({
            "business_related": True, "history_needed": True,
            "other_customer_requested": False, "selected_agent": ["offer_agent"],
            "rewritten_query": "Supercuts offers in Austin",
            "merchant_name": "Supercuts",
        })


@pytest.fixture
def supervisor(monkeypatch):
    seen = {"redis_load": [], "sql_load": [], "redis_save": []}
    history = [{"role": "user", "content": "Offers at Supercuts"},
               {"role": "assistant", "content": "Supercuts 20% off"}]

    async def redis_load(key):
        seen["redis_load"].append(key)
        return []                         # cache miss: SQL is used

    async def sql_load(**kwargs):
        seen["sql_load"].append(kwargs)
        return history

    async def redis_save(**kwargs):
        seen["redis_save"].append(kwargs)

    monkeypatch.setattr(llm_limits, "llm_semaphore", asyncio.Semaphore(1))
    monkeypatch.setattr(munomultiagent, "supervised_llm", FakeSupervisor())
    monkeypatch.setattr(munomultiagent, "load_history_from_redis", redis_load)
    monkeypatch.setattr(munomultiagent, "load_relevant_history_from_sql", sql_load)
    monkeypatch.setattr(munomultiagent, "save_history_to_redis", redis_save)
    return seen


def run_supervisor(state):
    return asyncio.run(munomultiagent.SupervisorAgent(
        {"message": "Any of those in Austin?", **state}))


def test_supervisor_loads_history_with_both_ids(supervisor):
    run_supervisor({"session_id": "S1", "authenticated_customer_id": CUSTOMER})

    assert supervisor["redis_load"] == [f"{CUSTOMER}:S1"]
    assert supervisor["sql_load"][0]["customer_id"] == CUSTOMER
    assert supervisor["sql_load"][0]["session_id"] == "S1"
    assert supervisor["redis_save"][0]["session_id"] == f"{CUSTOMER}:S1"


def test_supervisor_without_customer_uses_no_cache_key(supervisor):
    run_supervisor({"session_id": "S1"})

    assert supervisor["redis_load"] == [None]            # Redis returns []
    assert supervisor["sql_load"][0]["customer_id"] is None   # SQL returns []
