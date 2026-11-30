"""Source failover (responsibility ``source-failover``, ADR 0090): one ``Source`` that serves
a pass from ONE of several account-based members, in the configured order.

At the start of a run (the first fetch) each member gets one un-retried probe; only a member the
vendor DENIES is excluded. The first ALLOWED becomes active; when none is, the first member that
is merely limited or unclassifiable (a 429, a 5xx, a timeout, a non-JSON reply) serves, so one
503 on the probe never stops a pass that would have worked. The active member serves every
request: ``name`` is its name, so the raw path (``IngestRun.fetch``) and the ``source`` column
(``IngestRun.stage``) always name the member that really answered, and one pass never mixes
members. A member blocked mid-pass (its circuit breaker opened, or it raised
``SourceDeniedError``) is recorded in ``tripped`` and gets no further request; the task finishes
the pass, calls ``advance()`` and runs that pass's failures on the next candidate. Each member
keeps its own limiter key, breaker and raw path (the registry builds them), so a block of one
never slows or opens another.
"""

import threading
from collections.abc import Mapping, Sequence

from algotrade_sources.framework.base import (
    Access,
    CircuitOpenError,
    FetchRequest,
    Normalized,
    ProbeSource,
    SourceDeniedError,
    Throttled,
    UnclassifiedError,
    Verdict,
)


class NoMemberError(RuntimeError):
    """Every member is DENIED at the start of the run: fail it, loudly."""


class FailoverSource:
    """Implements ``sources.base.Source`` over ``members`` (each a ``ProbeSource``)."""

    def __init__(self, members: Sequence[ProbeSource]) -> None:
        if not members:
            raise ValueError("a failover needs at least one member")
        if len({m.dataset for m in members}) != 1:
            raise ValueError("failover members must serve one dataset")
        self._members = tuple(members)
        self.dataset = self._members[0].dataset
        self.name = self._members[0].name  # the ACTIVE member's name (the first before a run)
        self._allowed: list[int] | None = None  # the members not DENIED, in order
        self._active = 0
        self._tripped: str | None = None
        self._lock = threading.Lock()
        self.reasons: list[str] = []  # why a member was skipped or left, in order
        self.served: list[str] = []  # the members that served a pass, in order

    @property
    def tripped(self) -> str | None:
        """Why the active member was blocked since the last ``advance`` (``None``: it is not)."""
        return self._tripped

    def start(self) -> None:
        """Probe every member once (idempotent); the first allowed one becomes active."""
        with self._lock:
            if self._allowed is not None:
                return
            candidates: list[int] = []
            first: int | None = None
            for index, member in enumerate(self._members):
                verdict = _probe(member)
                if verdict.access is Access.DENIED:
                    self.reasons.append(f"{member.name}: DENIED at start ({verdict.note})")
                    continue
                if verdict.access is not Access.ALLOWED:
                    self.reasons.append(
                        f"{member.name}: {verdict.access} at start ({verdict.note})"
                    )
                elif first is None:
                    first = len(candidates)
                candidates.append(index)
            if not candidates:
                raise NoMemberError("no chain source is available: " + "; ".join(self.reasons))
            self._allowed = candidates
            self._switch(candidates[first or 0])

    def advance(self, reason: str | None = None) -> bool:
        """Switch to the next allowed member, for the NEXT pass (never mid-pass). ``False``: none
        is left. Clears ``tripped`` either way."""
        self.start()
        with self._lock:
            why = reason or self._tripped or "blocked"
            self._tripped = None
            later = [i for i in self._allowed or () if i > self._active]
            if not later:
                self.reasons.append(f"{self.name}: {why}; no member left")
                return False
            self.reasons.append(f"{self.name} -> {self._members[later[0]].name}: {why}")
            self._switch(later[0])
            return True

    def fetch(self, request: FetchRequest) -> bytes | None:
        self.start()
        member = self._members[self._active]
        if self._tripped:  # blocked earlier in this pass: no further request reaches the vendor
            raise SourceDeniedError(self._tripped)
        try:
            return member.fetch(request)
        except SourceDeniedError as exc:
            self._trip(f"{member.name} denied: {exc}")
            raise
        except CircuitOpenError as exc:
            self._trip(f"{member.name}: {exc}")
            raise

    def normalize(self, request: FetchRequest, payload: bytes) -> Normalized | None:
        return self._members[self._active].normalize(request, payload)

    def cool_down(self, seconds: float) -> None:
        member = self._members[self._active]
        if isinstance(member, Throttled):
            member.cool_down(seconds)

    def notes(self) -> Mapping[str, object]:
        """What a run records: the members that served and every switch or skip."""
        return {"served_by": list(self.served), "failover": list(self.reasons)}

    def _switch(self, index: int) -> None:
        self._active = index
        self.name = self._members[index].name
        self.served.append(self.name)

    def _trip(self, reason: str) -> None:
        with self._lock:
            self._tripped = self._tripped or reason


def _probe(member: ProbeSource) -> Verdict:
    """One un-retried probe; a member that cannot be classified is not allowed (fail closed)."""
    endpoint = next(iter(member.endpoints))
    try:
        return member.probe(endpoint)
    except SourceDeniedError as exc:
        return Verdict(Access.DENIED, 0, 0, f"denied: {exc}")
    except (UnclassifiedError, OSError, ValueError) as exc:  # ValueError: a non-JSON reply
        return Verdict(Access.LIMITED, 0, 0, f"no verdict: {type(exc).__name__}")
