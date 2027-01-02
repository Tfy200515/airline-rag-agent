"""Live flight status tool — time-sensitive facts about one specific flight.

Scope is deliberately narrow. This tool answers "is my flight on time, which
gate, how late" and nothing else. Baggage allowance, refund rules and pet
transport are static policy: they come from ``search_documents``. Keeping the
two apart means every fact has exactly one source, and the citation guard keeps
working on the half that has documents behind it.
"""

from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.services.flight_data import FlightProvider, get_flight_provider
from app.services.flight_data.fake import normalize_flight_number

logger = logging.getLogger(__name__)


async def lookup_flight_status(
    provider: FlightProvider, flight_number: str, date: str | None = None
) -> dict[str, object]:
    """Provider-agnostic lookup shared by the tool and the tests.

    Every failure path returns ``found: False`` plus a plain reason. It never
    returns a partial record with a fabricated gate or time: for a flight we
    can't see, "not found" is the only honest answer, and the model is told
    (in the tool description and the system prompt) to say so.
    """
    number = normalize_flight_number(flight_number)
    if not number:
        return {"found": False, "message": "No flight number provided."}

    try:
        status = await provider.get_status(number, date)
    except Exception as e:  # a data source must never take the chat down
        logger.warning("flight status lookup failed for %s: %s", number, e)
        return {
            "found": False,
            "flight_number": number,
            "message": f"Flight status lookup failed: {e}",
        }

    if status is None:
        return {
            "found": False,
            "flight_number": number,
            "message": (
                f"{number} was not found in the flight data source. "
                "Tell the user it is unavailable; do not guess the time or gate."
            ),
        }

    payload = status.to_dict()
    payload["found"] = True
    payload["simulated"] = provider.simulated
    if provider.simulated:
        payload["disclosure"] = "Simulated demo data, not a real flight status."
    return payload


@tool
async def get_flight_status(flight_number: str, date: str | None = None) -> dict[str, object]:
    """Look up the live status of one flight: departure time, terminal, gate, delay.

    Use this only for time-sensitive facts about a flight the user is actually
    on — "is my flight on time", "which gate", "how late is it", "did it leave".
    Do not use it for policy questions (baggage allowance, overweight fee,
    change/refund rules, pet transport); those come from the knowledge base.

    Any gate or departure time inside the knowledge base is an example, not the
    live value: when this tool returns a value, that value wins.

    If the result has ``found: false``, tell the user the flight is not
    available. Never fill in a gate, time or delay that this tool did not
    return. If the result carries ``simulated: true``, say at the start of the
    answer that this is demo data.

    Args:
        flight_number: IATA flight number, for example "MU5121".
        date: Optional departure date as YYYY-MM-DD when the user mentioned one.
    """
    provider = get_flight_provider()
    if provider is None:
        return {
            "found": False,
            "message": "Flight status lookup is not enabled in this workspace.",
        }
    return await lookup_flight_status(provider, flight_number, date)


def register_flight_status_tools() -> list[object]:
    """Tools to add to ``ALL_TOOLS``. Empty when the provider is off.

    Registration is the switch, not a flag inside the tool: with the default
    configuration the agent sees exactly the same tool list as before this
    feature existed, so no existing evaluation can change because of it.
    """
    if get_flight_provider() is None:
        return []
    return [get_flight_status]
