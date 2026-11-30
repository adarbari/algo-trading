"""Schwab Market Data option chains: a whole chain plus the underlying quote in one request.

Endpoint (``GET /marketdata/v1/chains``, one call per underlying, ``includeUnderlyingQuote``):
    https://api.schwabapi.com/marketdata/v1/chains?symbol=<SYMBOL>&contractType=ALL&range=ALL
Authorised by the owner's own developer app (``auth.py``); see docs/data/vendors.md.

Normalised into the SAME ``chains/underlying_quotes`` and ``chains/option_quotes`` frames as
``vendors/cboe/option_chains.parse_chain``, so everything downstream reads one shape. Units:
- ``volatility`` is a PERCENT in Schwab payloads; stored ``iv`` is the decimal (Cboe's unit), so
  it is divided by 100. The underlying ``iv30`` stays null (Schwab publishes no 30-day IV): a
  null is UNKNOWN downstream, never 0.
- a value Schwab cannot compute arrives as ``"NaN"``, null or the sentinel -999: all become null.
- times are epoch milliseconds (UTC); the session is the New York date of the underlying's last
  trade, never the UTC date (an evening trade is already tomorrow in UTC).
- the underlying's ``close`` is the previous session's close until the final print: stored as
  ``prev_close``; ``close`` stays null.
- non-standard roots (``AAPL1``, adjusted series) are skipped, as Cboe's parse does.
- Greeks and IV are Schwab's model values; open interest is OCC's figure of the previous close.
"""

import json
import math
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import pandas as pd

from algotrade.core.model.instruments import AssetClass, instrument_id
from algotrade.core.model.options import is_standard_root, parse_osi
from algotrade.core.time.calendar import exchange_date
from algotrade_sources.framework.access import classify
from algotrade_sources.framework.base import FetchRequest, Normalized, Verdict
from algotrade_sources.framework.http import Http, HttpError

SOURCE = "schwab_chains"
DATASET = "option_chain"
URL = (
    "https://api.schwabapi.com/marketdata/v1/chains?symbol={symbol}"
    "&contractType=ALL&range=ALL&strategy=SINGLE&includeUnderlyingQuote=true"
)
PROBE_SYMBOL = "SPY"
UNDERLYINGS_TABLE = "chains/underlying_quotes"
OPTIONS_TABLE = "chains/option_quotes"
MISSING = -999.0  # Schwab's "not computable" sentinel for a Greek
_PLAIN = ("bid", "ask", "delta", "gamma", "vega", "theta", "rho")
_MAPPED = {
    "bidSize": "bid_size",
    "askSize": "ask_size",
    "openInterest": "open_interest",
    "theoreticalOptionValue": "theo",
    "totalVolume": "volume",
    "last": "last",
}


@dataclass(frozen=True)
class ParsedChain:
    session_date: date
    snapshot_ts: datetime
    underlying: pd.DataFrame  # one row, chains/underlying_quotes columns (minus common)
    options: pd.DataFrame  # chains/option_quotes columns (minus common)
    nonstandard_series: int


def rejected(exc: HttpError) -> bool:
    """A 400 is Schwab refusing the request itself (a symbol it cannot read): retrying the same
    URL cannot help, so it is raised at once (an item failure), not retried seven times."""
    return exc.status == 400


