"""Flight status provider factory.

Selected by ``FLIGHT_DATA_PROVIDER``:

* ``off`` (default) — feature disabled, the tool is not even registered. This
  is why turning it on cannot change an existing evaluation result: with the
  default, ``ALL_TOOLS`` is byte-identical to before.
* ``fake`` — fixture-driven, offline, maps to :class:`FakeFlightProvider`.
* anything else — logged and treated as ``off``, never silently guessed.

Adding a real vendor means writing one more class in this package and one line
in ``_PROVIDERS``. Nothing in the agent layer changes.
"""

from __future__ import annotations

import logging
import pathlib

from app.core.config import settings
from app.services.flight_data.base import FlightProvider, FlightStatus
from app.services.flight_data.fake import FakeFlightProvider, normalize_flight_number

logger = logging.getLogger(__name__)

_DISABLED = {"", "off", "none", "disabled", "false", "0"}

_PROVIDERS: dict[str, type[FlightProvider]] = {
    "fake": FakeFlightProvider,
}

__all__ = [
    "FakeFlightProvider",
    "FlightProvider",
    "FlightStatus",
    "get_flight_provider",
    "normalize_flight_number",
]


def get_flight_provider() -> FlightProvider | None:
    """Return the configured provider, or ``None`` when flight lookup is off."""
    raw = getattr(settings, "FLIGHT_DATA_PROVIDER", "off") or "off"
    name = str(raw).strip().lower()
    if name in _DISABLED:
        return None

    factory = _PROVIDERS.get(name)
    if factory is None:
        logger.warning(
            "FLIGHT_DATA_PROVIDER=%s is not implemented; flight lookup stays off", name
        )
        return None
    if factory is FakeFlightProvider:
        # 生成的数据（gen_itineraries 的产物）通过这个路径叠加；文件不存在就跳过，
        # 所以不生成也能正常跑手写的四个场景。
        raw_extra = str(getattr(settings, "FLIGHT_DATA_EXTRA_FIXTURE", "") or "").strip()
        extra_paths = [pathlib.Path(raw_extra)] if raw_extra else []
        return FakeFlightProvider(extra_paths=extra_paths)
    return factory()
