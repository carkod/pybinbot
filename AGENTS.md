# pybinbot agent instructions

pybinbot is the shared library of binbot (`binbot/api`, streaming, cronjobs) and binquant. Both consume it only as a published PyPI release. Code here is used in more than one service, so duplicated helpers spread to every consumer. Keep one implementation of each concept.

## Check existing code before you write a helper

Before you write a utility or helper function, search pybinbot for one that already does the job. Reuse it, or extend it, before you add a new one.

1. Search by name and by behaviour, for example:

   ```bash
   rg -n "def .*(round|tick|float|number|interval|timestamp)" pybinbot/
   rg -n "<word that describes the job>" pybinbot/shared pybinbot/strategy pybinbot/apis
   ```

2. Read these places first:

   | Module | What it already has |
   | --- | --- |
   | `pybinbot/shared/maths.py` | Number parsing (`to_float`, `coerce_number`, `ensure_float`), rounding in `Decimal` (`round_numbers`, `round_numbers_ceiling`), exchange price steps (`decimal_places`, `resolve_tick_size`, `tick_size_at_price`, `floor_price_to_tick`, `ceil_price_to_tick`), stop helpers (`stop_limit_price`, `stop_is_loss`), `ema`, interval and format helpers |
   | `pybinbot/shared/timestamps.py` | Millisecond and second conversion, rounding, day buckets, readable dates |
   | `pybinbot/shared/enums.py` | Shared enums, including `BaseKlineIntervals` and the exchange interval enums, `OrderStatus` mappings for each exchange |
   | `pybinbot/shared/candles.py`, `indicators.py`, `heikin_ashi.py` | Candle frames and indicators |
   | `pybinbot/shared/cache.py`, `handlers.py`, `logging_config.py`, `telegram_delivery.py` | Caching, API error handling, logging, Telegram |
   | `pybinbot/shared/utils.py` | KuCoin symbol conversion |
   | `pybinbot/strategy/` | Strategy calculations (beta, breadth, price crossings, swing protection) |
   | `pybinbot/models/` | Pydantic models, including the exchange-neutral `models/futures_exchange.py` |
   | `pybinbot/apis/futures_exchange.py` | The `FuturesExchange` protocol that every futures client implements |
   | `pybinbot/apis/<exchange>/` | Each exchange client: `rest.py` (transport), `futures_public.py` (market data), `futures.py` (account and trading), `helpers.py` (exchange-only helpers) |

3. Reuse a function only when its behaviour matches what you need, not only its name. For example, `coerce_number` returns `None` for a value that is not a number, but `to_float` raises. Use `to_float` for exchange payloads, so that broken data is never read as 0. If no existing function fits, write a new one and say in its docstring how it differs from the similar one.

## Where a new helper goes

- **Exchange-neutral** (any exchange or any consumer can use it): `pybinbot/shared/`, in the module for its topic (numbers and prices in `maths.py`, times in `timestamps.py`).
- **One exchange only**: `pybinbot/apis/<exchange>/helpers.py`.
- **Strategy calculation**: `pybinbot/strategy/`.
- Do not add a module-level helper to a client file such as `futures.py`. Put it in one of the places above.

## Remove duplication when you find it

If you find the same helper in two places (for example a private `_to_float` in two exchange clients), move it to `pybinbot/shared/`, update every caller, and delete the copies. Do not add a third copy.

## Function shape

- Do not add wrapper functions that only rename another function or pass state through.
- A helper must remove real duplication or isolate one clear concept.
- Use explicit parameters. Name a function after what the caller wants to do.

## Enums

An enum that has members cannot be extended. Put shared enum behaviour on a base enum that has no members (see `BaseKlineIntervals`), and let each exchange enum inherit it and list its own values. Do not change existing member names or values: binbot and binquant use them.

## Before you finish

- Export every new public name in `pybinbot/__init__.py` (import and `__all__`).
- Add focused tests in `tests/` for the behaviour you add or change.
- Run `make format` (ruff and mypy) and `make test`. Both must pass.
- New public functions, classes or fields need a minor version bump (for example 2.6.x to 2.7.0). Consumers can use them only after the release is on PyPI.