class SchwabOptionsSource:
    """Implements ``sources.base.Source`` and ``ProbeSource``. Request key = the ticker."""

    name = SOURCE
    dataset = DATASET

    def __init__(self, http: Http) -> None:
        self._http = http
        self.endpoints: Mapping[str, str] = {"chain": URL.format(symbol=PROBE_SYMBOL)}

    def fetch(self, request: FetchRequest) -> bytes | None:
        """Raw payload; ``None`` only for HTTP 404. A 401 / 403 raises ``SourceDeniedError``
        in the transport (``auth.py``), never ``None``."""
        return self._http.get(URL.format(symbol=urllib.parse.quote(request.key, safe="")))

    def probe(self, endpoint: str) -> Verdict:
        """ONE un-retried request for SPY's chain, classified (``framework/access.py``)."""
        return classify(self._http.answer(self.endpoints[endpoint]))

    def cool_down(self, seconds: float) -> None:
        """Pause new Schwab requests (every process) before a gentler retry pass."""
        self._http.cool_down(seconds)

    def normalize(self, request: FetchRequest, payload: bytes) -> Normalized | None:
        if request.instrument_id is None:
            raise ValueError("Schwab requests need the underlying's instrument_id")
        parsed = parse_chain(request.key, request.instrument_id, payload)
        if parsed is None:
            return None
        return Normalized(
            session_date=parsed.session_date,
            tables={UNDERLYINGS_TABLE: parsed.underlying, OPTIONS_TABLE: parsed.options},
            notes={"nonstandard_series": parsed.nonstandard_series},
        )


def _float(value: Any) -> float | None:
    """``None`` for null, ``"NaN"``, a non-number and Schwab's -999 sentinel."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if not math.isfinite(number) or number == MISSING else number


def _percent(value: Any) -> float | None:
    number = _float(value)
    return None if number is None else number / 100.0


def _utc(millis: Any) -> datetime | None:
    number = _float(millis)
    return None if not number else datetime.fromtimestamp(number / 1000.0, tz=UTC)


def _contracts(doc: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for side in ("callExpDateMap", "putExpDateMap"):
        for strikes in (doc.get(side) or {}).values():
            for quotes in strikes.values():
                out.extend(quotes)
    return out


def parse_chain(symbol: str, underlying_id: str, payload: bytes) -> ParsedChain | None:
    """Normalise one response. ``None`` when the payload has no options at all."""
    doc = json.loads(payload)
    contracts = _contracts(doc)
    if not contracts:
        return None
    quote = doc.get("underlying") or {}
    seen = [_utc(c.get("quoteTimeInLong")) for c in contracts]
    snapshot = max(
        [t for t in (_utc(quote.get("quoteTime")), *seen) if t is not None], default=None
    )
    traded = _utc(quote.get("tradeTime")) or _utc(quote.get("quoteTime")) or snapshot
    if snapshot is None or traded is None:
        raise ValueError(f"Schwab chain for {symbol} carries no timestamps")
    session = exchange_date(traded)
    underlying = pd.DataFrame(
        [
            {
                "instrument_id": underlying_id,
                "symbol": symbol,
                "ts": snapshot,
                "price": _float(quote.get("last")) or _float(doc.get("underlyingPrice")),
                "open": _float(quote.get("openPrice")),
                "high": _float(quote.get("highPrice")),
                "low": _float(quote.get("lowPrice")),
                "close": None,
                "prev_close": _float(quote.get("close")),
                "volume": _float(quote.get("totalVolume")),
                "iv30": None,  # Schwab has none: UNKNOWN downstream, never 0
                "security_type": None,
            }
        ]
    )
    rows, nonstandard = [], 0
    for contract in contracts:
        compact = str(contract.get("symbol", "")).replace(" ", "")  # OSI without the padding
        osi = parse_osi(compact)
        if osi is None or not is_standard_root(osi.root, symbol):
            nonstandard += 1
            continue
        row: dict[str, Any] = {
            "instrument_id": instrument_id(AssetClass.OPTION, compact),
            "underlying_id": underlying_id,
            "ts": snapshot,  # one snapshot moment per chain, as Cboe's
            "root": osi.root,
            "expiry": osi.expiry,
            "right": osi.right.value,
            "strike": osi.strike,
            "iv": _percent(contract.get("volatility")),
        }
        row.update({f: _float(contract.get(f)) for f in _PLAIN})
        row.update({new: _float(contract.get(old)) for old, new in _MAPPED.items()})
        rows.append(row)
    return ParsedChain(session, snapshot, underlying, pd.DataFrame(rows), nonstandard)
