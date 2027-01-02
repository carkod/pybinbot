"""Hyperliquid futures client: contract rules, order shape, trigger orders,
order state, account checks and transport.

The SDK's Info and Exchange objects are faked with Hyperliquid-shaped data.
No request leaves the machine.
"""

import subprocess
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
from hyperliquid.utils.error import ClientError, ServerError

from pybinbot import HyperliquidOrderRejected, OrderRejected
from pybinbot import (
    FuturesExchange,
    HyperliquidAccountErrors,
    HyperliquidErrors,
    HyperliquidFutures,
    HyperliquidFuturesPublic,
    HyperliquidKlineIntervals,
    HyperliquidRateLimiter,
    OrderSide,
    OrderStatus,
    Position,
    StopDirection,
    TimeInForce,
    TriggerPriceType,
)

ACCOUNT = "0x" + "a" * 40
AGENT = "0x" + "b" * 40
CLOID = "0x" + "c" * 32

META_MAIN = {
    "universe": [
        {"name": "BTC", "szDecimals": 5, "maxLeverage": 40, "marginTableId": 56},
        {"name": "GALA", "szDecimals": 0, "maxLeverage": 3, "marginTableId": 3},
        {
            "name": "OLD",
            "szDecimals": 0,
            "maxLeverage": 3,
            "marginTableId": 3,
            "isDelisted": True,
        },
    ],
    "collateralToken": 0,
    "marginTables": [
        [
            56,
            {
                "description": "tiered 40x",
                "marginTiers": [
                    {"lowerBound": "0.0", "maxLeverage": 40},
                    {"lowerBound": "150000000.0", "maxLeverage": 20},
                ],
            },
        ]
    ],
}
META_XYZ = {
    "universe": [
        {"name": "xyz:TSLA", "szDecimals": 3, "maxLeverage": 20, "marginTableId": 20}
    ],
    "marginTables": [],
    "collateralToken": 0,
}
META_FLX = {
    "universe": [
        {"name": "flx:TSLA", "szDecimals": 2, "maxLeverage": 10, "marginTableId": 10}
    ],
    "marginTables": [],
    "collateralToken": 360,
}
METAS = {"": META_MAIN, "xyz": META_XYZ, "flx": META_FLX}
SPOT_META = {"tokens": [{"index": 0, "name": "USDC"}, {"index": 360, "name": "USDH"}]}


def ok(statuses: list[Any] | None = None) -> dict[str, Any]:
    return {
        "status": "ok",
        "response": {"type": "order", "data": {"statuses": statuses or []}},
    }


def order_status(status: str = "open", **overrides: Any) -> dict[str, Any]:
    order = {
        "coin": "BTC",
        "side": "B",
        "limitPx": "49679",
        "sz": "0.002",
        "oid": 111,
        "timestamp": 1000,
        "triggerCondition": "N/A",
        "isTrigger": False,
        "triggerPx": "0.0",
        "isPositionTpsl": False,
        "reduceOnly": False,
        "orderType": "Limit",
        "origSz": "0.002",
        "tif": "Gtc",
        "cloid": CLOID,
    }
    order.update(overrides)
    return {
        "status": "order",
        "order": {"order": order, "status": status, "statusTimestamp": 2000},
    }


def fill(**overrides: Any) -> dict[str, Any]:
    row = {
        "coin": "BTC",
        "px": "49680",
        "sz": "0.002",
        "side": "B",
        "time": 3000,
        "oid": 111,
        "tid": 9001,
        "fee": "0.0447",
    }
    row.update(overrides)
    return row


@pytest.fixture
def api() -> Any:
    client: Any = HyperliquidFutures(
        account_address=ACCOUNT,
        api_private_key="0x" + "1" * 64,
        rate_limiter=SimpleNamespace(wait=lambda weight: None),
    )
    client.__dict__["info"] = SimpleNamespace(
        meta=Mock(side_effect=lambda dex="": METAS[dex]),
        spot_meta=Mock(return_value=SPOT_META),
        all_mids=Mock(return_value={"BTC": "49680.5", "GALA": "0.000908"}),
        post=Mock(),
        l2_snapshot=Mock(),
        candles_snapshot=Mock(return_value=[]),
        funding_history=Mock(return_value=[]),
        user_role=Mock(return_value={"role": "agent", "data": {"user": ACCOUNT}}),
        query_user_abstraction_state=Mock(return_value="unifiedAccount"),
        extra_agents=Mock(
            return_value=[
                {"address": AGENT, "name": "binbot", "validUntil": 1806000000000}
            ]
        ),
        spot_user_state=Mock(return_value={"balances": []}),
        user_state=Mock(return_value={"assetPositions": []}),
        query_order_by_oid=Mock(return_value=order_status()),
        query_order_by_cloid=Mock(return_value=order_status()),
        user_fills=Mock(return_value=[]),
        user_fees=Mock(
            return_value={
                "userCrossRate": "0.00045",
                "activeReferralDiscount": "0.04",
            }
        ),
        user_fills_by_time=Mock(return_value=[]),
        frontend_open_orders=Mock(return_value=[]),
    )
    client.__dict__["exchange"] = SimpleNamespace(
        wallet=SimpleNamespace(address=AGENT),
        update_leverage=Mock(return_value={"status": "ok", "response": {}}),
        update_isolated_margin=Mock(return_value={"status": "ok", "response": {}}),
        order=Mock(return_value=ok([{"resting": {"oid": 111}}])),
        cancel=Mock(return_value=ok(["success"])),
        bulk_cancel=Mock(return_value=ok(["success"])),
    )
    return client


