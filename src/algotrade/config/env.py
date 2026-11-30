"""The environment: the ONE place that reads environment variables (ADR 0019, ``secrets-env``).

Credentials, the data and config locations and the default user only ever come from the
process environment, optionally seeded from a local ``.env`` file (``load_dotenv``; entry
points call it once). Everything else receives values from here as parameters: the storage
factory gets the data URL, the source registry gets ``credential``.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DATA_URL = "ALGOTRADE_DATA_URL"
DEFAULT_DATA_URL = "file://./var/data"
# The bought option history's own store (ADR 0084), on the external drive: no default, so an
# unset or unmounted root is "unavailable", never a folder under ./var. Ingestion only.
OPTION_HISTORY_URL = "ALGOTRADE_OPTION_HISTORY_URL"
CONFIG_DIR = "ALGOTRADE_CONFIG_DIR"
DEFAULT_CONFIG_DIR = "config"
USER = "ALGOTRADE_USER"
API_DEBUG = "ALGOTRADE_API_DEBUG"  # "1": the API serves the GraphiQL IDE (local development)
PORT_BASE = "ALGOTRADE_PORT_BASE"  # first of a worktree's ports: the API serves on it
CORS_ORIGINS = "ALGOTRADE_CORS_ORIGINS"  # comma-separated web origins the API allows (hosting)
# The built web app the API serves on its own origin (ADR 0044): `var/web` after
# `make web-build`; unset: the API serves no files (development runs the Vite dev server).
WEB_DIST = "ALGOTRADE_WEB_DIST"
# Who may call the API (ADR 0040): "supabase" (default) verifies a Supabase access token per
# request; "off" serves ALGOTRADE_USER without one, and only on a loopback address.
AUTH = "ALGOTRADE_AUTH"
DEFAULT_AUTH = "supabase"
SUPABASE_URL = "SUPABASE_URL"  # the project URL: https://<ref>.supabase.co (its JWKS, its iss)
SUPABASE_JWT_SECRET = "SUPABASE_JWT_SECRET"  # the legacy HS256 secret; unset: JWKS keys only
# The nightly summary email (workflows/nightly/notify.py): personal data stays out of the repo.
NOTIFY_EMAIL_TO = "ALGOTRADE_NOTIFY_EMAIL_TO"  # comma-separated recipients
NOTIFY_EMAIL_FROM = "ALGOTRADE_NOTIFY_EMAIL_FROM"  # default: the first recipient
SMTP_USER = "ALGOTRADE_SMTP_USER"
SMTP_PASSWORD = "ALGOTRADE_SMTP_PASSWORD"  # Gmail: an app password, never the account password
# IB Gateway (read-only market data for the verify task): where it listens, which API client id.
IBKR_HOST = "ALGOTRADE_IBKR_HOST"
IBKR_PORT = "ALGOTRADE_IBKR_PORT"
IBKR_CLIENT_ID = "ALGOTRADE_IBKR_CLIENT_ID"
# The API's live option quotes (ADR 0028) connect with their own client id, never ingestion's.
IBKR_API_CLIENT_ID = "ALGOTRADE_IBKR_API_CLIENT_ID"  # default: ALGOTRADE_IBKR_CLIENT_ID + 1

# Keys a working checkout needs in .env (values never leave this module): the vendor key and the
# SEC fair-access contact. Everything else is optional or defaulted. `make doctor` lists them.
MASSIVE_API_KEY = "ALGOTRADE_MASSIVE_API_KEY"
SEC_CONTACT = "ALGOTRADE_SEC_CONTACT"
# Tiingo daily prices (the event-study history from 2018, ADR 0050): optional, free key; no key:
# the source is skipped and `bars-history` with it.
TIINGO_API_KEY = "ALGOTRADE_TIINGO_API_KEY"
# Analyst data (ADR 0068): optional free keys from FMP (a query parameter the transport adds) and
# Finnhub (a header); no key: that vendor's sources are skipped and `analyst-probe` with them.
FMP_API_KEY = "ALGOTRADE_FMP_API_KEY"
FINNHUB_API_KEY = "ALGOTRADE_FINNHUB_API_KEY"
# Schwab Market Data option chains (ADR 0090): the owner's own developer app; optional, off by
# default (`[schwab] enabled` in sources.toml). The refresh token expires every 7 days: re-consent.
SCHWAB_APP_KEY = "ALGOTRADE_SCHWAB_APP_KEY"
SCHWAB_APP_SECRET = "ALGOTRADE_SCHWAB_APP_SECRET"
SCHWAB_REFRESH_TOKEN = "ALGOTRADE_SCHWAB_REFRESH_TOKEN"
# The text model behind natural-language screener drafts (ADR 0041): optional (a local server
# needs none); the provider is `config/site/llm.toml`, never the environment.
LLM_API_KEY = "ALGOTRADE_LLM_API_KEY"  # the single-provider (legacy) form of llm.toml only
LLM_KEY_PREFIX = "ALGOTRADE_LLM_API_KEY_"  # + the provider id upper-cased: see `llm_key`
# The off-switch (ADR 0041, amended 2026-10-08): `ALGOTRADE_LLM=off` forces the text model off
# whatever `llm.toml` / `llm.local.toml` say, so no model call can happen. Tests, the Makefile's
# test and smoke targets, the real-app Playwright API and CI set it; the nightly and the owner's
# API never do.
LLM_SWITCH = "ALGOTRADE_LLM"
REQUIRED_KEYS = (MASSIVE_API_KEY, SEC_CONTACT)

__all__ = [
    "REQUIRED_KEYS",
    "api_credential",
    "api_debug",
    "auth_mode",
    "config_dir",
    "credential",
    "data_url",
    "dotenv_keys",
    "llm_key",
    "llm_off",
    "load_dotenv",
    "supabase_jwt_secret",
    "supabase_url",
    "user_id",
    "web_dist",
]


def dotenv_keys(path: Path = Path(".env")) -> set[str]:
    """The NAMES of the keys that have a non-empty value in the .env file or the environment
    (never the values: for `make doctor`)."""
    found = {k for k in REQUIRED_KEYS if credential(k)}
    if path.exists():
        for raw in path.read_text().splitlines():
            key, sep, value = raw.strip().partition("=")
            if sep and not key.startswith("#") and value.strip().strip("\"'"):
                found.add(key.strip())
    return found


def load_dotenv(path: Path = Path(".env")) -> None:
    """Load ``KEY=VALUE`` lines into the environment without overriding variables already set."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def arrow_system_pool() -> None:
    """Keep Arrow's default memory pool off mimalloc, which holds every read's peak resident
    (``docs/perf/api-memory.md``): ``ARROW_DEFAULT_MEMORY_POOL=system`` unless set. Arrow reads it
    when ``pyarrow`` is first imported, so a process calls this before anything imports it."""
    os.environ.setdefault("ARROW_DEFAULT_MEMORY_POOL", "system")


