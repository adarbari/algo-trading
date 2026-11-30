"""Schwab OAuth for the market-data API: a refresh token becomes a short-lived access token.

Credentials come only from the environment (``ALGOTRADE_SCHWAB_APP_KEY``, ``_APP_SECRET``,
``_REFRESH_TOKEN``); they are never logged, stored, put in a URL or in an error message. The
access token (about 30 minutes) lives in memory, refreshed shortly before it expires through
the token endpoint (a form POST with HTTP Basic app key / secret). The refresh token itself
expires every 7 days: the owner re-consents weekly, and until then the token endpoint refuses
it. That refusal, like a 401 / 403 from the API, is a ``SourceDeniedError`` (fail closed: never a
missing chain), remembered so one dead token costs one request, not one per underlying.
"""

import base64
import json
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from algotrade.config import env
from algotrade_sources.framework.base import SourceDeniedError
from algotrade_sources.framework.http import (
    HttpError,
    JsonTransport,
    Transport,
    json_post_transport,
    urllib_transport,
)

TOKEN_URL = "https://api.schwabapi.com/v1/oauth/token"
REFRESH_MARGIN_S = 120.0  # refresh this long before the access token expires
DEFAULT_LIFETIME_S = 1800.0


@dataclass(frozen=True)
class Credentials:
    app_key: str
    app_secret: str
    refresh_token: str

    @classmethod
    def from_values(cls, lookup: Callable[[str], str | None]) -> "Credentials | None":
        """From the registry's environment lookup; ``None`` unless all three are set."""
        key, secret = lookup(env.SCHWAB_APP_KEY), lookup(env.SCHWAB_APP_SECRET)
        refresh = lookup(env.SCHWAB_REFRESH_TOKEN)
        return cls(key, secret, refresh) if key and secret and refresh else None


class SchwabAuth:
    """The access token, refreshed on demand. Thread-safe (the chain pass runs on workers)."""

    def __init__(
        self,
        credentials: Credentials,
        post: JsonTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        basic = base64.b64encode(f"{credentials.app_key}:{credentials.app_secret}".encode())
        self._post = post or json_post_transport(
            headers={
                "Authorization": f"Basic {basic.decode()}",
                "Content-Type": "application/x-www-form-urlencoded",
            }
        )
        self._refresh_token = credentials.refresh_token
        self._clock = clock
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires = 0.0
        self._denied: str | None = None

    def access_token(self, force: bool = False) -> str:
        """A valid access token; ``force`` refreshes even an unexpired one (after a 401)."""
        with self._lock:
            if self._denied:
                raise SourceDeniedError(self._denied)
            now = self._clock()
            if force or self._token is None or now >= self._expires - REFRESH_MARGIN_S:
                self._refresh(now)
            assert self._token is not None
            return self._token

    def _refresh(self, now: float) -> None:
        body = urllib.parse.urlencode(
            {"grant_type": "refresh_token", "refresh_token": self._refresh_token}
        ).encode()
        try:
            reply = json.loads(self._post(TOKEN_URL, body))
        except HttpError as exc:
            if exc.status in (400, 401, 403):
                self._denied = (
                    f"Schwab refused the refresh token (HTTP {exc.status}): "
                    "it expires every 7 days, the owner must re-consent"
                )
                raise SourceDeniedError(self._denied) from None
            raise  # 5xx / 429 of the token endpoint: an outage, retried by the caller's pass
        token = reply.get("access_token")
        if not isinstance(token, str) or not token:
            self._denied = "Schwab's token endpoint answered without an access token"
            raise SourceDeniedError(self._denied)
        self._token = token
        self._expires = now + float(reply.get("expires_in") or DEFAULT_LIFETIME_S)


def schwab_transport(
    headers: dict[str, str] | None = None,
    auth: SchwabAuth | None = None,
    get: Callable[[dict[str, str]], Transport] = lambda h: urllib_transport(headers=h),
    secrets: Callable[[str], str | None] = env.credential,
) -> Transport:
    """The registry's transport hook: a GET that carries the current access token. ``get`` builds
    the plain transport from headers (tests inject a fake); ``secrets`` looks up the three
    variables (the registry passes its own environment lookup). A 401 refreshes the token once; a
    second 401, or a 403, raises ``SourceDeniedError``."""
    if auth is None:
        credentials = Credentials.from_values(secrets)
        if credentials is None:
            raise SourceDeniedError("Schwab credentials are not set")
        auth = SchwabAuth(credentials)
    session = auth

    def fetch(url: str) -> bytes:
        for attempt in (0, 1):
            token = session.access_token(force=attempt == 1)
            try:
                return get({**(headers or {}), "Authorization": f"Bearer {token}"})(url)
            except HttpError as exc:
                if exc.status == 403 or (exc.status == 401 and attempt == 1):
                    raise SourceDeniedError(f"Schwab answered HTTP {exc.status}") from None
                if exc.status != 401:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    return fetch