class TestContractRules:
    def test_spec_uses_coin_units_and_hyperliquid_price_rules(self, api: Any) -> None:
        spec = api.get_contract_spec("BTC")

        assert spec.multiplier == 1.0
        assert spec.lot_size == spec.min_size == 0.00001
        assert spec.tick_size == 0.1  # 6 - szDecimals decimals at most
        assert spec.price_significant_figures == 5
        assert spec.max_leverage == 40
        assert spec.min_notional == 10.0
        assert spec.settle_currency == "USDC"

    def test_hip3_coin_reads_its_own_dex(self, api: Any) -> None:
        spec = api.get_contract_spec("xyz:TSLA")

        assert spec.max_leverage == 20
        api.info.meta.assert_called_once_with(dex="xyz")

    def test_delisted_and_unknown_coins_are_rejected(self, api: Any) -> None:
        with pytest.raises(ValueError, match="delisted"):
            api.get_contract_spec("OLD")
        with pytest.raises(ValueError, match="no perp"):
            api.get_contract_spec("NOPE")

    def test_metadata_is_cached(self, api: Any) -> None:
        api.get_contract_spec("BTC")
        api.get_contract_spec("GALA")

        assert api.info.meta.call_count == 1

    def test_price_rounds_to_five_significant_figures(self, api: Any) -> None:
        assert api._format_price("BTC", 49679.37) == 49679
        assert api._format_price("GALA", 0.0012345) == 0.001235

    def test_size_rounds_down_to_size_decimals(self, api: Any) -> None:
        assert api._format_size("BTC", 0.0023459, 49680, reduce_only=False) == 0.00234

    def test_opening_order_below_ten_usdc_is_rejected(self, api: Any) -> None:
        with pytest.raises(ValueError, match="minimum of 10"):
            api._format_size("BTC", 0.0001, 49680, reduce_only=False)

    def test_reduce_only_exit_may_be_below_ten_usdc(self, api: Any) -> None:
        assert api._format_size("BTC", 0.0001, 49680, reduce_only=True) == 0.0001

    def test_max_leverage_uses_the_margin_tier_for_the_notional(self, api: Any) -> None:
        assert api.get_max_allowed_leverage("BTC", 1_000) == 40
        assert api.get_max_allowed_leverage("BTC", 200_000_000) == 20
        assert api.get_max_allowed_leverage("GALA", 1_000) == 3


