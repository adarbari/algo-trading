"""Schwab OAuth: refresh once, cache, refresh on 401, fail closed, never leak a secret."""

import json

import pytest

from algotrade_sources.framework.base import SourceDeniedError
from algotrade_sources.framework.http import HttpError, Transport
from algotrade_sources.vendors.schwab.auth import (
    Credentials,
    SchwabAuth,
    schwab_transport,
)

CREDS = Credentials("the-app-key", "the-app-secret", "the-refresh-token")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def token_post(tokens: list[str], bodies: list[bytes] | None = None):  # type: ignore[no-untyped-def]
    def post(url: str, body: bytes) -> bytes:
        if bodies is not None:
            bodies.append(body)
        return json.dumps({"access_token": tokens.pop(0), "expires_in": 1800}).encode()

    return post


def test_the_access_token_is_cached_then_refreshed_before_it_expires() -> None:
    clock, bodies = Clock(), list[bytes]()
    auth = SchwabAuth(CREDS, token_post(["a1", "a2"], bodies), clock)
    assert auth.access_token() == "a1" and auth.access_token() == "a1"
    clock.now = 1800 - 60  # inside the refresh margin
    assert auth.access_token() == "a2"
    assert b"grant_type=refresh_token" in bodies[0]


def test_a_refused_refresh_token_raises_once_and_is_remembered() -> None:
    posts: list[str] = []

    def post(url: str, body: bytes) -> bytes:
        posts.append(url)
        raise HttpError(400, body=b'{"error":"invalid_grant"}')

    auth = SchwabAuth(CREDS, post, Clock())
    for _ in range(3):
        with pytest.raises(SourceDeniedError) as caught:
            auth.access_token()
    assert len(posts) == 1  # one dead token costs one request
    assert "re-consent" in str(caught.value)
    for secret in (CREDS.app_key, CREDS.app_secret, CREDS.refresh_token):
        assert secret not in str(caught.value)


def fake_get(statuses: list[int], seen: list[str]):  # type: ignore[no-untyped-def]
    def build(headers: dict[str, str]) -> Transport:
        def get(url: str) -> bytes:
            seen.append(headers["Authorization"])
            status = statuses.pop(0)
            if status != 200:
                raise HttpError(status)
            return b"{}"

        return get

    return build


def test_a_401_refreshes_the_token_once_and_retries() -> None:
    seen: list[str] = []
    auth = SchwabAuth(CREDS, token_post(["a1", "a2"]), Clock())
    get = schwab_transport(auth=auth, get=fake_get([401, 200], seen))
    assert get("https://x/chains") == b"{}"
    assert seen == ["Bearer a1", "Bearer a2"]


@pytest.mark.parametrize("statuses", [[401, 401], [403]])
def test_a_401_after_refresh_or_a_403_raises_denied(statuses: list[int]) -> None:
    auth = SchwabAuth(CREDS, token_post(["a1", "a2"]), Clock())
    get = schwab_transport(auth=auth, get=fake_get(statuses, []))
    with pytest.raises(SourceDeniedError):
        get("https://x/chains")


def test_other_http_errors_pass_through_for_the_retry_loop() -> None:
    auth = SchwabAuth(CREDS, token_post(["a1"]), Clock())
    get = schwab_transport(auth=auth, get=fake_get([429], []))
    with pytest.raises(HttpError) as caught:
        get("https://x/chains")
    assert caught.value.status == 429


def test_credentials_need_all_three_variables() -> None:
    names = ("APP_KEY", "APP_SECRET", "REFRESH_TOKEN")
    env = {f"ALGOTRADE_SCHWAB_{n}": "x" for n in names}
    assert Credentials.from_values(env.get) == Credentials("x", "x", "x")
    del env["ALGOTRADE_SCHWAB_REFRESH_TOKEN"]
    assert Credentials.from_values(env.get) is None
    with pytest.raises(SourceDeniedError, match="not set"):
        schwab_transport(secrets=env.get)
