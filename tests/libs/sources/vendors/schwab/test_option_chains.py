"""Schwab chain normalisation: the Cboe column shape, units, session date, fail-closed errors.

The fixture follows Schwab's documented schema, not a recorded payload (the owner records one).
"""

import json
import math
from datetime import date

import pytest

from algotrade_sources.framework.base import (
    OPTIONS_TABLE,
    UNDERLYINGS_TABLE,
    FetchRequest,
    SourceDeniedError,
)
from algotrade_sources.framework.http import HttpError, RetryPolicy
from algotrade_sources.vendors.schwab.option_chains import (
    SchwabOptionsSource,
    parse_chain,
    rejected,
)
from tests.conftest import REPO_ROOT
from tests.helpers.ingest_fakes import http_for

PAYLOAD = (REPO_ROOT / "tests/fixtures/sources/schwab/chain_aapl.json").read_bytes()


def test_normalises_to_the_cboe_columns_and_units() -> None:
    parsed = parse_chain("AAPL", "EQ:AAPL", PAYLOAD)
    assert parsed is not None and parsed.nonstandard_series == 1  # the adjusted AAPL1 root
    assert parsed.options["instrument_id"].str.contains("AAPL261204").all()  # no OSI padding
    row = parsed.options[parsed.options["right"] == "C"].iloc[0]
    assert (row["root"], row["strike"], str(row["expiry"])) == ("AAPL", 230.0, "2026-12-04")
    assert row["iv"] == pytest.approx(0.285) and row["open_interest"] == 9000.0
    assert row["volume"] == 1500.0 and row["theo"] == pytest.approx(4.2)
    assert set(parsed.options.columns) >= {"bid", "ask", "bid_size", "ask_size", "delta", "rho"}


def test_unavailable_values_are_null_never_zero() -> None:
    parsed = parse_chain("AAPL", "EQ:AAPL", PAYLOAD)
    assert parsed is not None
    odd = parsed.options[parsed.options["strike"] == 235.0].iloc[0]
    for column in ("iv", "delta", "gamma"):  # "NaN" strings and the -999 sentinel
        assert odd[column] is None or math.isnan(odd[column]), column


def test_underlying_iv30_is_null_and_prev_close_is_schwabs_close() -> None:
    parsed = parse_chain("AAPL", "EQ:AAPL", PAYLOAD)
    assert parsed is not None
    under = parsed.underlying.iloc[0]
    assert under["iv30"] is None and under["close"] is None
    assert under["price"] == 231.1 and under["prev_close"] == 230.0


def test_session_is_the_new_york_date_not_the_utc_date() -> None:
    """The fixture's last trade is 01:00 UTC on Saturday = 20:00 ET on Friday 2026-11-27."""
    parsed = parse_chain("AAPL", "EQ:AAPL", PAYLOAD)
    assert parsed is not None and parsed.session_date == date(2026, 11, 27)
    assert parsed.snapshot_ts.date() == date(2026, 11, 28)


def test_a_chain_with_no_contracts_is_none() -> None:
    doc = json.loads(PAYLOAD)
    doc["callExpDateMap"] = doc["putExpDateMap"] = {}
    assert parse_chain("AAPL", "EQ:AAPL", json.dumps(doc).encode()) is None


def test_normalize_returns_both_tables_and_needs_the_instrument_id() -> None:
    source = SchwabOptionsSource(http_for(lambda url: PAYLOAD, RetryPolicy(tries=1)))
    out = source.normalize(FetchRequest("AAPL", "EQ:AAPL"), PAYLOAD)
    assert out is not None and set(out.tables) == {UNDERLYINGS_TABLE, OPTIONS_TABLE}
    with pytest.raises(ValueError, match="instrument_id"):
        source.normalize(FetchRequest("AAPL"), PAYLOAD)


def test_a_denied_answer_raises_and_is_never_none() -> None:
    """Fail closed: None would be stored as NO_CHAIN. 404 alone means no chain."""

    def denied(url: str) -> bytes:
        raise SourceDeniedError("Schwab answered HTTP 403")

    source = SchwabOptionsSource(http_for(denied, RetryPolicy(tries=1)))
    with pytest.raises(SourceDeniedError):
        source.fetch(FetchRequest("AAPL"))

    def missing(url: str) -> bytes:
        raise HttpError(404)

    assert SchwabOptionsSource(http_for(missing)).fetch(FetchRequest("ZZZZ")) is None


def test_a_400_is_rejected_at_once_not_retried() -> None:
    calls: list[str] = []

    def bad(url: str) -> bytes:
        calls.append(url)
        raise HttpError(400)

    source = SchwabOptionsSource(http_for(bad, RetryPolicy(rejected=rejected)))
    with pytest.raises(HttpError):
        source.fetch(FetchRequest("BAD"))
    assert len(calls) == 1


def test_the_probe_classifies_one_unretried_request() -> None:
    source = SchwabOptionsSource(http_for(lambda url: PAYLOAD))
    assert source.probe("chain").access == "ALLOWED"

    def forbidden(url: str) -> bytes:
        raise HttpError(403)

    assert SchwabOptionsSource(http_for(forbidden)).probe("chain").access == "DENIED"


def test_the_fixture_is_labelled_as_documented_schema() -> None:
    assert "documented schema" in json.loads(PAYLOAD)["_label"]