class TestOrders:
    def test_entry_sets_isolated_leverage_then_places_a_gtc_limit(
        self, api: Any
    ) -> None:
        order = api.place_futures_limit_order(
            symbol="BTC",
            side=OrderSide.buy,
            size=0.002,
            leverage=3,
            price=49679.37,
            client_oid=CLOID,
        )

        api.exchange.update_leverage.assert_called_once_with(3, "BTC", False)
        args, kwargs = api.exchange.order.call_args
        assert args[:5] == ("BTC", True, 0.002, 49679.0, {"limit": {"tif": "Gtc"}})
        assert kwargs["reduce_only"] is False
        assert str(kwargs["cloid"]) == CLOID
        assert order.order_id == "111"
        assert order.status == OrderStatus.NEW

    def test_post_only_is_alo(self, api: Any) -> None:
        api.place_futures_limit_order(
            symbol="BTC",
            side=OrderSide.buy,
            size=0.002,
            leverage=3,
            price=49679,
            post_only=True,
        )

        assert api.exchange.order.call_args.args[4] == {"limit": {"tif": "Alo"}}

    def test_fok_is_not_implemented(self, api: Any) -> None:
        with pytest.raises(NotImplementedError, match="FOK"):
            api.place_futures_limit_order(
                symbol="BTC",
                side=OrderSide.buy,
                size=0.002,
                leverage=3,
                price=49679,
                time_in_force=TimeInForce.fok,
            )

    def test_reduce_only_exit_does_not_change_leverage(self, api: Any) -> None:
        api.place_futures_limit_order(
            symbol="BTC",
            side=OrderSide.sell,
            size=0.002,
            leverage=3,
            price=49679,
            reduce_only=True,
        )

        api.exchange.update_leverage.assert_not_called()

    def test_market_exit_is_a_reduce_only_ioc_capped_five_percent_away(
        self, api: Any
    ) -> None:
        api.exchange.order.return_value = ok(
            [{"filled": {"totalSz": "0.002", "avgPx": "49600", "oid": 111}}]
        )
        api.place_futures_market_order(
            symbol="BTC", side=OrderSide.sell, size=0.002, leverage=3
        )

        args, kwargs = api.exchange.order.call_args
        # 49680.5 * 0.95 = 47196.475: a sell rounds up, never below the cap.
        assert args[3] == 47197.0
        assert args[4] == {"limit": {"tif": "Ioc"}}
        assert kwargs["reduce_only"] is True

    def test_buy_market_exit_cap_rounds_down_never_above_the_cap(
        self, api: Any
    ) -> None:
        api.place_futures_market_order(
            symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3
        )

        # 49680.5 * 1.05 = 52164.525
        assert api.exchange.order.call_args.args[3] == 52164.0

    @pytest.mark.parametrize(
        ("side", "expected"), [(OrderSide.buy, 49679.0), (OrderSide.sell, 49680.0)]
    )
    def test_limit_price_never_crosses_the_callers_limit(
        self, api: Any, side: OrderSide, expected: float
    ) -> None:
        api.place_futures_limit_order(
            symbol="BTC",
            side=side,
            size=0.002,
            leverage=3,
            price=49679.37,
            reduce_only=side == OrderSide.sell,
        )

        assert api.exchange.order.call_args.args[3] == expected

    def test_valid_limit_price_is_not_moved(self, api: Any) -> None:
        api.place_futures_limit_order(
            symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3, price=49679
        )

        assert api.exchange.order.call_args.args[3] == 49679.0

    def test_rejected_entry_does_not_change_leverage(self, api: Any) -> None:
        with pytest.raises(ValueError, match="minimum of 10"):
            api.place_futures_limit_order(
                symbol="BTC", side=OrderSide.buy, size=0.0001, leverage=3, price=49679
            )

        api.exchange.update_leverage.assert_not_called()
        api.exchange.order.assert_not_called()

    @pytest.mark.parametrize(
        ("side", "stop", "tpsl"),
        [
            (OrderSide.sell, StopDirection.down, "sl"),
            (OrderSide.buy, StopDirection.up, "sl"),
            (OrderSide.sell, StopDirection.up, "tp"),
            (OrderSide.buy, StopDirection.down, "tp"),
        ],
    )
    def test_trigger_direction_selects_stop_loss_or_take_profit(
        self, api: Any, side: OrderSide, stop: StopDirection, tpsl: str
    ) -> None:
        order = api.place_futures_stop_limit_order(
            symbol="BTC",
            side=side,
            size=0.002,
            leverage=3,
            price=47000,
            stop=stop,
            stop_price=47500.4,
        )

        args, kwargs = api.exchange.order.call_args
        assert args[3] == 47000.0
        assert args[4] == {
            "trigger": {"triggerPx": 47500.0, "isMarket": False, "tpsl": tpsl}
        }
        assert kwargs["reduce_only"] is True
        assert order.status == OrderStatus.NEW
        api.exchange.update_leverage.assert_not_called()

    def test_stop_market_triggers_on_mark_price_whatever_the_type_asked(
        self, api: Any
    ) -> None:
        api.place_futures_stop_market_order(
            symbol="BTC",
            side=OrderSide.sell,
            size=0.002,
            leverage=3,
            stop=StopDirection.down,
            stop_price=47500,
            stop_price_type=TriggerPriceType.trade_price,
        )

        trigger = api.exchange.order.call_args.args[4]["trigger"]
        assert trigger == {"triggerPx": 47500.0, "isMarket": True, "tpsl": "sl"}

    def test_refused_order_raises(self, api: Any) -> None:
        api.exchange.order.return_value = ok(
            [{"error": "Order must have minimum value of $10."}]
        )

        with pytest.raises(HyperliquidOrderRejected, match="minimum value"):
            api.place_futures_limit_order(
                symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3, price=49679
            )

    def test_a_refused_action_envelope_is_a_rejection(self, api: Any) -> None:
        api.exchange.order.return_value = {
            "status": "err",
            "response": "Insufficient margin to place order.",
        }

        with pytest.raises(HyperliquidOrderRejected) as caught:
            api.place_futures_limit_order(
                symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3, price=49679
            )

        assert caught.value.refused

    def test_an_unreadable_answer_is_not_a_rejection(self, api: Any) -> None:
        # The SDK answers this when it cannot decode the body. The exchange
        # may have applied the order, so nothing proves it was refused.
        api.exchange.order.return_value = {
            "error": "Could not parse JSON: <html>bad gateway</html>"
        }

        with pytest.raises(HyperliquidErrors) as caught:
            api.place_futures_limit_order(
                symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3, price=49679
            )

        assert not isinstance(caught.value, OrderRejected)
        assert not caught.value.refused
        assert "Could not parse JSON" in caught.value.message

    def test_a_client_error_is_a_rejection_but_a_timeout_is_not(self, api: Any) -> None:
        api.exchange.order.side_effect = ClientError(422, None, "bad order", None)

        with pytest.raises(HyperliquidOrderRejected) as rejected:
            api.place_futures_limit_order(
                symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3, price=49679
            )

        # A bare HTTP error is a rejection, but not an explicit refusal.
        assert rejected.value.status_code == 422
        assert not rejected.value.refused

        api.exchange.order.side_effect = ClientError(408, None, "timeout", None)

        with pytest.raises(HyperliquidErrors) as caught:
            api.place_futures_limit_order(
                symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3, price=49679
            )

        assert not isinstance(caught.value, OrderRejected)

    def test_a_server_error_is_not_a_rejection(self, api: Any) -> None:
        # The order may exist after a 5xx, so callers must not treat it as
        # refused.
        api.exchange.order.side_effect = ServerError(503, "busy")

        with pytest.raises(HyperliquidErrors) as caught:
            api.place_futures_limit_order(
                symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3, price=49679
            )

        assert not isinstance(caught.value, OrderRejected)

    @pytest.mark.parametrize(
        ("amount", "sent"), [(12.5, 12.5), (-5.0, -5.0), (10 / 3, 3.333333)]
    )
    def test_isolated_margin_is_added_or_removed(
        self, api: Any, amount: float, sent: float
    ) -> None:
        api.update_isolated_margin("BTC", amount)

        api.exchange.update_isolated_margin.assert_called_once_with(sent, "BTC")

    def test_refused_action_raises(self, api: Any) -> None:
        api.exchange.update_leverage.return_value = {
            "status": "err",
            "response": "Invalid leverage value",
        }

        with pytest.raises(HyperliquidErrors, match="Invalid leverage"):
            api.set_futures_leverage("BTC", 50)

    @pytest.mark.parametrize("client_oid", ["abc", "0x123", "g" * 32])
    def test_invalid_client_order_id_is_rejected(
        self, api: Any, client_oid: str
    ) -> None:
        with pytest.raises(ValueError, match="16 bytes"):
            api._cloid(client_oid)

    def test_uuid_client_order_id_is_accepted(self, api: Any) -> None:
        cloid = api._cloid("12345678-1234-1234-1234-1234567890ab")

        assert str(cloid) == "0x123456781234123412341234567890ab"


class TestAccountChecks:
    def test_main_wallet_key_is_refused(self, api: Any) -> None:
        api.exchange.wallet.address = ACCOUNT

        with pytest.raises(
            HyperliquidAccountErrors, match="belongs to the account address"
        ):
            api.verify_account()

    def test_unapproved_api_wallet_is_refused(self, api: Any) -> None:
        api.info.user_role.return_value = {"role": "missing"}

        with pytest.raises(HyperliquidAccountErrors, match="not approved"):
            api.verify_account()

    def test_standard_mode_account_is_refused(self, api: Any) -> None:
        api.info.query_user_abstraction_state.return_value = "disabled"

        with pytest.raises(HyperliquidAccountErrors, match="unified"):
            api.verify_account()

    def test_verified_account_reports_the_api_wallet_expiry(self, api: Any) -> None:
        result = api.verify_account()

        assert result["valid_until"] == 1806000000000
        assert result["mode"] == "unifiedAccount"

    def test_account_is_verified_once_before_trading(self, api: Any) -> None:
        for _ in range(2):
            api.place_futures_limit_order(
                symbol="BTC", side=OrderSide.buy, size=0.002, leverage=3, price=49679
            )

        assert api.info.user_role.call_count == 1

    def test_reads_need_no_key_but_trading_does(self) -> None:
        reader: Any = HyperliquidFutures(account_address=ACCOUNT)

        with pytest.raises(ValueError, match="API wallet private key"):
            _ = reader.exchange


