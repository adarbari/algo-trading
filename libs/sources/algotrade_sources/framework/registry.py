"""The source registry: every vendor source declared ONCE (ADR 0019 R3, ``source-construction``).

A ``SourceSpec`` names the source (``ctx.sources[name]`` in tasks), its ``config/site/
sources.toml`` section (``enabled``, ``min_interval_s`` / ``max_interval_s`` /
``start_interval_s``), the environment variable it needs (if any) and how that becomes
request headers, its limiter key and default pacing floor, its retry policy and the class that
builds it from an ``Http`` client.

Session sources (IB Gateway) hold a stateful connection, not HTTP: a ``SessionSpec`` names
the source, its section, its limiter keys and default pacing, the environment variables it
needs, and builds it UNCONNECTED from ``SessionInputs`` (settings, environment, limiters);
tasks open and close it (``base.opened``).

Fixture sources (the synthetic golden CSVs) are not vendors: ``FIXTURES`` builds them from a
directory, with no transport, pacing or ``sources.toml`` section (``fixture_source``).

``build_sources(settings, env)`` builds every available source: one ``Limiter`` per limiter
key (adaptive ``Pacing`` from the section and ``[http]``, shared across threads and processes,
``sources/framework/limiter.py``) and one ``CircuitBreaker`` per key; ``Built.limiters``
lets the entry point hand them to ``TaskContext.pacing`` (pacing stats per run). A source
whose section is disabled or whose variable is missing is left out, with the reason in
``Built.skipped``; tasks that need it are skipped with that reason.
"""

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from algotrade.config import env as env_names
from algotrade.core.model.errors import ConfigurationError
from algotrade_sources.fixtures.source import golden_source
from algotrade_sources.framework.base import FixtureSource, ProbeSource, Source
from algotrade_sources.framework.failover import FailoverSource
from algotrade_sources.framework.http import (
    BROWSER_USER_AGENT,
    CircuitBreaker,
    Http,
    HttpError,
    RetryPolicy,
    Transport,
    json_post_transport,
    pause,
    urllib_transport,
    with_query_param,
)
from algotrade_sources.framework.limiter import DEFAULT_DIR, Limiter, Pacing, StepLimiter
from algotrade_sources.llm.chat import ChatCompletions
from algotrade_sources.llm.claude_cli import ClaudeCli
from algotrade_sources.vendors.cboe.option_chains import CboeOptionsSource, missing_chain
from algotrade_sources.vendors.cboe.vx_futures import CboeVxFutures
from algotrade_sources.vendors.finnhub import client as finnhub_client
from algotrade_sources.vendors.finnhub.probe import FinnhubProbe
from algotrade_sources.vendors.finnhub.recommendations import FinnhubRecommendations
from algotrade_sources.vendors.finra import client as finra_client
from algotrade_sources.vendors.finra.short_interest import FinraShortInterest
from algotrade_sources.vendors.finra.short_volume import FinraShortVolume
from algotrade_sources.vendors.fmp import client as fmp_client
from algotrade_sources.vendors.fmp.estimates import FmpAnalystEstimates
from algotrade_sources.vendors.fmp.probe import FmpProbe
from algotrade_sources.vendors.fmp.targets import FmpPriceTargets, FmpRatings
from algotrade_sources.vendors.fred.observations import (
    FredObservations,
    missing_series,
    too_many_vintages,
)
from algotrade_sources.vendors.fred.releases import FredReleaseDates
from algotrade_sources.vendors.historicaloptiondata.files_source import hod_files
from algotrade_sources.vendors.ibkr.gateway import GatewayConfig, IbkrMarketData
from algotrade_sources.vendors.ibkr.market_data import IbkrSource
from algotrade_sources.vendors.ishares.etf_holdings import IsharesHoldings, no_file
from algotrade_sources.vendors.massive.bars import MassiveDailyBars
from algotrade_sources.vendors.massive.corporate_actions import MassiveCorporateActions
from algotrade_sources.vendors.massive.details import MassiveTickerDetails
from algotrade_sources.vendors.massive.news import MassiveNews
from algotrade_sources.vendors.massive.overview import MassiveOverview
from algotrade_sources.vendors.massive.tickers import MassiveTickers
from algotrade_sources.vendors.nasdaq.earnings import NasdaqEarningsSource
from algotrade_sources.vendors.nasdaq.symbol_directory import NasdaqTraderSource
from algotrade_sources.vendors.proshares.etf_holdings import ProsharesHoldings
from algotrade_sources.vendors.published.csv_series import PublishedSeries
from algotrade_sources.vendors.schwab.auth import schwab_transport
from algotrade_sources.vendors.schwab.option_chains import SchwabOptionsSource
from algotrade_sources.vendors.schwab.option_chains import rejected as schwab_rejected
from algotrade_sources.vendors.sec.company_facts import SecCompanyFacts
from algotrade_sources.vendors.sec.daily_index import SecDailyIndex, missing_index
from algotrade_sources.vendors.sec.edgar import SecSubmissions, SecTickerMap, user_agent
from algotrade_sources.vendors.sec.form4_xml import SecForm4Xml
from algotrade_sources.vendors.sec.form345_bulk import SecForm345Bulk
from algotrade_sources.vendors.sec.fund_objectives import (
    SecFundObjectives,
    SecFundSeries,
    SecFundTickerMap,
)
from algotrade_sources.vendors.sec.nport_holdings import NportHoldings
from algotrade_sources.vendors.sec.submissions import SecFilings
from algotrade_sources.vendors.sec_cover.cover_shares import SecCoverShares
from algotrade_sources.vendors.sec_prospectus.prospectus import SecProspectus
from algotrade_sources.vendors.sec_prospectus.prospectus_search import SecProspectusSearch
from algotrade_sources.vendors.sec_text.filing_text import SecFilingText
from algotrade_sources.vendors.sp500_history.membership import Sp500Membership
from algotrade_sources.vendors.ssga.etf_holdings import SsgaHoldings
from algotrade_sources.vendors.ssga.spy_holdings import SpyHoldingsSource
from algotrade_sources.vendors.tiingo.listings import TiingoSupportedTickers
from algotrade_sources.vendors.tiingo.meta import TiingoListingMeta
from algotrade_sources.vendors.tiingo.nav import TiingoFundNav, TiingoNavTickers
from algotrade_sources.vendors.tiingo.prices import TiingoDailyPrices
from algotrade_sources.vendors.treasury.par_yields import TreasuryParYields
from algotrade_sources.vendors.yahoo import client as yahoo_client
from algotrade_sources.vendors.yahoo.analyst import YahooAnalyst

