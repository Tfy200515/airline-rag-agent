"""Flight status data source: the contract every provider must satisfy.

Why an abstraction instead of calling one vendor directly:

* the demo has to run end to end with **no API key at all** (provider ``fake``),
  which is also what lets CI and the answer eval stay offline;
* the vendor question is unsettled — free sources are unreliable for Chinese
  domestic flights — so the decision must not leak into the agent code;
* swapping vendors later should be one new file, not a refactor.

The dataclass carries **time-sensitive fields only**. Baggage allowance, refund
rules and pet transport are static policy and stay in the knowledge base. That
line is deliberate: one fact, one source. Any field here that also exists in a
document creates two truths, and nothing in this project has ever been fixed by
having two truths.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class FlightStatus:
    """One flight's status on one day.

    Attributes:
        flight_number: Normalised IATA number, e.g. ``MU5121``.
        status: One of ``scheduled``, ``delayed``, ``departed``, ``arrived``,
            ``cancelled``, ``unknown``.
        dep_gate / dep_terminal: Live departure gate and terminal. Documents may
            mention a gate as an *example*; the live value must come from here.
        delay_minutes: Minutes late, only meaningful when ``status == "delayed"``.
        source: Which provider produced this, e.g. ``simulated`` or ``airlabs``.
            The prompt requires the answer to disclose ``simulated`` data.
    """

    flight_number: str
    status: str
    dep_scheduled: str | None = None
    dep_estimated: str | None = None
    dep_actual: str | None = None
    dep_gate: str | None = None
    dep_terminal: str | None = None
    arr_scheduled: str | None = None
    arr_estimated: str | None = None
    arr_terminal: str | None = None
    delay_minutes: int | None = None
    source: str = "unknown"

    def to_dict(self) -> dict[str, object]:
        """Drop empty fields so the model never sees a placeholder it can read as data."""
        return {key: value for key, value in asdict(self).items() if value is not None}


class FlightProvider:
    """Base class. Implementations must return ``None`` when they don't know."""

    name = "unknown"
    #: True for fixture-driven data. The UI/prompt must not present it as real.
    simulated = True

    async def get_status(
        self, flight_number: str, date: str | None = None
    ) -> FlightStatus | None:
        """Return the status, or ``None`` when the flight is not covered.

        Returning ``None`` is a normal answer, not an error: for an uncovered
        flight the only honest reply is "not found". Providers must never
        synthesise a gate or a time to fill the gap.
        """
        raise NotImplementedError