class TestOrderState:
    def test_resting_order_is_new(self, api: Any) -> None:
        order = api.get_order("BTC", order_id="111")

        assert order.status == OrderStatus.NEW
        assert order.filled_size == 0
        api.info.query_order_by_oid.assert_called_once_with(ACCOUNT, 111)

    def test_order_keeps_hyperliquid_state_facts(self, api: Any) -> None:
        resting = api.get_order("BTC", order_id="111")

        assert resting.exchange_status == "open"
        assert resting.is_active is True
        assert resting.triggered is None
        assert resting.cancel_requested is False
        assert resting.closed_at is None

        api.info.query_order_by_oid.return_value = order_status("canceled")

        canceled = api.get_order("BTC", order_id="111")

        assert canceled.is_active is False
        assert canceled.cancel_requested is True
        assert canceled.closed_at == 2000

    def test_fired_trigger_order_is_triggered(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = order_status(
            "triggered", isTrigger=True, triggerPx="49000"
        )

        order = api.get_order("BTC", order_id="111")

        assert order.is_conditional
        assert order.triggered is True
        assert order.closed_at is None

    def test_filled_order_reads_its_price_from_fills(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = order_status("filled", sz="0.0")
        api.info.user_fills_by_time.return_value = [
            fill(tid=1, sz="0.0015", px="49680"),
            fill(tid=2, sz="0.0005", px="49700"),
            fill(tid=3, oid=222),
        ]

        order = api.get_order("BTC", order_id="111")

        assert order.status == OrderStatus.FILLED
        assert order.filled_size == pytest.approx(0.002)
        assert order.avg_price == pytest.approx(49685)

    def test_open_partial_fill_is_partially_filled(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = order_status("open", sz="0.001")
        api.info.user_fills_by_time.return_value = [fill(sz="0.001")]

        order = api.get_order("BTC", order_id="111")

        assert order.status == OrderStatus.PARTIALLY_FILLED
        assert order.filled_size == pytest.approx(0.001)

    def test_canceled_partial_fill_keeps_the_fill_and_is_canceled(
        self, api: Any
    ) -> None:
        api.info.query_order_by_oid.return_value = order_status(
            "marginCanceled", sz="0.001"
        )
        api.info.user_fills_by_time.return_value = [fill(sz="0.001")]

        order = api.get_order("BTC", order_id="111")

        assert order.status == OrderStatus.CANCELED
        assert order.filled_size == pytest.approx(0.001)

    def test_rejected_order(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = order_status("minTradeNtlRejected")

        assert api.get_order("BTC", order_id="111").status == OrderStatus.REJECTED

    def test_triggered_order_with_fills_is_filled(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = order_status(
            "triggered", isTrigger=True, orderType="Stop Market", reduceOnly=True
        )
        api.info.user_fills_by_time.return_value = [fill()]

        order = api.get_order("BTC", order_id="111")

        assert order.status == OrderStatus.FILLED
        assert order.is_conditional and order.order_type == "market"

    def test_unknown_order_is_none(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = {"status": "unknownOid"}

        assert api.get_order("BTC", order_id="111") is None

    def test_lookup_by_client_id(self, api: Any) -> None:
        api.get_order("BTC", client_oid=CLOID)

        assert str(api.info.query_order_by_cloid.call_args.args[1]) == CLOID

    def test_order_lookup_needs_an_identifier(self, api: Any) -> None:
        with pytest.raises(ValueError):
            api.get_order("BTC")

    def test_partial_fill_history_gives_no_average_price(self, api: Any) -> None:
        # 0.004 BTC filled in two fills; the first is no longer available.
        api.info.query_order_by_oid.return_value = order_status(
            "filled", origSz="0.004", sz="0.0"
        )
        api.info.user_fills_by_time.return_value = [
            fill(tid=2, sz="0.002", px="50000", time=20)
        ]

        order = api.get_order("BTC", order_id="111")

        assert order.filled_size == pytest.approx(0.004)
        assert order.avg_price == 0

    def test_partial_fill_history_keeps_the_confirmed_quantity_only(
        self, api: Any
    ) -> None:
        api.info.query_order_by_oid.return_value = order_status(
            "filled", origSz="0.004", sz="0.0"
        )
        api.info.user_fills_by_time.return_value = [
            fill(tid=2, sz="0.002", px="50000", time=20)
        ]

        assert api.get_order_execution("111", "BTC") == (pytest.approx(0.004), 0, 0)

    def test_fills_are_read_by_time_from_the_order_creation(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = order_status(
            "filled", sz="0.0", timestamp=1234
        )

        api.get_order("BTC", order_id="111")

        assert api.info.user_fills_by_time.call_args.args == (ACCOUNT, 1234)

    def test_fills_by_time_page_forward_and_drop_repeated_trades(
        self, api: Any
    ) -> None:
        first_page = [fill(tid=n, sz="0.000001", time=n) for n in range(2000)]
        second_page = [
            fill(tid=1999, sz="0.000001", time=1999),
            fill(tid=2000, sz="0.000001", time=2000),
        ]
        api.info.user_fills_by_time.side_effect = [first_page, second_page]

        fills = api.list_fills("BTC", "111", start_at=0)

        assert len(fills) == 2001
        assert api.info.user_fills_by_time.call_args_list[1].args[1] == 1999

    def test_unknown_order_status_falls_back_to_recent_fills(self, api: Any) -> None:
        # The status endpoint no longer knows the order; its fill is recent.
        api.info.query_order_by_oid.return_value = {"status": "unknownOid"}
        api.info.user_fills.return_value = [
            fill(tid=1, sz="2", px="100", time=7),
            fill(tid=2, oid=222, sz="5", px="90", time=8),
        ]

        assert api.get_order_execution("111", "BTC") == (2, 100, 7)

    def test_unknown_order_in_a_full_fill_window_has_no_confirmed_price(
        self, api: Any
    ) -> None:
        # 2000 rows: older fills of the order may be outside the window.
        api.info.query_order_by_oid.return_value = {"status": "unknownOid"}
        other_orders = [fill(tid=n, oid=222, time=n) for n in range(1999)]
        api.info.user_fills.return_value = [
            fill(tid=5000, sz="2", px="100", time=9000),
            *other_orders,
        ]

        assert api.get_order_execution("111", "BTC") == (2, 0, 0)

    def test_execution_reads_the_status_and_the_fills_once(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = order_status("filled", sz="0.0")
        api.info.user_fills_by_time.return_value = [fill(sz="0.002", px="100")]

        api.get_order_execution("111", "BTC")

        assert api.info.query_order_by_oid.call_count == 1
        assert api.info.user_fills_by_time.call_count == 1

    def test_unknown_order_has_no_execution(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = {"status": "unknownOid"}

        assert api.get_order_execution("111", "BTC") == (0, 0, 0)

    def test_execution_from_fills(self, api: Any) -> None:
        api.info.query_order_by_oid.return_value = order_status("filled", sz="0.0")
        api.info.user_fills_by_time.return_value = [
            fill(tid=1, sz="0.001", px="100", time=10),
            fill(tid=2, sz="0.001", px="110", time=20),
        ]

        assert api.get_order_execution("111", "BTC") == (
            pytest.approx(0.002),
            pytest.approx(105),
            20,
        )

    def test_unconfirmed_execution_reports_no_price(self, api: Any) -> None:
        assert api.get_order_execution("111", "BTC") == (0, 0, 0)

    def test_fills_map_side_and_fee(self, api: Any) -> None:
        api.info.user_fills.return_value = [fill(side="A")]

        [only] = api.list_fills("BTC", "111")

        assert only.side == OrderSide.sell
        assert only.fee == pytest.approx(0.0447)

    def test_protective_orders_map_stop_and_take_profit(self, api: Any) -> None:
        api.info.frontend_open_orders.return_value = [
            {
                "coin": "BTC",
                "side": "A",
                "sz": "0.002",
                "oid": 1,
                "isTrigger": True,
                "reduceOnly": True,
                "orderType": "Stop Market",
                "triggerPx": "47500",
                "limitPx": "47500",
                "timestamp": 5,
            },
            {
                "coin": "BTC",
                "side": "A",
                "sz": "0.002",
                "oid": 2,
                "isTrigger": True,
                "reduceOnly": True,
                "orderType": "Take Profit Limit",
                "triggerPx": "52000",
                "limitPx": "51900",
                "timestamp": 6,
            },
            {"coin": "BTC", "side": "B", "oid": 3, "isTrigger": False},
            {"coin": "GALA", "side": "A", "oid": 4, "isTrigger": True},
        ]

        stop, take = api.list_protective_orders("BTC")

        assert (stop.order_id, stop.trigger_direction, stop.limit_price) == (
            "1",
            StopDirection.down,
            None,
        )
        assert (take.order_id, take.trigger_direction, take.limit_price) == (
            "2",
            StopDirection.up,
            51900,
        )

    def test_cancel_all_cancels_normal_orders_only(self, api: Any) -> None:
        api.info.frontend_open_orders.return_value = [
            {"coin": "BTC", "oid": 1, "isTrigger": False},
            {"coin": "BTC", "oid": 2, "isTrigger": True},
            {"coin": "GALA", "oid": 3, "isTrigger": False},
        ]

        assert api.cancel_all_futures_orders("BTC") == ["1"]
        api.exchange.bulk_cancel.assert_called_once_with([{"coin": "BTC", "oid": 1}])

    def test_cancel_protective_orders_by_id(self, api: Any) -> None:
        api.exchange.bulk_cancel.return_value = ok(["success", "success"])

        assert api.cancel_protective_orders("BTC", ["5", "6"]) == ["5", "6"]

        api.exchange.bulk_cancel.assert_called_once_with(
            [{"coin": "BTC", "oid": 5}, {"coin": "BTC", "oid": 6}]
        )

    def test_no_protective_ids_sends_no_cancel(self, api: Any) -> None:
        assert api.cancel_protective_orders("BTC", []) == []
        api.exchange.bulk_cancel.assert_not_called()

    def test_cancel_reports_the_acknowledgement(self, api: Any) -> None:
        assert api.cancel_order("BTC", "111") is True
        api.exchange.cancel.assert_called_once_with("BTC", 111)

    def test_fills_of_the_symbol_in_a_time_window(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [
            fill(tid=1),
            fill(tid=2, oid=222, time=4000),
            fill(tid=3, time=6000),
            fill(tid=4, coin="GALA"),
        ]

        fills = api.list_fills("BTC", start_at=1000, end_at=5000)

        # Every order's fills of the symbol, up to the end of the window.
        assert [(f.order_id, f.trade_id) for f in fills] == [("111", "1"), ("222", "2")]
        assert api.info.user_fills_by_time.call_args.args == (ACCOUNT, 1000)

    def test_an_incomplete_fill_raises(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [fill(tid=None)]

        with pytest.raises(ValueError, match="incomplete fill"):
            api.list_fills("BTC", "111", start_at=1000)


class TestCollateral:
    def position_state(self, coin: str, pnl: str) -> dict[str, Any]:
        return {
            "assetPositions": [
                {
                    "position": {
                        "coin": coin,
                        "szi": "1",
                        "entryPx": "400",
                        "positionValue": "400",
                        "unrealizedPnl": pnl,
                    }
                }
            ]
        }

    def test_contract_settles_in_its_dex_collateral(self, api: Any) -> None:
        assert api.get_contract_spec("BTC").settle_currency == "USDC"
        assert api.get_contract_spec("xyz:TSLA").settle_currency == "USDC"
        assert api.get_contract_spec("flx:TSLA").settle_currency == "USDH"

    def test_positions_are_grouped_by_collateral(self, api: Any) -> None:
        api.perp_dexs = ("", "flx")
        api.info.user_state.side_effect = lambda address, dex: (
            self.position_state("flx:TSLA", "5")
            if dex == "flx"
            else self.position_state("BTC", "1")
        )

        assert [p.symbol for p in api.list_positions("USDC")] == ["BTC"]
        assert [p.symbol for p in api.list_positions("USDH")] == ["flx:TSLA"]
        assert api.list_positions("USDT") == []

    def test_usdc_equity_excludes_pnl_in_another_collateral(self, api: Any) -> None:
        api.perp_dexs = ("", "flx")
        api.info.spot_user_state.return_value = {
            "balances": [{"coin": "USDC", "total": "100", "hold": "0"}]
        }
        api.info.user_state.side_effect = lambda address, dex: (
            self.position_state("flx:TSLA", "5")
            if dex == "flx"
            else self.position_state("BTC", "1")
        )

        assert api.get_balance("USDC").equity == 101

    def test_unknown_collateral_token_is_refused(self, api: Any) -> None:
        api.info.spot_meta.return_value = {"tokens": [{"index": 0, "name": "USDC"}]}

        with pytest.raises(ValueError, match="unknown collateral token"):
            api.get_contract_spec("flx:TSLA")


class TestAccountData:
    def test_long_and_short_positions(self, api: Any) -> None:
        api.info.user_state.return_value = {
            "assetPositions": [
                {
                    "position": {
                        "coin": "BTC",
                        "szi": "-0.002",
                        "entryPx": "50000",
                        "positionValue": "99.36",
                        "leverage": {"type": "isolated", "value": 3},
                        "liquidationPx": "66000",
                        "unrealizedPnl": "0.64",
                    }
                },
                {"position": {"coin": "GALA", "szi": "0"}},
            ]
        }

        position = api.get_position("BTC")

        assert position.side == Position.short
        assert position.quantity == pytest.approx(0.002)
        assert position.mark_price == pytest.approx(49680)
        assert position.leverage == 3
        assert api.get_position("GALA") is None

    def test_list_positions_reads_every_configured_dex(self, api: Any) -> None:
        api.list_positions("USDC")

        assert [call.args[1] for call in api.info.user_state.call_args_list] == [
            "",
            "xyz",
        ]

    def test_list_positions_in_another_currency_is_empty(self, api: Any) -> None:
        assert api.list_positions("USDT") == []
        api.info.user_state.assert_not_called()

    def test_unified_balance_subtracts_holds_and_adds_unrealised_pnl(
        self, api: Any
    ) -> None:
        api.info.spot_user_state.return_value = {
            "balances": [{"coin": "USDC", "total": "100", "hold": "30"}]
        }
        api.info.user_state.return_value = {
            "assetPositions": [
                {
                    "position": {
                        "coin": "BTC",
                        "szi": "0.002",
                        "entryPx": "49000",
                        "positionValue": "99.36",
                        "unrealizedPnl": "1.5",
                    }
                }
            ]
        }

        balance = api.get_balance("USDC")

        assert balance.available == 70
        # One BTC position is reported by each of the two DEX reads here.
        assert balance.equity == 103


class TestMarketData:
    def test_completed_klines_skip_the_open_candle_and_estimate_turnover(
        self, api: Any
    ) -> None:
        minute = 60_000
        api.info.candles_snapshot.return_value = [
            {"t": 0, "o": "1", "h": "3", "l": "1", "c": "2", "v": "10"},
            {"t": 15 * minute, "o": "2", "h": "2", "l": "2", "c": "2", "v": "5"},
        ]

        klines = api.get_completed_klines("BTC", 15, 5, now_ms=20 * minute)

        assert klines == [[0, 1.0, 3.0, 1.0, 2.0, 10.0, 20.0]]
        args = api.info.candles_snapshot.call_args.args
        assert args[:2] == ("BTC", "15m")

    def test_klines_accept_kucoin_interval_names(self, api: Any) -> None:
        api.get_ui_klines("BTC", "15min", limit=10, end_time=1_000_000)

        assert api.info.candles_snapshot.call_args.args[1] == "15m"

    def test_klines_without_a_limit_cover_500_candles(self, api: Any) -> None:
        api.get_ui_klines("BTC", "15min", end_time=1_000_000_000)

        start, end = api.info.candles_snapshot.call_args.args[2:4]
        assert end - start == 500 * 15 * 60_000

    def test_mark_price_and_open_interest_from_asset_contexts(self, api: Any) -> None:
        api.info.post.return_value = [
            {"universe": [{"name": "BTC"}, {"name": "OLD", "isDelisted": True}]},
            [{"markPx": "49681", "openInterest": "1234.5"}, {"markPx": "1"}],
        ]

        assert api.get_mark_price("BTC") == 49681
        assert api.get_open_interest("BTC") == "1234.5"
        assert "OLD" not in api.get_asset_contexts()

    def test_ticker_is_the_mid_price(self, api: Any) -> None:
        assert api.get_ticker_price("BTC") == 49680.5

    def test_order_book_levels(self, api: Any) -> None:
        api.info.l2_snapshot.return_value = {
            "coin": "BTC",
            "time": 7,
            "levels": [
                [{"px": "49598", "sz": "1", "n": 4}],
                [{"px": "49599", "sz": "2", "n": 5}],
            ],
        }

        book = api.get_order_book("BTC")

        assert book.bids == [(49598.0, 1.0)] and book.asks == [(49599.0, 2.0)]

    def test_funding_history_pages_forward_and_filters_the_window(
        self, api: Any
    ) -> None:
        first = [{"fundingRate": "0.0001", "time": t} for t in range(500)]
        second = [{"fundingRate": "0.0002", "time": 500}]
        api.info.funding_history.side_effect = [first, second]

        points = api.get_public_funding_history("BTC", 10, 500)

        assert len(points) == 491
        assert api.info.funding_history.call_args_list[1].args[1] == 500

    def test_open_interest_history_is_not_implemented(self, api: Any) -> None:
        with pytest.raises(NotImplementedError):
            api.get_open_interest_history("BTC")


class TestTransport:
    def test_failed_sdk_load_raises_a_hyperliquid_error(self) -> None:
        """Creating the SDK client sends requests; a refusal must not escape
        as a raw SDK error."""
        client: Any = HyperliquidFutures(
            account_address=ACCOUNT,
            rate_limiter=SimpleNamespace(wait=lambda weight: None),
        )
        with (
            patch(
                "pybinbot.apis.hyperliquid.rest.Info",
                Mock(side_effect=ServerError(503, "busy")),
            ),
            patch("pybinbot.apis.hyperliquid.rest.time.sleep"),
            pytest.raises(HyperliquidErrors, match="busy"),
        ):
            client.get_contract_spec("BTC")

    def test_sdk_load_is_retried_and_a_failure_is_not_cached(self) -> None:
        client: Any = HyperliquidFutures(
            account_address=ACCOUNT,
            rate_limiter=SimpleNamespace(wait=lambda weight: None),
        )
        loaded = SimpleNamespace(meta=Mock(return_value=META_MAIN))
        info = Mock(side_effect=[ClientError(429, None, "slow down", {}), loaded])
        with (
            patch("pybinbot.apis.hyperliquid.rest.Info", info),
            patch("pybinbot.apis.hyperliquid.rest.time.sleep"),
        ):
            assert client.info is loaded

        failing: Any = HyperliquidFutures(
            account_address=ACCOUNT,
            rate_limiter=SimpleNamespace(wait=lambda weight: None),
        )
        refused = Mock(side_effect=[ClientError(422, None, "bad", {}), loaded])
        with patch("pybinbot.apis.hyperliquid.rest.Info", refused):
            with pytest.raises(HyperliquidErrors):
                _ = failing.info
            assert failing.info is loaded

    def test_failed_exchange_load_raises_a_hyperliquid_error(self) -> None:
        client: Any = HyperliquidFutures(
            account_address=ACCOUNT,
            api_private_key="0x" + "1" * 64,
            rate_limiter=SimpleNamespace(wait=lambda weight: None),
        )
        with (
            patch(
                "hyperliquid.exchange.Exchange",
                Mock(side_effect=ClientError(403, None, "forbidden", {})),
            ),
            pytest.raises(HyperliquidErrors, match="forbidden"),
        ):
            _ = client.exchange

    def test_importing_pybinbot_does_not_load_the_signing_stack(self) -> None:
        """eth_account pulls in the ckzg C extension, which enables the GIL
        on free-threaded Python. binquant imports pybinbot for market data
        and must keep the GIL off, so only a client that signs loads it."""
        loaded = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, pybinbot; "
                "print(sorted(m for m in ('eth_account', 'ckzg', "
                "'hyperliquid.exchange') if m in sys.modules))",
            ],
            capture_output=True,
            text=True,
            check=True,
        )

        assert loaded.stdout.strip() == "[]"

    def test_client_creation_makes_no_request(self) -> None:
        with patch("pybinbot.apis.hyperliquid.rest.Info") as info:
            HyperliquidFutures(account_address=ACCOUNT)

        info.assert_not_called()

    def test_rate_limit_answer_is_retried(self, api: Any) -> None:
        limited = ClientError(429, None, "rate limited", {})
        api.info.all_mids.side_effect = [limited, {"BTC": "1"}]

        with patch("pybinbot.apis.hyperliquid.rest.time.sleep"):
            assert api.get_ticker_price("BTC") == 1

    def test_other_client_errors_raise(self, api: Any) -> None:
        api.info.all_mids.side_effect = ClientError(422, None, "bad request", {})

        with pytest.raises(HyperliquidErrors, match="bad request"):
            api.get_ticker_price("BTC")

    def test_rate_limiter_waits_for_weight(self) -> None:
        limiter = HyperliquidRateLimiter(max_weight=20, window_seconds=60)
        limiter.wait(20)

        with (
            patch("pybinbot.apis.hyperliquid.rest.time.sleep") as sleep,
            patch(
                "pybinbot.apis.hyperliquid.rest.time.monotonic",
                side_effect=[0.0, 61.0],
            ),
        ):
            limiter._calls[0] = (0.0, 20)
            limiter.wait(2)

        sleep.assert_called_once()

    def test_hyperliquid_client_implements_the_futures_interface(self) -> None:
        assert isinstance(HyperliquidFutures(account_address=ACCOUNT), FuturesExchange)

    def test_kline_intervals_map_minutes(self) -> None:
        assert HyperliquidKlineIntervals.from_minutes(60).value == "1h"
        assert HyperliquidKlineIntervals.from_kucoin("1day").value == "1d"


def test_account_errors_are_hyperliquid_errors() -> None:
    error = HyperliquidAccountErrors("not approved")

    assert isinstance(error, HyperliquidErrors)
    assert error.endpoint == "verify_account"


def test_public_client_reads_market_data_without_credentials() -> None:
    public: Any = HyperliquidFuturesPublic(
        rate_limiter=SimpleNamespace(wait=lambda weight: None)
    )
    public.__dict__["info"] = SimpleNamespace(
        meta=Mock(return_value=META_MAIN),
        spot_meta=Mock(return_value=SPOT_META),
        all_mids=Mock(return_value={"GALA": "0.000908"}),
    )

    assert public.get_contract_spec("GALA").max_leverage == 3
    assert public.get_contract_spec("GALA").taker_fee_rate is None
    assert public.get_ticker_price("GALA") == 0.000908
    assert not hasattr(public, "get_balance")
    assert not isinstance(public, FuturesExchange)


class TestPositionCosts:
    def test_account_fees_are_read_once_for_many_symbols(self, api: Any) -> None:
        api.get_taker_fee_rate("BTC")
        api.get_taker_fee_rate("GALA")
        api.info.user_fees.assert_called_once_with(ACCOUNT)

    def test_main_dex_taker_rate_applies_the_referral_discount(self, api: Any) -> None:
        assert api.get_taker_fee_rate("BTC") == pytest.approx(0.000432)

    @pytest.mark.parametrize(
        "scale,growth,expected",
        [
            ("1.0", None, 0.000864),
            ("1.0", "enabled", 0.0000864),
            ("0.5", None, 0.000648),
        ],
    )
    def test_hip3_taker_rate_follows_the_asset_fee_scale(
        self, api: Any, scale: str, growth: str | None, expected: float
    ) -> None:
        api._asset = Mock(
            return_value={"deployerFeeScale": scale, "growthMode": growth}
        )
        assert api.get_taker_fee_rate("xyz:TSLA") == pytest.approx(expected)

    def test_contract_spec_carries_the_account_taker_rate(self, api: Any) -> None:
        assert api.get_contract_spec("BTC").taker_fee_rate == pytest.approx(0.000432)

    def test_contract_spec_without_an_account_has_no_rate(self, api: Any) -> None:
        api.account_address = ""

        assert api.get_contract_spec("BTC").taker_fee_rate is None
        api.info.user_fees.assert_not_called()

    def test_order_formatting_does_not_read_account_fees(self, api: Any) -> None:
        api._format_size("BTC", 1.0, 50000.0, True)
        api._format_price("BTC", 50000.0)

        api.info.user_fees.assert_not_called()

    @staticmethod
    def opener(**overrides: Any) -> dict[str, Any]:
        row = {
            "tid": 1,
            "time": 3000,
            "startPosition": "0.0",
            "closedPnl": "0",
            "fee": "1",
            "sz": "1",
        }
        return fill(**(row | overrides))

    @classmethod
    def closer(cls, **overrides: Any) -> dict[str, Any]:
        row = {
            "tid": 2,
            "time": 4000,
            "side": "A",
            "startPosition": "1",
            "closedPnl": "10",
        }
        return cls.opener(**(row | overrides))

    def test_realised_pnl_is_closed_pnl_less_fill_fees(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [self.opener(), self.closer()]
        assert api.get_position_realised_pnl("BTC", 2000) == pytest.approx(8)

    def test_a_reopened_position_does_not_change_the_old_total(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [
            self.opener(),
            self.closer(),
            self.opener(tid=3, time=5000),
        ]
        assert api.get_position_realised_pnl("BTC", 2000) == pytest.approx(8)

    def test_a_reversal_counts_only_the_closing_part_of_its_fee(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [
            self.opener(),
            self.closer(sz="4"),
        ]
        assert api.get_position_realised_pnl("BTC", 2000) == pytest.approx(8.75)

    def test_an_add_in_the_opening_millisecond_is_counted(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [
            self.opener(tid=2, startPosition="1"),
            self.opener(),
            self.closer(tid=3, sz="2", startPosition="2"),
        ]
        assert api.get_position_realised_pnl("BTC", 2000) == pytest.approx(7)

    def trade(
        self, tid: int, time: int, side: str, start: str, pnl: str = "0", **more: Any
    ) -> dict[str, Any]:
        return self.opener(
            tid=tid,
            time=time,
            side=side,
            startPosition=start,
            closedPnl=pnl,
            **more,
        )

    @pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (2, 0, 1)])
    def test_tied_fills_count_in_any_response_order(
        self, api: Any, order: tuple[int, ...]
    ) -> None:
        tied = [
            self.trade(2, 4000, "B", "1"),
            self.trade(3, 4000, "A", "2", "4"),
            self.trade(4, 4000, "A", "1", "10"),
        ]
        api.info.user_fills_by_time.return_value = [
            self.opener(),
            *(tied[index] for index in order),
        ]
        assert api.get_position_realised_pnl("BTC", 2000) == pytest.approx(10)

    def test_a_close_and_reopen_in_one_millisecond_is_unavailable(
        self, api: Any
    ) -> None:
        api.info.user_fills_by_time.return_value = [
            self.opener(),
            self.closer(),
            self.opener(tid=3, time=4000),
        ]
        with pytest.raises(ValueError, match="no known order"):
            api.get_position_realised_pnl("BTC", 2000)

    def test_a_position_opened_by_a_reversal_pays_its_share_of_the_fee(
        self, api: Any
    ) -> None:
        api.info.user_fills_by_time.return_value = [
            self.trade(1, 3000, "A", "1", "10", sz="4"),
            self.trade(2, 4000, "B", "-3", "6", sz="3"),
        ]
        assert api.get_position_realised_pnl("BTC", 3000) == pytest.approx(4.25)

    def test_an_older_position_is_skipped(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [
            self.closer(tid=1, time=3000, closedPnl="99"),
            self.opener(tid=2, time=4000),
            self.closer(tid=3, time=5000),
        ]
        assert api.get_position_realised_pnl("BTC", 2000) == pytest.approx(8)

    def test_a_missing_middle_fill_is_unavailable(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [
            self.opener(),
            self.closer(startPosition="2", sz="2"),
        ]
        with pytest.raises(ValueError, match="a gap"):
            api.get_position_realised_pnl("BTC", 2000)

    def test_a_missing_opener_makes_the_total_unavailable(self, api: Any) -> None:
        api.info.user_fills_by_time.return_value = [self.closer()]
        with pytest.raises(ValueError, match="no position that opens"):
            api.get_position_realised_pnl("BTC", 2000)

    def test_a_full_fill_window_is_unavailable(self, api: Any, monkeypatch) -> None:
        monkeypatch.setattr(
            "pybinbot.apis.hyperliquid.futures.FILLS_RETAINED", 2, raising=True
        )
        api.info.user_fills_by_time.return_value = [self.opener(), self.closer()]
        with pytest.raises(ValueError, match="dropped"):
            api.get_position_realised_pnl("BTC", 2000)

    @pytest.mark.parametrize("rows", [[], [fill()]], ids=["no-fills", "no-pnl"])
    def test_unknown_costs_are_never_zero(self, api: Any, rows: list) -> None:
        api.info.user_fills_by_time.return_value = rows
        with pytest.raises(ValueError):
            api.get_position_realised_pnl("BTC", 2000)