type Env = Callable[[str], str | None]  # variable name -> value (``env.credential``)
MASSIVE_KEY = "ALGOTRADE_MASSIVE_API_KEY"
SEC_CONTACT = "ALGOTRADE_SEC_CONTACT"
FRED_KEY = "ALGOTRADE_FRED_API_KEY"


class VendorConfig(Protocol):
    @property
    def enabled(self) -> bool: ...

    @property
    def min_interval_s(self) -> float | None: ...

    @property
    def max_interval_s(self) -> float | None: ...

    @property
    def start_interval_s(self) -> float | None: ...

    @property
    def switches(self) -> Mapping[str, bool]: ...


class IbkrOptions(Protocol):
    """``[ibkr]`` beyond enabled / min_interval_s (``config.site.settings.IbkrSettings``)."""

    @property
    def historical_min_interval_s(self) -> float: ...

    @property
    def market_data_type(self) -> int: ...

    @property
    def connect_timeout_s(self) -> float: ...

    @property
    def request_timeout_s(self) -> float: ...

    @property
    def stream_wait_s(self) -> float: ...


class YahooOptions(Protocol):
    """``[yahoo]`` beyond the vendor keys (``config.site.vendors.yahoo.YahooSettings``)."""

    @property
    def cache_dir(self) -> str: ...


class RegistrySettings(Protocol):
    """What the registry reads from ``RegistrySettings`` (sources never import settings)."""

    @property
    def http_max_retry_s(self) -> float: ...

    @property
    def fred_base_url(self) -> str: ...

    @property
    def http_breaker_failures(self) -> int: ...

    @property
    def limits_dir(self) -> str: ...

    @property
    def ibkr(self) -> IbkrOptions: ...

    @property
    def chain_order(self) -> tuple[str, ...]: ...

    @property
    def http_backoff_factor(self) -> float: ...

    @property
    def http_speedup_factor(self) -> float: ...

    @property
    def http_speedup_after(self) -> int: ...

    @property
    def http_error_window(self) -> int: ...

    @property
    def http_max_error_rate(self) -> float: ...

    @property
    def sec_filing_text_max_rps(self) -> int: ...

    @property
    def sec_filing_text_min_rps(self) -> int: ...

    @property
    def sec_filing_text_recover_s(self) -> float: ...

    @property
    def sec_filing_text_error_cooldown_s(self) -> float: ...

    @property
    def yahoo(self) -> YahooOptions: ...

    def vendor(self, section: str) -> VendorConfig: ...


