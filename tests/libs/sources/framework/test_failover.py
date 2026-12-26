"""``FailoverSource``: one active member per pass, probed at the start, switching on request."""

from collections.abc import Mapping

import pytest

from algotrade_sources.framework.base import (
    Access,
    CircuitOpenError,
    FetchRequest,
    Normalized,
    SourceDeniedError,
    Verdict,
)
from algotrade_sources.framework.failover import FailoverSource, NoMemberError


class Member:
    dataset = "option_chain"

    def __init__(self, name: str, access: Access = Access.ALLOWED, error: Exception | None = None):
        self.name, self.access, self.error = name, access, error
        self.endpoints: Mapping[str, str] = {"chain": f"https://{name}/SPY"}
        self.probes = 0
        self.fetched: list[str] = []
        self.cooled: list[float] = []

    def probe(self, endpoint: str) -> Verdict:
        self.probes += 1
        return Verdict(self.access, 200, 1, "fixed")

    def fetch(self, request: FetchRequest) -> bytes | None:
        if self.error is not None:
            raise self.error
        self.fetched.append(request.key)
        return self.name.encode()

    def normalize(self, request: FetchRequest, payload: bytes) -> Normalized | None:
        return Normalized(None, {}, {self.name: 1})

    def cool_down(self, seconds: float) -> None:
        self.cooled.append(seconds)


REQUEST = FetchRequest("AAPL")


def test_probes_each_member_once_and_serves_from_the_first_allowed() -> None:
    first, second = Member("schwab", Access.DENIED), Member("cboe")
    source = FailoverSource([first, second])
    assert source.fetch(REQUEST) == b"cboe" and source.fetch(REQUEST) == b"cboe"
    assert (first.probes, second.probes) == (1, 1)
    assert source.name == "cboe" and source.served == ["cboe"]
    assert source.reasons == ["schwab: DENIED at start (fixed)"]


def test_the_first_allowed_member_serves_and_the_rest_wait() -> None:
    first, second = Member("schwab"), Member("cboe")
    source = FailoverSource([first, second])
    assert source.fetch(REQUEST) == b"schwab" and source.name == "schwab"
    assert second.fetched == []


def test_no_allowed_member_fails_loudly() -> None:
    source = FailoverSource([Member("schwab", Access.DENIED), Member("cboe", Access.DENIED)])
    with pytest.raises(NoMemberError, match="schwab: DENIED"):
        source.start()


def test_a_denied_or_open_circuit_trips_but_never_switches_mid_pass() -> None:
    schwab = Member("schwab", error=SourceDeniedError("Schwab answered HTTP 403"))
    source = FailoverSource([schwab, Member("cboe")])
    with pytest.raises(SourceDeniedError):
        source.fetch(REQUEST)
    assert source.tripped and "schwab denied" in source.tripped
    assert source.name == "schwab"  # still the same member: switching is for the next pass

    cboe = Member("cboe", error=CircuitOpenError("cboe: circuit open"))
    only = FailoverSource([cboe])
    with pytest.raises(CircuitOpenError):
        only.fetch(REQUEST)
    assert only.tripped is not None


def test_advance_moves_to_the_next_allowed_member_and_records_why() -> None:
    schwab = Member("schwab", error=SourceDeniedError("403"))
    source = FailoverSource([schwab, Member("massive", Access.DENIED), Member("cboe")])
    with pytest.raises(SourceDeniedError):
        source.fetch(REQUEST)
    assert source.advance() is True and source.tripped is None
    assert source.name == "cboe" and source.fetch(REQUEST) == b"cboe"
    assert source.served == ["schwab", "cboe"]
    assert source.notes()["served_by"] == ["schwab", "cboe"]
    assert any("schwab -> cboe" in r for r in source.reasons)
    assert source.advance("again") is False  # none left


def test_normalize_and_cool_down_follow_the_active_member() -> None:
    first, second = Member("schwab", Access.DENIED), Member("cboe")
    source = FailoverSource([first, second])
    source.fetch(REQUEST)
    assert source.normalize(REQUEST, b"x") == Normalized(None, {}, {"cboe": 1})
    source.cool_down(30.0)
    assert second.cooled == [30.0] and first.cooled == []


def test_an_unclassifiable_probe_is_not_allowed() -> None:
    class Flaky(Member):
        def probe(self, endpoint: str) -> Verdict:
            raise ConnectionError("no network")

    source = FailoverSource([Flaky("schwab"), Member("cboe")])
    assert source.fetch(REQUEST) == b"cboe"
    assert "schwab: LIMITED" in source.reasons[0]


def test_members_must_serve_one_dataset() -> None:
    other = Member("x")
    other.dataset = "bars"
    with pytest.raises(ValueError, match="one dataset"):
        FailoverSource([Member("a"), other])
    with pytest.raises(ValueError, match="at least one"):
        FailoverSource([])


def test_a_limited_or_unclassifiable_only_member_still_runs_the_pass() -> None:
    """Cboe alone with one 503 / 429 on the probe: it is not DENIED, so it serves."""
    limited = Member("cboe", Access.LIMITED)
    source = FailoverSource([limited])
    assert source.fetch(REQUEST) == b"cboe" and source.name == "cboe"
    assert "cboe: LIMITED at start" in source.reasons[0]


def test_an_allowed_member_is_preferred_over_a_limited_earlier_one() -> None:
    source = FailoverSource([Member("schwab", Access.LIMITED), Member("cboe")])
    assert source.fetch(REQUEST) == b"cboe"
    assert source.advance() is False  # schwab is before the active member: not a fallback


def test_a_non_json_probe_reply_is_unclassified_not_a_crash() -> None:
    class Garbled(Member):
        def probe(self, endpoint: str) -> Verdict:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    source = FailoverSource([Garbled("schwab"), Member("cboe")])
    assert source.fetch(REQUEST) == b"cboe"
    assert "schwab: LIMITED at start (no verdict: ValueError)" in source.reasons[0]
    assert FailoverSource([Garbled("only")]).fetch(REQUEST) == b"only"


def test_after_one_denial_the_member_gets_no_further_requests() -> None:
    schwab = Member("schwab", error=SourceDeniedError("403"))
    source = FailoverSource([schwab, Member("cboe")])
    with pytest.raises(SourceDeniedError):
        source.fetch(REQUEST)
    schwab.error = None  # were it called again it would answer: it must not be called
    for _ in range(3):
        with pytest.raises(SourceDeniedError, match="schwab denied"):
            source.fetch(REQUEST)
    assert schwab.fetched == []
    assert source.advance() is True and source.fetch(REQUEST) == b"cboe"


def test_with_no_member_left_the_denied_member_still_gets_no_request() -> None:
    only = Member("schwab", error=SourceDeniedError("403"))
    source = FailoverSource([only])
    with pytest.raises(SourceDeniedError):
        source.fetch(REQUEST)
    only.error = None
    assert source.advance() is False and source.tripped is not None
    with pytest.raises(SourceDeniedError):
        source.fetch(REQUEST)  # the final retry pass
    assert only.fetched == []
