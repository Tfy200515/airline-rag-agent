"""航班状态工具与模拟数据源。

这一组用例盯的不是"能不能查到"，而是三件更容易出错的事：

1. **查不到时不能有登机口**——数据源为空时，答案不许自己补一个。断言的是
   ``"dep_gate" not in payload``，不是"返回了 found: False"；后者在实现把
   登机口写成空字符串或 "--" 时照样通过。
2. **默认关闭真的等于不存在**——``register_flight_status_tools()`` 必须返回空列表，
   否则打开一个开关就悄悄改了所有既有评测。
3. **数据源炸了不能带走对话**——provider 抛异常时返回 found: False，不是向上冒泡。
"""

import json

import pytest

from app.agents.tools.flight_status import (
    lookup_flight_status,
    register_flight_status_tools,
)
from app.core.config import settings
from app.services.flight_data import get_flight_provider
from app.services.flight_data.base import FlightProvider, FlightStatus
from app.services.flight_data.fake import FakeFlightProvider


@pytest.mark.anyio
async def test_known_flight_returns_live_fields_and_is_labelled_simulated():
    provider = FakeFlightProvider()
    payload = await lookup_flight_status(provider, "MU5121")

    assert payload["found"] is True
    assert payload["flight_number"] == "MU5121"
    assert payload["dep_gate"] == "C12"
    assert payload["dep_terminal"] == "T2"
    # 演示数据必须自带标签，否则提示词无法要求答案声明"这是模拟数据"。
    assert payload["simulated"] is True
    assert payload["source"] == "simulated"


@pytest.mark.anyio
async def test_unknown_flight_has_no_gate_at_all():
    provider = FakeFlightProvider()
    payload = await lookup_flight_status(provider, "XX9999")

    assert payload["found"] is False
    # 关键断言：不是"登机口为空"，而是压根没有这个字段。
    assert "dep_gate" not in payload
    assert "dep_scheduled" not in payload


@pytest.mark.anyio
async def test_flight_number_is_normalised_before_lookup():
    provider = FakeFlightProvider()
    for typed in ("  mu5121 ", "MU 5121", "mu5121"):
        payload = await lookup_flight_status(provider, typed)
        assert payload["found"] is True, f"{typed!r} should have matched MU5121"
        assert payload["flight_number"] == "MU5121"


@pytest.mark.anyio
async def test_delayed_flight_reports_minutes():
    provider = FakeFlightProvider()
    payload = await lookup_flight_status(provider, "CA1831")

    assert payload["status"] == "delayed"
    assert payload["delay_minutes"] == 55
    assert payload["dep_estimated"] == "15:05"


@pytest.mark.anyio
async def test_same_number_on_another_date_is_not_found(tmp_path):
    """同号不同日不能套用别的日子的登机口——看着对，实际错。"""
    fixture = tmp_path / "flights.json"
    fixture.write_text(
        json.dumps(
            {
                "flights": {
                    "MU5121": {"date": "2027-01-05", "status": "scheduled", "dep_gate": "C12"}
                }
            }
        ),
        encoding="utf-8",
    )
    provider = FakeFlightProvider(fixture_path=fixture)

    same_day = await lookup_flight_status(provider, "MU5121", "2027-01-05")
    other_day = await lookup_flight_status(provider, "MU5121", "2027-01-06")

    assert same_day["found"] is True
    assert other_day["found"] is False
    assert "dep_gate" not in other_day


@pytest.mark.anyio
async def test_provider_failure_does_not_raise():
    class _Broken(FlightProvider):
        name = "broken"
        simulated = False

        async def get_status(self, flight_number, date=None):
            raise RuntimeError("upstream 502")

    payload = await lookup_flight_status(_Broken(), "MU5121")

    assert payload["found"] is False
    assert "dep_gate" not in payload


def test_provider_off_means_tool_is_not_registered(monkeypatch):
    """默认配置必须一个工具都不多注册，否则既有评测会跟着变。"""
    monkeypatch.setattr(settings, "FLIGHT_DATA_PROVIDER", "off", raising=False)
    assert get_flight_provider() is None
    assert register_flight_status_tools() == []


def test_provider_fake_registers_exactly_one_tool(monkeypatch):
    monkeypatch.setattr(settings, "FLIGHT_DATA_PROVIDER", "fake", raising=False)
    tools = register_flight_status_tools()

    assert len(tools) == 1
    assert tools[0].name == "get_flight_status"


def test_unknown_provider_name_stays_off(monkeypatch):
    """写错名字要退回到关闭，不能猜一个实现。"""
    monkeypatch.setattr(settings, "FLIGHT_DATA_PROVIDER", "airlabs", raising=False)
    assert get_flight_provider() is None


@pytest.mark.anyio
async def test_status_dataclass_drops_empty_fields():
    """空字段不进返回体：模型看不到占位符，就没有东西可读成数据。"""
    status = FlightStatus(flight_number="MU5121", status="scheduled", dep_gate="C12")
    payload = status.to_dict()

    assert payload["dep_gate"] == "C12"
    assert "dep_actual" not in payload
    assert "delay_minutes" not in payload