def _no_headers(_: str | None) -> dict[str, str]:
    return {}


def _no_options(_: RegistrySettings) -> dict[str, Any]:
    return {}


def _fred_options(settings: RegistrySettings) -> dict[str, Any]:
    return {"base_url": settings.fred_base_url}


def _yahoo_transport_options(settings: RegistrySettings) -> dict[str, Any]:
    return {"cache_dir": settings.yahoo.cache_dir}


@dataclass(frozen=True)
class SourceSpec:
    name: str
    section: str  # config/site/sources.toml section: enabled, min_interval_s
    limiter: str  # one shared limiter (and circuit breaker) per key
    build: Callable[..., Source]  # (Http, **options(settings))
    min_interval_s: float = 0.0  # default floor when the section does not set min_interval_s
    env_var: str | None = None  # required credential or contact
    env_hint: str = "add it to .env"
    headers: Callable[[str | None], dict[str, str]] = _no_headers  # from the env value
    tries: int = 7
    not_found: Callable[[HttpError], bool] | None = None  # vendor's "no such object" errors
    rejected: Callable[[HttpError], bool] | None = None  # refusals to re-ask differently
    switch: str | None = None  # a further on/off key of the section that must not be false
    # A vendor that takes its key only as a query parameter (FRED ``api_key``): the transport
    # appends it to every URL, so sources, retry messages and raw paths never hold it.
    query_param: str | None = None
    options: Callable[[RegistrySettings], dict[str, Any]] = _no_options  # keyword args of build
    # A vendor read by a POST the source names as a GET URL (FINRA's filters): builds the
    # transport from the headers in place of ``urllib_transport``.
    transport: Callable[..., Transport] | None = None
    transport_options: Callable[[RegistrySettings], dict[str, Any]] = _no_options  # its kwargs
    more_env_vars: tuple[str, ...] = ()  # further variables that must all be set (Schwab's three)


def _bearer(key: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}  # in a header, never in URLs or logs


def _token(key: str | None) -> dict[str, str]:
    """Tiingo: ``Authorization: Token <key>`` (in a header, never in URLs or logs)."""
    return {"Authorization": f"Token {key}", "Content-Type": "application/json"}


def _finnhub_token(key: str | None) -> dict[str, str]:
    """Finnhub: ``X-Finnhub-Token: <key>`` (in a header, never in URLs or logs)."""
    return {"X-Finnhub-Token": str(key)}


def _sec_agent(contact: str | None) -> dict[str, str]:
    return {"User-Agent": user_agent(str(contact))}


def _browser(_: str | None) -> dict[str, str]:
    return {"User-Agent": BROWSER_USER_AGENT}  # api.nasdaq.com rejects other agents


def _massive(name: str, build: Callable[[Http], Source]) -> SourceSpec:
    hint = "create a free Massive account and add the key to .env"
    return SourceSpec(name, "massive", "massive", build, 12.5, MASSIVE_KEY, hint, _bearer)


def _sec(
    name: str,
    build: Callable[[Http], Source],
    not_found: Callable[[HttpError], bool] | None = None,
) -> SourceSpec:
    hint = "SEC EDGAR requires a contact email; add it to .env"
    return SourceSpec(
        name, "sec_edgar", "sec", build, 0.2, SEC_CONTACT, hint, _sec_agent, 4, not_found
    )


