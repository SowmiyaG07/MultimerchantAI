"""
"offers with 20%off" must search 20% offers even when the Supervisor
LLM leaves min_percent / max_percent empty.
Fake LLM and fake offer search: no Ollama or database needed.
"""
from dotenv import load_dotenv

load_dotenv()

import asyncio  # noqa: E402

import pytest  # noqa: E402

import app.agent.llm_limits as llm_limits  # noqa: E402
import app.agent.munomultiagent as munomultiagent  # noqa: E402
import app.agent.offer_agent as offer_agent  # noqa: E402
from app.agent.percent_parser import percent_bounds_from_message  # noqa: E402


@pytest.mark.parametrize("message, expected", [
    ("offers with 20%off", (20, 20)),
    ("offers with 20% off", (20, 20)),
    ("20 percent discount", (20, 20)),
    ("at least 30% off", (30, None)),
    ("25% or more", (25, None)),
    ("up to 15%", (None, 15)),
    ("10-20% off deals", (10, 20)),
    ("between 10 and 25%", (10, 25)),
    ("Dreamland BBQ offers", (None, None)),
    ("$20 off", (None, None)),          # dollars, not percent
    ("save 150%", (None, None)),        # not a valid percentage
])
def test_percent_bounds_from_message(message, expected):
    assert percent_bounds_from_message(message) == expected


class FakeSupervisor:
    """The LLM picks offer_agent but leaves offer_search_params empty."""

    def __init__(self, params=None, merchant_name=None):
        self.params = params or []
        self.merchant_name = merchant_name

    async def ainvoke(self, prompt):
        return munomultiagent.SupervisorDecision.model_validate({
            "business_related": True, "history_needed": False,
            "other_customer_requested": False, "selected_agent": ["offer_agent"],
            "rewritten_query": "offers", "merchant_name": self.merchant_name,
            "offer_search_params": self.params,
        })


def supervise(monkeypatch, message, llm):
    monkeypatch.setattr(llm_limits, "llm_semaphore", asyncio.Semaphore(1))
    monkeypatch.setattr(munomultiagent, "supervised_llm", llm)
    return asyncio.run(munomultiagent.SupervisorAgent({"message": message, "session_id": "T"}))


def test_percent_filled_when_llm_leaves_params_empty(monkeypatch):
    state = supervise(monkeypatch, "offers with 20%off", FakeSupervisor())
    assert state["offer_search_params"] == [{"min_percent": 20, "max_percent": 20}]


def test_percent_added_to_merchant_search(monkeypatch):
    state = supervise(monkeypatch, "20% off at Supercuts",
                      FakeSupervisor(merchant_name="Supercuts"))
    params = state["offer_search_params"]
    assert params[0]["name"] == "Supercuts"
    assert params[0]["min_percent"] == 20 and params[0]["max_percent"] == 20


def test_llm_percent_is_not_overwritten(monkeypatch):
    llm = FakeSupervisor(params=[{"min_percent": 15}])
    state = supervise(monkeypatch, "offers 15% or more, like 20%", llm)
    assert state["offer_search_params"][0]["min_percent"] == 15
    assert state["offer_search_params"][0]["max_percent"] is None


def test_no_percent_no_change(monkeypatch):
    state = supervise(monkeypatch, "What offers does Dreamland BBQ have?",
                      FakeSupervisor(merchant_name="Dreamland BBQ"))
    assert state["offer_search_params"] == [{"name": "Dreamland BBQ"}]


def test_offer_agent_passes_percent_to_search(monkeypatch):
    seen = {}

    async def fake_search(**kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr(offer_agent, "searchoffer_data", fake_search)
    asyncio.run(offer_agent.offer_agent(
        {"offer_search_params": [{"min_percent": 20, "max_percent": 20}]}))
    assert seen["min_percent"] == 20 and seen["max_percent"] == 20


def test_empty_params_tell_the_user_what_is_missing():
    """Before: no result at all -> 'I couldn't find any relevant results.'"""
    out = asyncio.run(offer_agent.offer_agent({"offer_search_params": []}))
    message = out["all_agent_results"][0]["results"]
    assert message.startswith("Please provide more details")
