"""Simulated flight status, read from a fixture file.

Two properties matter more than realism here:

1. **Unknown numbers must return ``None``.** The fixture lists four flights on
   purpose; anything else is uncovered. That negative case is what lets us test
   "when the source has nothing, does the answer invent a gate?" without paying
   for an API key.
2. **Every result is labelled ``simulated``.** The prompt turns that label into
   a required disclosure, so a demo can never be mistaken for live data.
"""

from __future__ import annotations

import json
import logging
import pathlib

from app.services.flight_data.base import FlightProvider, FlightStatus

logger = logging.getLogger(__name__)

FIXTURE_PATH = pathlib.Path(__file__).parent / "fixtures" / "flights.json"

#: Fields copied from the fixture straight onto :class:`FlightStatus`.
_STATUS_FIELDS = (
    "status",
    "dep_scheduled",
    "dep_estimated",
    "dep_actual",
    "dep_gate",
    "dep_terminal",
    "arr_scheduled",
    "arr_estimated",
    "arr_terminal",
    "delay_minutes",
)


def normalize_flight_number(flight_number: str) -> str:
    """``" mu5121 "`` and ``"MU 5121"`` both become ``MU5121``.

    Users type flight numbers with stray spaces and lowercase; a lookup that
    misses on that is indistinguishable from an uncovered flight, and we would
    report "not found" for a flight we actually have.
    """
    return "".join(flight_number.split()).upper()


class FakeFlightProvider(FlightProvider):
    """Fixture-backed provider. Deterministic, offline, and obviously not real."""

    name = "fake"
    simulated = True

    def __init__(
        self,
        fixture_path: pathlib.Path | None = None,
        extra_paths: list[pathlib.Path] | None = None,
    ) -> None:
        self._fixture_path = fixture_path or FIXTURE_PATH
        # 生成的数据放在单独文件里叠加进来，不覆盖手写的四个场景。
        self._extra_paths = extra_paths or []
        self._cache: dict[str, dict[str, object]] | None = None

    def _load(self) -> dict[str, dict[str, object]]:
        if self._cache is None:
            records: dict[str, dict[str, object]] = {}
            # 顺序刻意是「先生成、后手写」：手写文件最后读，所以永远赢。
            # 生成器可能随机出 MU5121 这种和手写场景撞号的情况，撞了必须以手写为准，
            # 否则手写的"取消""延误""查不到"三个判据会被随机数据悄悄换掉。
            for path in [*self._extra_paths, self._fixture_path]:
                if path is None or not pathlib.Path(path).exists():
                    logger.warning("flight fixture not found, skipped: %s", path)
                    continue
                raw = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
                for number, record in raw.get("flights", {}).items():
                    records[normalize_flight_number(number)] = record
            self._cache = records
        return self._cache

    async def get_status(
        self, flight_number: str, date: str | None = None
    ) -> FlightStatus | None:
        number = normalize_flight_number(flight_number)
        record = self._load().get(number)
        if record is None:
            logger.info("simulated flight %s not in fixture; reporting not found", number)
            return None

        requested_date = (date or "").strip()
        fixture_date = str(record.get("date") or "").strip()
        if requested_date and fixture_date and requested_date != fixture_date:
            # Same number, different day. The honest answer is "not found":
            # borrowing another day's gate would look right and be wrong.
            logger.info(
                "simulated flight %s is dated %s, asked for %s; reporting not found",
                number,
                fixture_date,
                requested_date,
            )
            return None

        fields = {key: record[key] for key in _STATUS_FIELDS if record.get(key) is not None}
        # Fixture keys are a subset of FlightStatus fields; mypy can't see that
        # through **fields, hence the ignore.
        return FlightStatus(  # type: ignore[arg-type]
            flight_number=number, source="simulated", **fields
        )