SOURCES: dict[str, SourceSpec] = {
    s.name: s
    for s in (
        SourceSpec("cboe", "cboe", "cboe", CboeOptionsSource, not_found=missing_chain),
        SourceSpec(
            "schwab",
            "schwab",
            "schwab",
            SchwabOptionsSource,
            0.55,
            env_names.SCHWAB_APP_KEY,
            "set the three ALGOTRADE_SCHWAB_* variables (your developer app and refresh token)",
            rejected=schwab_rejected,
            transport=schwab_transport,
            more_env_vars=(env_names.SCHWAB_APP_SECRET, env_names.SCHWAB_REFRESH_TOKEN),
        ),
        SourceSpec("cboe_vx", "cboe_vx", "cboe_vx", CboeVxFutures, not_found=missing_chain),
        SourceSpec("nasdaq_trader", "nasdaq_trader", "nasdaqtrader", NasdaqTraderSource),
        SourceSpec("spy_holdings", "ssga", "ssga", SpyHoldingsSource, 1.0),
        SourceSpec("ssga_holdings", "ssga", "ssga", SsgaHoldings, 1.0, switch="etf_files"),
        SourceSpec(
            "ishares_holdings", "ishares", "ishares", IsharesHoldings, 1.0, not_found=no_file
        ),
        SourceSpec("proshares_holdings", "proshares", "proshares", ProsharesHoldings, 1.0),
        SourceSpec(
            "nasdaq_earnings",
            "nasdaq_earnings",
            "nasdaq",
            NasdaqEarningsSource,
            0.5,
            headers=_browser,
        ),
        _massive("massive_bars", MassiveDailyBars),
        _massive("massive_corporate_actions", MassiveCorporateActions),
        _massive("massive_tickers", MassiveTickers),
        _massive("massive_overview", MassiveOverview),
        _massive("massive_ticker_details", MassiveTickerDetails),
        _massive("massive_news", MassiveNews),
        _sec("sec_tickers", SecTickerMap),
        _sec("sec_submissions", SecSubmissions),
        _sec("sec_filings", SecFilings),
        _sec("sec_filing_text", SecFilingText),
        _sec("sec_cover_shares", SecCoverShares),
        _sec("sec_daily_index", SecDailyIndex, not_found=missing_index),
        _sec("sec_prospectus_search", SecProspectusSearch),
        _sec("sec_prospectus", SecProspectus),
        _sec("sec_form4_xml", SecForm4Xml),
        _sec("sec_form345_bulk", SecForm345Bulk),
        _sec("sec_company_facts", SecCompanyFacts),
        _sec("sec_nport_holdings", NportHoldings),
        _sec("sec_fund_tickers", SecFundTickerMap),
        _sec("sec_fund_objectives", SecFundObjectives),
        _sec("sec_fund_series", SecFundSeries),
        SourceSpec("treasury", "treasury", "treasury", TreasuryParYields, 1.0),
        SourceSpec(
            "fred",
            "fred",
            "fred",
            FredObservations,
            0.5,  # FRED allows 120 requests a minute
            FRED_KEY,
            "create a free FRED account (fredaccount.stlouisfed.org) and add the key to .env",
            tries=4,
            not_found=missing_series,
            rejected=too_many_vintages,
            query_param="api_key",
            options=_fred_options,
        ),
        SourceSpec(
            "fred_release_dates",
            "fred",
            "fred",
            FredReleaseDates,
            0.5,
            FRED_KEY,
            "create a free FRED account (fredaccount.stlouisfed.org) and add the key to .env",
            tries=4,
            query_param="api_key",
            options=_fred_options,
        ),
        SourceSpec(
            "tiingo_prices",
            "tiingo",
            "tiingo",
            TiingoDailyPrices,
            72.0,  # free tier: 50 requests an hour
            env_names.TIINGO_API_KEY,
            "create a free Tiingo account (tiingo.com) and add the key to .env",
            _token,
            tries=4,
        ),
        SourceSpec(
            "tiingo_listings",
            "tiingo",
            "tiingo",
            TiingoSupportedTickers,
            72.0,
            env_names.TIINGO_API_KEY,
            "create a free Tiingo account (tiingo.com) and add the key to .env",
            _token,
            tries=4,
        ),
        SourceSpec(
            "tiingo_nav",
            "tiingo",
            "tiingo",
            TiingoFundNav,
            72.0,
            env_names.TIINGO_API_KEY,
            "create a free Tiingo account (tiingo.com) and add the key to .env",
            _token,
            tries=4,
        ),
        SourceSpec(
            "tiingo_nav_tickers",
            "tiingo",
            "tiingo",
            TiingoNavTickers,
            72.0,
            env_names.TIINGO_API_KEY,
            "create a free Tiingo account (tiingo.com) and add the key to .env",
            _token,
            tries=4,
        ),
        SourceSpec(
            "tiingo_meta",
            "tiingo",
            "tiingo",
            TiingoListingMeta,
            72.0,
            env_names.TIINGO_API_KEY,
            "create a free Tiingo account (tiingo.com) and add the key to .env",
            _token,
            tries=4,
        ),
        *(
            SourceSpec(
                name,
                "fmp",
                "fmp",
                build,
                1.0,
                env_names.FMP_API_KEY,
                "create a free FMP account (financialmodelingprep.com) and add the key to .env",
                tries=2,  # a 402 / 401 is raised at once (``refused``); a 5xx is tried once more
                rejected=fmp_client.refused,
                query_param="apikey",  # FMP takes the key only in the query string
            )
            for name, build in (
                ("fmp_probe", FmpProbe),
                ("fmp_estimates", FmpAnalystEstimates),
                ("fmp_targets", FmpPriceTargets),
                ("fmp_ratings", FmpRatings),
            )
        ),
        *(
            SourceSpec(
                name,
                "finnhub",
                "finnhub",
                build,
                1.0,  # free tier: 60 calls a minute
                env_names.FINNHUB_API_KEY,
                "create a free Finnhub account (finnhub.io) and add the key to .env",
                _finnhub_token,
                tries=2,
                rejected=finnhub_client.refused,
            )
            for name, build in (
                ("finnhub_probe", FinnhubProbe),
                ("finnhub_recommendations", FinnhubRecommendations),
            )
        ),
        *(
            SourceSpec(
                name,
                "finra",
                "finra",
                build,
                0.5,  # documented 1,200 sync requests a minute per IP; stay far under it
                tries=4,
                transport=finra_client.query_transport,
            )
            for name, build in (
                ("finra_short_interest", FinraShortInterest),
                ("finra_short_volume", FinraShortVolume),
            )
        ),
        SourceSpec(
            "yahoo_analyst",
            "yahoo",
            "yahoo",
            YahooAnalyst,
            1.0,  # no published limit; YfData's hidden crumb requests bypass the limiter
            tries=2,  # a 404 is raised at once (``refused``); a 5xx or a 429 is tried once more
            rejected=yahoo_client.refused,
            transport=yahoo_client.yahoo_transport,
            transport_options=_yahoo_transport_options,
        ),
        SourceSpec("sp500_history", "sp500_history", "sp500_history", Sp500Membership, 1.0),
        SourceSpec("published", "published", "published", PublishedSeries, 1.0),
    )
}


