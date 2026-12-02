from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError

from pybinbot import BinbotApi, FuturesMarketSnapshot, MarketObservation


def snapshot_payload() -> dict:
    return {
        "symbol": "XBTUSDTM",
        "captured_at": 1_796_000_000.5,
        "sources": {
            "contract": {
                "observed_at": 1_796_000_000.1,
                "data": {"symbol": "XBTUSDTM", "multiplier": 0.001},
            },
            "trades": {"observed_at": 1_796_000_000.2, "error": "Timeout"},
        },
    }


@pytest.fixture
def api() -> BinbotApi:
    with patch.object(BinbotApi, "_login_service_account"):
        return BinbotApi("https://example.com", "service@example.com", "password")


def test_futures_market_reads_bare_snapshot_with_a_long_timeout(api, monkeypatch):
    request = Mock(return_value=snapshot_payload())
    monkeypatch.setattr(api, "request", request)

    result = api.get_futures_market("xbtusdtm")

    request.assert_called_once_with(
        url="https://example.com/charts/futures-market",
        params={"symbol": "XBTUSDTM"},
        timeout=(5, 90),
    )
    assert isinstance(result, FuturesMarketSnapshot)
    assert result.symbol == "XBTUSDTM"
    assert isinstance(result.sources["contract"], MarketObservation)
    assert result.sources["contract"].data["multiplier"] == 0.001


def test_futures_market_keeps_a_failed_source_as_an_explicit_error(api, monkeypatch):
    monkeypatch.setattr(api, "request", Mock(return_value=snapshot_payload()))

    trades = api.get_futures_market("XBTUSDTM").sources["trades"]

    assert trades.data is None
    assert trades.error == "Timeout"


def test_futures_market_rejects_a_snapshot_without_sources(api, monkeypatch):
    payload = snapshot_payload()
    del payload["sources"]
    monkeypatch.setattr(api, "request", Mock(return_value=payload))

    with pytest.raises(ValidationError):
        api.get_futures_market("XBTUSDTM")