def port_base(default: int) -> int:
    """``$ALGOTRADE_PORT_BASE`` (a worktree's ports, ``scripts/worktree.sh``), else ``default``."""
    raw = credential(PORT_BASE) or ""
    return int(raw) if raw.isdigit() else default


def llm_key(provider_id: str) -> str:
    """The environment variable holding the key of the ``[[provider]]`` with this id in
    ``llm.toml``: ``ALGOTRADE_LLM_API_KEY_<ID upper>`` (``claude`` -> ``..._CLAUDE``). The
    name, never the value: read it with ``credential``."""
    return LLM_KEY_PREFIX + provider_id.upper()


CLAUDE_CLI_ENV = ("HOME", "USER", "PATH", "LANG")


def llm_off() -> bool:
    """True when ``$ALGOTRADE_LLM`` is ``off``: the text model is never built (tests, smoke, CI)."""
    return (credential(LLM_SWITCH) or "").strip().lower() == "off"


def claude_cli_env() -> dict[str, str]:
    """The environment the Claude Code provider's child process gets (ADR 0041, amended
    2026-10-08): only ``HOME`` (where the login's keychain entry and config live), ``USER``,
    ``PATH`` and ``LANG``, so no ``ALGOTRADE_*`` value, API key or ``CLAUDE_CODE_OAUTH_TOKEN``
    reaches it and it uses the owner's own login."""
    return {k: v for k in CLAUDE_CLI_ENV if (v := os.environ.get(k))}