@dataclass(frozen=True)
class SessionInputs:
    """What a session source is built from: settings, the environment and the shared
    limiters (``limiter(key, min_interval_s)``: one per key, across threads and processes)."""

    settings: RegistrySettings
    env: Env
    limiter: Callable[[str, float], Limiter]
    interval: float  # the section's min_interval_s (or the spec's default)


@dataclass(frozen=True)
class SessionSpec:
    """A source over a stateful session (a local gateway socket), built unconnected."""

    name: str
    section: str
    limiter: str  # every message waits on this key
    build: Callable[[SessionInputs], Source]
    kind: type  # the class ``build`` returns; its ``name`` is the raw-store source name
    min_interval_s: float = 0.0
    env_vars: tuple[str, ...] = ()  # all required
    env_hint: str = "add it to .env"
    more_limiters: tuple[str, ...] = ()  # further limiter keys ``build`` uses (same section)


IBKR_HISTORICAL = "ibkr_historical"  # second limiter key: historical-data requests


def _ibkr(inputs: SessionInputs) -> Source:
    """IB Gateway, read-only (ADR 0026): host / port / client id from the environment."""
    options = inputs.settings.ibkr
    config = GatewayConfig(
        host=str(inputs.env(env_names.IBKR_HOST)),
        port=int(str(inputs.env(env_names.IBKR_PORT))),
        client_id=int(str(inputs.env(env_names.IBKR_CLIENT_ID))),
        market_data_type=options.market_data_type,
        connect_timeout_s=options.connect_timeout_s,
        request_timeout_s=options.request_timeout_s,
        stream_wait_s=options.stream_wait_s,
    )
    gateway = IbkrMarketData(
        config,
        general=inputs.limiter("ibkr", inputs.interval),
        historical=inputs.limiter(IBKR_HISTORICAL, options.historical_min_interval_s),
    )
    return IbkrSource(gateway)


