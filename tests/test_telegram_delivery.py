import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telegram.error import BadRequest, RetryAfter, TimedOut

from pybinbot.shared.telegram_delivery import TelegramDelivery


@pytest.mark.parametrize(
    "message,expected",
    [
        (
            "<strong>Signal</strong> ratio <= 0.45 and >= 0.55",
            "<strong>Signal</strong> ratio &lt;= 0.45 and &gt;= 0.55",
        ),
        ("RSI (14) &lt; 30 and MACD &gt; -1", "RSI (14) &lt; 30 and MACD &gt; -1"),
        (
            "<a href='https://example.com/bots/123'>Dashboard</a>",
            '<a href="https://example.com/bots/123">Dashboard</a>',
        ),
    ],
)
def test_delivery_preserves_supported_html_and_escapes_comparisons(message, expected):
    delivery = TelegramDelivery(token="", chat_id="")
    assert delivery._sanitize_html(message) == expected


def test_initialization_loads_local_dotenv_without_overriding_environment(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_KEY", "")
    monkeypatch.delenv("TELEGRAM_BOT_KEY", raising=False)
    monkeypatch.setenv("TELEGRAM_USER_ID", "environment-chat")
    (tmp_path / ".env").write_text(
        'TELEGRAM_BOT_KEY="dotenv-token"\nTELEGRAM_USER_ID="dotenv-chat"\n'
    )
    with patch("pybinbot.shared.telegram_delivery.Bot"):
        delivery = TelegramDelivery()
    assert delivery.token == "dotenv-token"
    assert delivery.chat_id == "environment-chat"


def test_ephemeral_delivery_sends_each_attempt_without_cooldown():
    with (
        patch("pybinbot.shared.telegram_delivery.Bot"),
        patch("pybinbot.shared.telegram_delivery.post") as post,
    ):
        post.return_value.json.return_value = {"ok": True}
        delivery = TelegramDelivery(token="test-token", chat_id="test-chat")
        message = "<strong>Bot</strong> #BTCUSDTM\nStop loss condition hit @ 98"
        assert delivery.send_once(message) is True
        assert delivery.send_once(message) is True
    assert post.call_count == 2
    assert post.call_args.kwargs == {
        "json": {
            "chat_id": "test-chat",
            "text": message,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        },
        "timeout": 2,
    }


@pytest.mark.asyncio
async def test_async_delivery_preserves_links_and_disables_previews():
    with patch("pybinbot.shared.telegram_delivery.Bot") as bot:
        bot.return_value.send_message = AsyncMock()
        delivery = TelegramDelivery(token="test-token", chat_id="test-chat")
        message = '<a href="https://example.com">Dashboard</a>'
        assert await delivery.send(message) is True
    bot.return_value.send_message.assert_awaited_once()
    kwargs = bot.return_value.send_message.await_args.kwargs
    assert kwargs["text"] == message
    assert kwargs["link_preview_options"].is_disabled is True


@pytest.mark.asyncio
async def test_async_delivery_keeps_binquant_flood_control_retry():
    with patch("pybinbot.shared.telegram_delivery.Bot") as bot:
        bot.return_value.send_message = AsyncMock(side_effect=[RetryAfter(0), None])
        delivery = TelegramDelivery(
            token="test-token", chat_id="test-chat", retry_after_pad_seconds=0
        )
        assert await delivery.send("Signal") is True
    assert bot.return_value.send_message.await_count == 2


@pytest.mark.asyncio
async def test_one_shot_alert_does_not_retry_rate_limited_send():
    with patch("pybinbot.shared.telegram_delivery.Bot") as bot:
        bot.return_value.send_message = AsyncMock(side_effect=RetryAfter(60))
        delivery = TelegramDelivery(token="test-token", chat_id="test-chat")
        assert await delivery.send("Signal", retry_on_rate_limit=False) is False
        bot.return_value.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_alert_is_never_submitted_to_telegram():
    with patch("pybinbot.shared.telegram_delivery.Bot") as bot:
        bot.return_value.send_message = AsyncMock()
        delivery = TelegramDelivery(token="test-token", chat_id="test-chat")
        assert (
            await delivery.send(
                "Signal", expires_at=datetime.now(UTC) - timedelta(seconds=1)
            )
            is False
        )
        bot.return_value.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_alert_expires_while_waiting_for_another_send():
    with patch("pybinbot.shared.telegram_delivery.Bot") as bot:
        bot.return_value.send_message = AsyncMock()
        delivery = TelegramDelivery(token="test-token", chat_id="test-chat")
        async with delivery._send_lock:
            assert (
                await delivery.send(
                    "Signal", expires_at=datetime.now(UTC) + timedelta(milliseconds=20)
                )
                is False
            )
        bot.return_value.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_delivery_deadline_cancels_a_stalled_request():
    with patch("pybinbot.shared.telegram_delivery.Bot") as bot:
        cancelled = asyncio.Event()

        async def stalled_send(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        bot.return_value.send_message = AsyncMock(side_effect=stalled_send)
        delivery = TelegramDelivery(token="test-token", chat_id="test-chat")
        assert (
            await delivery.send(
                "Signal", expires_at=datetime.now(UTC) + timedelta(milliseconds=20)
            )
            is False
        )
        assert cancelled.is_set()


@pytest.mark.asyncio
async def test_message_delivery_reuses_the_callers_bot_and_returns_its_receipt(
    monkeypatch,
):
    monkeypatch.setenv("TELEGRAM_BOT_KEY", "signal-token")
    sent = Mock(spec=Message, message_id=42)
    client = Mock(
        spec=Bot,
        token="agent-token",
        send_message=AsyncMock(return_value=sent),
        initialize=AsyncMock(),
        shutdown=AsyncMock(),
    )
    buttons = InlineKeyboardMarkup(
        [[InlineKeyboardButton("Approve", callback_data="approve:42")]]
    )
    with patch("pybinbot.shared.telegram_delivery.Bot") as constructor:
        delivery = TelegramDelivery(bot=client, chat_id=123)
        receipt = await delivery.send_message(
            '<b>Proposal</b> <a href="https://example.com">Dashboard</a> ratio <= 1',
            reply_markup=buttons,
            reply_to_message_id=17,
        )
    assert delivery.token == "agent-token"
    assert receipt is sent
    assert receipt.message_id == 42
    constructor.assert_not_called()
    client.initialize.assert_not_awaited()
    client.shutdown.assert_not_awaited()
    client.send_message.assert_awaited_once()
    kwargs = client.send_message.await_args.kwargs
    assert kwargs["chat_id"] == 123
    assert kwargs["reply_markup"] is buttons
    assert kwargs["reply_to_message_id"] == 17
    assert kwargs["text"] == (
        '<b>Proposal</b> <a href="https://example.com">Dashboard</a> ratio &lt;= 1'
    )
    assert kwargs["parse_mode"] == "HTML"
    assert kwargs["link_preview_options"].is_disabled is True


def test_explicit_agent_token_overrides_the_signal_bot_environment(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_KEY", "signal-token")
    with patch("pybinbot.shared.telegram_delivery.Bot") as constructor:
        delivery = TelegramDelivery(token="agent-token", chat_id=123)
    constructor.assert_called_once_with(token="agent-token")
    assert delivery.token == "agent-token"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RetryAfter(60), TimedOut(), BadRequest("rejected")])
async def test_message_delivery_propagates_failures_without_retrying(error):
    client = Mock(
        spec=Bot, token="agent-token", send_message=AsyncMock(side_effect=error)
    )
    delivery = TelegramDelivery(bot=client, chat_id=123)
    with pytest.raises(type(error)) as caught:
        await delivery.send_message("Proposal")
    assert caught.value is error
    client.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_rate_limit_retry_stays_within_the_message_delivery_deadline():
    client = Mock(
        spec=Bot,
        token="agent-token",
        send_message=AsyncMock(side_effect=RetryAfter(60)),
    )
    delivery = TelegramDelivery(bot=client, chat_id=123)
    with pytest.raises(TimeoutError):
        await delivery.send_message(
            "Proposal",
            expires_at=datetime.now(UTC) + timedelta(milliseconds=20),
            retry_on_rate_limit=True,
        )
    client.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_delivery_cancellation_reaches_the_callers_task():
    client = Mock(
        spec=Bot,
        token="agent-token",
        send_message=AsyncMock(side_effect=asyncio.CancelledError),
    )
    delivery = TelegramDelivery(bot=client, chat_id=123)
    with pytest.raises(asyncio.CancelledError):
        await delivery.send("Signal")
    client.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_boolean_delivery_reports_failure_without_logging_credentials(caplog):
    caplog.set_level("WARNING")
    client = Mock(
        spec=Bot,
        token="agent-token",
        send_message=AsyncMock(
            side_effect=BadRequest("https://api.telegram.org/agent-token")
        ),
    )
    delivery = TelegramDelivery(bot=client, chat_id=123)
    assert await delivery.send("Signal") is False
    assert "BadRequest" in caplog.text
    assert "agent-token" not in caplog.text