def credential(name: str) -> str | None:
    """The variable's value; ``None`` when unset or empty. Never logged or stored."""
    return os.environ.get(name) or None


def api_credential(name: str) -> str | None:
    """``credential`` as the API sees it: the IBKR client id is the API's own
    (``$ALGOTRADE_IBKR_API_CLIENT_ID``, else ``$ALGOTRADE_IBKR_CLIENT_ID`` + 1), so the API's
    live quotes and an ingestion run never share an IB Gateway session id."""
    if name != IBKR_CLIENT_ID:
        return credential(name)
    own, shared = credential(IBKR_API_CLIENT_ID), credential(IBKR_CLIENT_ID)
    if own is not None or shared is None:
        return own
    return str(int(shared) + 1) if shared.isdigit() else None


def data_url(explicit: str | None = None) -> str:
    """The storage URL: ``explicit`` (a CLI flag), else ``$ALGOTRADE_DATA_URL``, else ./var/data."""
    return explicit or credential(DATA_URL) or DEFAULT_DATA_URL


def option_history_url(explicit: str | None = None) -> str | None:
    """The option-history store URL: ``explicit`` (a CLI flag), else
    ``$ALGOTRADE_OPTION_HISTORY_URL``, else ``None`` (no default; ADR 0084)."""
    value = explicit or credential(OPTION_HISTORY_URL)
    return value.strip() if value and value.strip() else None


def config_dir(explicit: str | Path | None = None) -> Path:
    """The config root: ``explicit``, else ``$ALGOTRADE_CONFIG_DIR``, else ./config."""
    return Path(explicit or credential(CONFIG_DIR) or DEFAULT_CONFIG_DIR)


def api_debug() -> bool:
    """``$ALGOTRADE_API_DEBUG`` is ``1`` / ``true``: the API serves its development tools."""
    return (credential(API_DEBUG) or "").strip().lower() in ("1", "true")


def cors_origins(default: tuple[str, ...]) -> tuple[str, ...]:
    """``$ALGOTRADE_CORS_ORIGINS`` (comma-separated origins, blanks and trailing slashes
    dropped), else ``default`` (the local web dev server)."""
    raw = credential(CORS_ORIGINS)
    found = tuple(o.strip().rstrip("/") for o in (raw or "").split(",") if o.strip())
    return found or default


def web_dist() -> Path | None:
    """``$ALGOTRADE_WEB_DIST``: the built web app's directory the API serves; ``None`` when
    unset (the API serves no files)."""
    raw = credential(WEB_DIST)
    return Path(raw.strip()) if raw and raw.strip() else None


def auth_mode() -> str:
    """``$ALGOTRADE_AUTH`` lowercased (the API checks the value), else ``supabase``."""
    return (credential(AUTH) or DEFAULT_AUTH).strip().lower()


def supabase_url() -> str | None:
    """``$SUPABASE_URL`` without a trailing slash; ``None`` when unset."""
    url = credential(SUPABASE_URL)
    return url.strip().rstrip("/") if url else None


def supabase_jwt_secret() -> str | None:
    """``$SUPABASE_JWT_SECRET`` (the legacy HS256 signing secret); ``None`` when unset."""
    return credential(SUPABASE_JWT_SECRET)


def user_id(fallback: str) -> str:
    """``$ALGOTRADE_USER`` if set, else ``fallback`` (CLIs: ``local``; site screens: ``site``)."""
    return credential(USER) or fallback


THREAD_LIMITS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")


@contextmanager
def thread_limits(threads: int) -> Iterator[None]:
    """The thread counts of the processes spawned inside the block (BLAS, and Arrow's pool, which
    honours ``OMP_NUM_THREADS``): set before they import numpy, restored after."""
    before = {name: os.environ.get(name) for name in THREAD_LIMITS}
    os.environ.update(dict.fromkeys(THREAD_LIMITS, str(threads)))
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