SESSION_SOURCES: dict[str, SessionSpec] = {
    s.name: s
    for s in (
        SessionSpec(
            "ibkr",
            "ibkr",
            "ibkr",
            _ibkr,
            IbkrSource,
            0.02,
            (env_names.IBKR_HOST, env_names.IBKR_PORT, env_names.IBKR_CLIENT_ID),
            "run IB Gateway (read-only API) and set it in .env (README, Live verification)",
            (IBKR_HISTORICAL,),
        ),
    )
}


# Fixture sources by name: directory (None: the default) -> source.
# Failover groups (ADR 0090): a name a task asks for that is served by ONE of several sources, in
# the order ``sources.toml`` gives (``[chains] order``). Built over the members available.
FAILOVERS: dict[str, Callable[[RegistrySettings], tuple[str, ...]]] = {
    "chains": lambda settings: tuple(settings.chain_order)
}

FIXTURES: dict[str, Callable[[Path | None], FixtureSource]] = {"synthetic": golden_source}


# Bought files in a folder the owner points a task at (``--source-dir``), not an HTTP vendor:
# no transport, pacing or ``sources.toml`` section (ADR 0084).
FILE_SOURCES: dict[str, Callable[[Path | None], Source]] = {"hod_files": hod_files}


def fixture_source(name: str, directory: Path | None = None) -> FixtureSource:
    """The fixture source ``name`` over ``directory``. Unknown names raise ``KeyError``."""
    return FIXTURES[name](directory)


@dataclass
class Built:
    """Sources by name, and why each unavailable one was left out."""

    sources: dict[str, Source] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    limiters: dict[str, Limiter] = field(default_factory=dict)  # by limiter key


def unavailable(spec: SourceSpec | SessionSpec, settings: RegistrySettings, env: Env) -> str | None:
    if not settings.vendor(spec.section).enabled:
        return f"[{spec.section}] is disabled in sources.toml"
    switch = None if isinstance(spec, SessionSpec) else spec.switch
    if switch and not settings.vendor(spec.section).switches.get(switch, True):
        return f"[{spec.section}] {switch} is false in sources.toml"
    names = spec.env_vars if isinstance(spec, SessionSpec) else (spec.env_var, *spec.more_env_vars)
    for name in names:
        if name is not None and env(name) is None:
            return f"{name} is not set: {spec.env_hint}"
    return None


def interval(spec: SourceSpec | SessionSpec, settings: RegistrySettings) -> float:
    """The pacing floor: the section's ``min_interval_s``, else the spec's default."""
    configured = settings.vendor(spec.section).min_interval_s
    return spec.min_interval_s if configured is None else configured


# Sources that may take the stepped limiter (``build_sources(stepped=...)``): the ones a
# filing-text run requests together, so they share one SEC pace.
STEPPED_SOURCES = frozenset({"sec_filing_text", "sec_filings", "sec_daily_index"})
DEFAULT_CEILING = 4.0  # max_interval_s when a section does not set it: 4 x the floor


def pacing(spec: SourceSpec, settings: RegistrySettings) -> Pacing:
    """The key's adaptive pacing: floor / ceiling / start from its section, the rest from
    ``[http]``. A ceiling or start that does not fit the floor fails with the section."""
    vendor, floor = settings.vendor(spec.section), interval(spec, settings)
    ceiling = (
        vendor.max_interval_s if vendor.max_interval_s is not None else DEFAULT_CEILING * floor
    )
    try:
        return Pacing(
            min_interval_s=floor,
            max_interval_s=ceiling,
            start_interval_s=vendor.start_interval_s,
            backoff_factor=settings.http_backoff_factor,
            speedup_factor=settings.http_speedup_factor,
            speedup_after=settings.http_speedup_after,
            error_window=settings.http_error_window,
            max_error_rate=settings.http_max_error_rate,
        )
    except ValueError as exc:
        raise ConfigurationError(f"sources.toml [{spec.section}]: {exc}") from exc


def build_sources(
    settings: RegistrySettings,
    env: Env,
    names: Iterable[str] | None = None,
    limits_dir: Path | None = None,
    fixture_dir: Path | None = None,
    stepped: Collection[str] = (),
) -> Built:
    """Build the named sources (default: every vendor source, HTTP and session); a named
    fixture source reads ``fixture_dir``. Unknown names raise ``KeyError``.

    ``stepped`` names the sources of this run that take the stepped rate governor
    (``StepLimiter``: ``[sec_edgar] filing_text_max_rps`` .. ``min_rps``) instead of their key's
    plain limiter; default none, so the nightly keeps its fixed floor. Only ``STEPPED_SOURCES``
    (the SEC filing-text sources) may be named. They share ONE ``StepLimiter`` over the key's
    state file (``Built.limiters["sec_stepped"]``; the other ``sec`` sources keep ``Built.
    limiters["sec"]``, and the file lock serialises both)."""
    unknown = sorted(set(stepped) - STEPPED_SOURCES)
    if unknown:
        raise KeyError(f"not steppable: {unknown} (steppable: {sorted(STEPPED_SOURCES)})")
    asked = list(dict.fromkeys([*SOURCES, *SESSION_SOURCES] if names is None else names))
    groups = {n: _members(n, settings) for n in asked if n in FAILOVERS}
    wanted = list(dict.fromkeys(m for n in asked for m in groups.get(n, (n,))))
    directory = limits_dir or Path(settings.limits_dir)
    breakers: dict[str, CircuitBreaker] = {}
    built = Built()
    limiters = built.limiters

    def limiter(key: str, pace: Pacing | float) -> Limiter:
        if key not in limiters:
            limiters[key] = Limiter(key, pace, directory)
        return limiters[key]

    for name in wanted:
        if name in FIXTURES:
            built.sources[name] = fixture_source(name, fixture_dir)
            continue
        if name in FILE_SOURCES:
            built.sources[name] = FILE_SOURCES[name](fixture_dir)
            continue
        if name in SESSION_SOURCES:
            session = SESSION_SOURCES[name]
            reason = unavailable(session, settings, env)
            if reason is not None:
                built.skipped[name] = reason
                continue
            inputs = SessionInputs(settings, env, limiter, interval(session, settings))
            built.sources[name] = session.build(inputs)
            continue
        spec = SOURCES[name]
        reason = unavailable(spec, settings, env)
        if reason is not None:
            built.skipped[name] = reason
            continue
        key = spec.limiter
        slot = f"{key}_stepped" if name in stepped else key  # ``Built.limiters`` key
        if slot in limiters:
            pass
        elif name in stepped:
            limiters[slot] = StepLimiter(
                key,
                settings.sec_filing_text_max_rps,
                settings.sec_filing_text_min_rps,
                settings.sec_filing_text_recover_s,
                settings.sec_filing_text_error_cooldown_s,
                directory,
            )
        else:
            limiter(key, pacing(spec, settings))
        if key not in breakers:
            breakers[key] = CircuitBreaker(key, settings.http_breaker_failures)
        http = _http(spec, settings, env, limiters[slot], breakers[key])
        built.sources[name] = spec.build(http, **spec.options(settings))
    for group, members in groups.items():
        _failover(built, group, members, asked)
    return built


def _http(
    spec: SourceSpec, settings: RegistrySettings, env: Env, pacer: Limiter, breaker: CircuitBreaker
) -> Http:
    """The ``Http`` client of ``spec``'s source: its transport (credentials in headers, a query
    parameter or the vendor's own auth), retry policy, the key's limiter and breaker."""
    secret = env(spec.env_var) if spec.env_var else None
    headers = spec.headers(secret)
    extra = {"secrets": env} if spec.more_env_vars else {}  # the credential lookup
    transport = (
        spec.transport(headers, **spec.transport_options(settings), **extra)
        if spec.transport
        else urllib_transport(headers=headers)
    )
    if spec.query_param and secret:
        transport = with_query_param(transport, spec.query_param, secret)
    policy = RetryPolicy(
        tries=spec.tries,
        max_total_s=settings.http_max_retry_s,
        not_found=spec.not_found,
        rejected=spec.rejected,
    )
    return Http(transport, policy, pacer, breaker)


def _members(group: str, settings: RegistrySettings) -> tuple[str, ...]:
    """The sources of failover ``group`` in the configured order (unknown names are errors)."""
    order = FAILOVERS[group](settings)
    unknown = [m for m in order if m not in SOURCES]
    if unknown or not order:
        raise ConfigurationError(f"sources.toml [{group}] order: unknown source(s) {unknown}")
    return order


def _failover(built: Built, group: str, members: tuple[str, ...], asked: list[str]) -> None:
    """Replace the members built for ``group`` by one ``FailoverSource`` over those available;
    a member left out says why in ``skipped`` (the group's reason lists them all)."""
    live = [src for m in members if isinstance(src := built.sources.get(m), ProbeSource)]
    reasons = [f"{m}: {built.skipped[m]}" for m in members if m in built.skipped]
    for member in members:
        if member not in asked:
            built.sources.pop(member, None)
            built.skipped.pop(member, None)
    if live:
        built.sources[group] = FailoverSource(live)
    else:
        built.skipped[group] = "; ".join(reasons)


def raw_source(spec: SourceSpec) -> str:
    """The name ``spec``'s source stores raw responses under: its class's ``name``
    (``raw/source=<name>/...``), which several specs may share (the SEC sources)."""
    name = getattr(spec.build, "name", None)
    if not isinstance(name, str):
        raise TypeError(f"source {spec.name!r}: its class declares no raw source name")
    return name


def raw_sections(
    specs: Mapping[str, SourceSpec] = SOURCES,
    sessions: Mapping[str, SessionSpec] = SESSION_SOURCES,
) -> dict[str, str]:
    """raw source name -> the sources.toml section its specs read (one each, by design;
    ``raw_retention_days`` there sets how long its raw responses are kept)."""
    out: dict[str, str] = {}
    pairs = [(raw_source(spec), spec.section) for spec in specs.values()]
    pairs += [(str(getattr(s.kind, "name", "")), s.section) for s in sessions.values()]
    for name, section in pairs:
        if out.setdefault(name, section) != section:
            raise ValueError(f"raw source {name!r} is in sections {out[name]} and {section}")
    return out


# Fixed at import from the declared source classes (tests that swap a spec's ``build`` for a
# fake do not change where the real source stores its raw responses).
RAW_SECTIONS: Mapping[str, str] = raw_sections()


def limiter_keys(
    specs: Mapping[str, SourceSpec] = SOURCES,
    sessions: Mapping[str, SessionSpec] = SESSION_SOURCES,
) -> dict[str, set[str]]:
    """limiter key -> the sources.toml sections its sources read (one each, by design)."""
    out: dict[str, set[str]] = {}
    pairs = [(spec.limiter, spec.section) for spec in specs.values()]
    for session in sessions.values():
        pairs += [(key, session.section) for key in (session.limiter, *session.more_limiters)]
    for key, section in pairs:
        out.setdefault(key, set()).add(section)
    return out


def build_text_model(
    base_url: str,
    model: str,
    timeout_s: float,
    max_tokens: int,
    credential: str | None,
    retries: int = 2,
    extra: Mapping[str, Any] | None = None,
    provider: str = "default",
    structured: str = "none",
) -> ChatCompletions:
    """The text model behind screener drafts (ADR 0041): an OpenAI-compatible chat client at
    ``base_url`` for ``model`` answering as the ``llm.toml`` provider ``provider``, the
    credential (``$ALGOTRADE_LLM_API_KEY_<ID>``; a local server needs none) as a bearer header,
    never in the URL; a busy provider is retried ``retries`` times. Built here, like every
    vendor client, so the API imports only the registry."""
    headers = {"Authorization": f"Bearer {credential}"} if credential else {}
    transport = json_post_transport(timeout=timeout_s, headers=headers)
    return ChatCompletions(
        base_url,
        model,
        transport,
        pause,
        max_tokens,
        retries,
        extra=extra or {},
        provider=provider,
        structured=structured,
    )


def build_claude_cli(
    command: str,
    model: str,
    timeout_s: float,
    retries: int,
    env: Mapping[str, str],
    provider: str,
    structured: str = "none",
) -> ClaudeCli:
    """The Claude Code provider of the text model (ADR 0041, amended 2026-10-08): ``command``
    (the absolute path of ``claude``) run headless for ``model`` under the owner's own login,
    with exactly ``env`` as the child's environment (``config.env.claude_cli_env``), answering
    as the ``llm.toml`` provider ``provider``. Built here, like every client."""
    return ClaudeCli(command, model, env, timeout_s, retries, provider, structured=structured)


def build_pauser(key: str, directory: Path | None = None) -> Callable[[float], None]:
    """A ``pause(seconds)`` for an owner-run tool that waits between its own calls (the golden
    run's ``--pace`` / ``--batch-pause`` / a 429): the ``key`` limiter holds for the seconds and
    waits them out (``Limiter.pause``), so the wait is the framework's, not a ``sleep`` in the
    tool. ``directory`` is for tests."""
    return Limiter(key, Pacing(0.0), directory or DEFAULT_DIR).pause
