"""The one site-settings loader (``config/site/settings.py``): typed objects from every
``config/site/*.toml``, defaults for what is missing, and errors that name the file, section
and key for anything unknown, mistyped or out of range."""

import tomllib
from typing import Any

import pytest

from algotrade.config.site.settings import (
    BacktestSettings,
    NightlySettings,
    ScreeningSettings,
    SourcesSettings,
    UniverseSettings,
    load_features,
    load_nightly,
    load_sources,
    load_universe,
)
from algotrade.core.model.errors import ConfigurationError
from algotrade.storage.configs.files import MemoryConfigStore
from algotrade.storage.factory import open_config_store
from tests.conftest import REPO_ROOT

SITE = REPO_ROOT / "config" / "site"


def site(name: str) -> dict[str, Any]:
    return tomllib.loads((SITE / f"{name}.toml").read_text())


def test_the_committed_site_files_load() -> None:
    store = MemoryConfigStore(
        {("site", "settings", n): site(n) for n in ("sources", "nightly", "universe")}
    )
    sources, nightly, universe = load_sources(store), load_nightly(store), load_universe(store)
    assert sources.vendor("massive").min_interval_s == 12.5 and sources.actions_window == (-7, 30)
    assert (sources.earnings_days, sources.earnings_lookback_days) == (60, 7)
    assert sources.vendor("cboe").enabled and sources.limits_dir == "var/run/limits"
    assert sources.vendor("sec_edgar").raw_retention_days == 7
    assert sources.vendor("cboe").raw_retention_days is None  # the global window
    assert (
        sources.vendor("tiingo").raw_retention_days == 90
    )  # explicit: not replayable on the free tier
    cboe = sources.vendor("cboe")
    assert (cboe.min_interval_s, cboe.max_interval_s, cboe.start_interval_s) == (1.05, 5.0, None)
    assert sources.chain_order == ("schwab", "cboe") and not sources.vendor("schwab").enabled
    assert sources.chain_workers == 2 and sources.chain_priority_symbols[:2] == ("SPY", "QQQ")
    assert (sources.descriptions_per_night, sources.descriptions_refresh_days) == (100, 365)
    assert sources.sec_fund_quarters == 6
    assert sources.sec_statements_priority_min_adv_usd == 10_000_000.0
    assert (sources.http_backoff_factor, sources.http_speedup_factor) == (1.5, 1.05)
    assert (sources.http_speedup_after, sources.http_error_window) == (100, 50)
    assert sources.http_max_error_rate == 0.10
    assert nightly.max_catch_up == 5 and universe.source == "nasdaq_trader"
    defaults = site("defaults")
    assert BacktestSettings.parse(defaults["backtest"], "b") == BacktestSettings()
    assert ScreeningSettings.parse(defaults["screening"], "s") == ScreeningSettings()


def test_missing_files_fall_back_to_defaults() -> None:
    empty = MemoryConfigStore({})
    assert load_sources(empty) == SourcesSettings()
    assert load_nightly(empty) == NightlySettings()
    assert load_universe(empty) == UniverseSettings()


@pytest.mark.parametrize(
    ("doc", "message"),
    [
        ({"retention": 3}, r"sources.toml: unknown keys \['retention'\]"),
        ({"massive": {"min_interval": 1}}, r"sources.toml \[massive\]: unknown keys"),
        ({"cboe": {"days": 3}}, r"\[cboe\]: unknown keys \['days'\]"),
        ({"massive": {"min_interval_s": "fast"}}, r"\[massive\] min_interval_s: expected a number"),
        ({"massive": {"min_interval_s": -1}}, r"expected a number >= 0, got -1"),
        ({"massive": {"corporate_actions_window": [1]}}, "a list of 2 integers"),
        ({"cboe": {"enabled": "yes"}}, r"\[cboe\] enabled: expected true or false"),
        ({"chains": {"workers": 0}}, r"workers: expected an integer >= 1"),
        (
            {"massive": {"descriptions_per_night": -1}},
            r"descriptions_per_night: expected an integer",
        ),
        ({"massive": {"descriptions_refresh_days": 1.5}}, r"descriptions_refresh_days: expected"),
        (
            {"sec_edgar": {"statements_priority_min_adv_usd": -1}},
            r"statements_priority_min_adv_usd",
        ),
        ({"sec_edgar": {"fund_quarters": -2}}, r"fund_quarters: expected an integer >= 0"),
        ({"sec_edgar": {"raw_retention_days": 0}}, r"\[sec_edgar\] raw_retention_days: expected"),
        ({"sec_edgar": {"raw_retention_days": 1.5}}, r"raw_retention_days: expected an integer"),
        ({"chains": {"workers": True}}, r"workers: expected an integer"),
        ({"http": {"limits_dir": ""}}, "limits_dir: expected a non-empty string"),
        ({"http": 3}, "unknown keys"),
        ({"quality": {"max_chain_fetch_failures": 1.5}}, "a fraction between 0 and 1"),
        ({"quality": {"max_chain_stale_share": -0.1}}, "max_chain_stale_share: expected a number"),
        ({"quality": {"max_chain_stale_share_core": 2}}, "a fraction between 0 and 1"),
        ({"quality": {"max_chain_stale_sessions": 0}}, "max_chain_stale_sessions: expected an"),
        ({"quality": {"min_chain_coverage": 0.95}}, r"\[quality\]: unknown keys"),
        ({"quality": {"min_calendar_future_dates": -1}}, r"min_calendar_future_dates: expected an"),
        ({"quality": {"max_filings_failed": 2}}, "a fraction between 0 and 1"),
        (
            {"cboe": {"min_interval_s": 2, "max_interval_s": 1}},
            r"\[cboe\] max_interval_s: expected >= min",
        ),
        ({"cboe": {"min_interval_s": 1, "start_interval_s": 0.5}}, r"\[cboe\] start_interval_s"),
        (
            {"cboe": {"max_interval_s": 2, "start_interval_s": 3}},
            r"start_interval_s: expected between",
        ),
        ({"cboe": {"max_interval_s": -1}}, r"max_interval_s: expected a number >= 0"),
        ({"chains": {"priority_symbols": "SPY"}}, r"priority_symbols"),
        ({"chains": {"order": "schwab"}}, r"order"),
        ({"http": {"backoff_factor": 0.5}}, r"\[http\] backoff_factor: expected a number >= 1"),
        ({"http": {"speedup_factor": 0.9}}, r"speedup_factor: expected a number >= 1"),
        ({"http": {"speedup_after": 0}}, r"speedup_after: expected an integer >= 1"),
        ({"http": {"error_window": 0}}, r"error_window: expected an integer >= 1"),
        ({"http": {"max_error_rate": 2}}, r"max_error_rate: expected a fraction"),
        ({"http": {"pace": 1}}, r"\[http\]: unknown keys \['pace'\]"),
        ({"etf_holdings": {"keep_top": -1}}, r"\[etf_holdings\] keep_top: expected an integer"),
        ({"etf_holdings": {"fallback_scope": "some"}}, r"\[etf_holdings\] fallback_scope"),
        (
            {"etf_holdings": {"fallback_min_adv_usd": -1}},
            r"fallback_min_adv_usd: expected a number",
        ),
        ({"etf_holdings": {"per_night": -1}}, r"\[etf_holdings\] per_night: expected an integer"),
        ({"etf_holdings": {"min_interval_s": 1}}, r"\[etf_holdings\]: unknown keys"),
        ({"etf_holdings": {"raw_retention_days": 3}}, r"\[etf_holdings\]: unknown keys"),
        ({"fmp": {"daily_budget": -1}}, r"\[fmp\] daily_budget: expected an integer >= 0"),
        ({"fmp": {"licence": "free"}}, r"\[fmp\] licence"),
        ({"finnhub": {"licence": "free"}}, r"\[finnhub\] licence"),
        ({"yahoo": {"licence": "free"}}, r"\[yahoo\] licence"),
        ({"yahoo": {"per_night": -1}}, r"\[yahoo\] per_night: expected an integer >= 0"),
        ({"yahoo": {"run_budget_s": 0}}, r"\[yahoo\] run_budget_s: expected an integer >= 1"),
        ({"yahoo": {"standby_days": 0}}, r"\[yahoo\] standby_days: expected an integer >= 1"),
        ({"yahoo": {"backfill_batch": 0}}, r"\[yahoo\] backfill_batch: expected an integer >= 1"),
        ({"yahoo": {"backfill_min_interval_s": -1}}, r"\[yahoo\] backfill_min_interval_s"),
        ({"ssga": {"etf_files": "no"}}, r"\[ssga\] etf_files: expected true or false"),
        ({"etf_holdings": {"refresh": 7}}, r"\[etf_holdings\]: unknown keys \['refresh'\]"),
    ],
)
def test_sources_errors_name_the_key(doc: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        SourcesSettings.from_document(doc)


def test_nightly_and_universe_errors_name_the_key() -> None:
    with pytest.raises(ConfigurationError, match=r"nightly.toml \[sessions\] max_catch_up"):
        NightlySettings.from_document({"sessions": {"max_catch_up": 0}})
    with pytest.raises(ConfigurationError, match=r"\[notify\]: unknown keys"):
        NightlySettings.from_document({"notify": {"slack": "x"}})
    with pytest.raises(ConfigurationError, match=r"\[notify\] email: expected a table"):
        NightlySettings.from_document({"notify": {"email": "x"}})
    with pytest.raises(
        ConfigurationError, match=r"\[notify.email\] smtp_port: expected an integer"
    ):
        NightlySettings.from_document({"notify": {"email": {"smtp_port": 0}}})
    with pytest.raises(ConfigurationError, match="source: expected one of"):
        UniverseSettings.from_documents({"source": "ftp"})
    with pytest.raises(ConfigurationError, match="security_types: expected a list of strings"):
        UniverseSettings.from_documents({"security_types": "ETF"})
    with pytest.raises(ConfigurationError, match=r"leverage_markers\[1\]"):
        UniverseSettings.from_documents({"leverage_markers": ["ok", "(unclosed"]})


def test_run_defaults_are_typed_with_nested_paths() -> None:
    bt = BacktestSettings.parse({"costs": {"slippage_bps": 2}, "price_adjustment": "none"}, "x")
    assert bt.costs.slippage_bps == 2.0 and bt.price_adjustment == "none"
    with pytest.raises(ConfigurationError, match=r"cfg \[backtest.costs\]: unknown keys"):
        BacktestSettings.parse({"costs": {"fee": 1}}, "cfg [backtest]")
    with pytest.raises(ConfigurationError, match=r"\[backtest.limits\] allow_short"):
        BacktestSettings.parse({"limits": {"allow_short": 1}}, "cfg [backtest]")
    with pytest.raises(ConfigurationError, match="price_adjustment: expected one of"):
        BacktestSettings.parse({"price_adjustment": "dividends"}, "cfg [backtest]")
    with pytest.raises(ConfigurationError, match="max_universe_age_days"):
        ScreeningSettings.parse({"max_universe_age_days": 1.5}, "cfg [screening]")


def test_rebalance_selection_is_typed() -> None:
    default = BacktestSettings()
    assert (default.rebalance_selection, default.selection_lag_sessions) == ("none", 1)
    for value in ("none", "monthly", "weekly", "21d", "1d"):
        assert (
            BacktestSettings.parse({"rebalance_selection": value}, "x").rebalance_selection == value
        )
    bt = BacktestSettings.parse({"selection_lag_sessions": 3}, "x")
    assert bt.selection_lag_sessions == 3
    for bad in ("daily", "0d", "d", "monthly ", "-2d"):
        with pytest.raises(ConfigurationError, match=r"cfg \[backtest\] rebalance_selection"):
            BacktestSettings.parse({"rebalance_selection": bad}, "cfg [backtest]")
    with pytest.raises(ConfigurationError, match="rebalance_selection: expected a non-empty"):
        BacktestSettings.parse({"rebalance_selection": 30}, "cfg [backtest]")
    for lag in (0, 1.5, True):
        with pytest.raises(ConfigurationError, match="selection_lag_sessions"):
            BacktestSettings.parse({"selection_lag_sessions": lag}, "cfg [backtest]")


@pytest.mark.parametrize(
    ("doc", "message"),
    [
        ({"leverage_patterns": [r"(\d)x"]}, r"leverage_patterns\[0\]: needs a named group"),
        ({"leverage_patterns": [r"(?P<n>"]}, r"leverage_patterns\[0\]"),
        ({"leverage_exclusions": ["ok", "[bad"]}, r"leverage_exclusions\[1\]"),
        ({"inverse_markers": "short"}, "inverse_markers: expected a list of strings"),
        ({"leverage_conventions": {"pattern": "x"}}, "expected a list of tables"),
        ({"leverage_conventions": [{"pattern": "x"}]}, r"leverage_conventions\[0\]: expected"),
        (
            {"leverage_conventions": [{"pattern": "(", "leverage": 2}]},
            r"leverage_conventions\[0\] pattern",
        ),
        (
            {"leverage_conventions": [{"pattern": "x", "leverage": 0}]},
            "leverage: expected a non-zero number",
        ),
        (
            {"leverage_conventions": [{"pattern": "x", "leverage": "2"}]},
            "leverage: expected a number",
        ),
    ],
)
def test_leverage_rule_errors_name_the_key(doc: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        UniverseSettings.from_documents(doc)


def test_leverage_rules_load_in_order() -> None:
    doc = {
        "leverage_conventions": [
            {"pattern": "^A Ultra Short", "leverage": -2},
            {"pattern": "^A Ultra", "leverage": 2.5},
        ],
        "leverage_patterns": [r"(?P<n>\d)x"],
    }
    settings = UniverseSettings.from_documents(doc)
    assert settings.leverage_conventions == (("^A Ultra Short", -2.0), ("^A Ultra", 2.5))
    assert settings.leverage_patterns == (r"(?P<n>\d)x",)


# ----------------------------------------------------------------------------- rollups.toml


def test_rollup_params_typed_from_the_declared_defaults() -> None:
    from dataclasses import dataclass  # noqa: PLC0415

    from algotrade.config.site.settings import load_rollups, rollup_params  # noqa: PLC0415

    @dataclass(frozen=True)
    class Params:
        n: int = 5
        x: float = 0.5
        on: bool = True
        label: str = "a"
        fixed: tuple[int, ...] = (1, 2)  # not scalar: not a key

        def __post_init__(self) -> None:
            if self.n > 100:
                raise ValueError("n too big")

    declared = {"r@v1": Params(), "plain@v1": None}
    doc = {"r@v1": {"n": 7, "x": 1, "on": False, "label": "b"}}
    out = rollup_params(doc, declared)
    assert out == {"r@v1": Params(7, 1.0, False, "b"), "plain@v1": None}
    assert rollup_params(None, declared)["r@v1"] == Params()
    for bad, problem in (
        ({"other@v1": {}}, "unknown keys"),
        ({"plain@v1": {}}, "unknown keys"),
        ({"r@v1": {"fixed": [1]}}, "unknown keys"),
        ({"r@v1": {"n": "7"}}, "expected an integer"),
        ({"r@v1": {"n": 101}}, r"rollups.toml \[r@v1\]: n too big"),
    ):
        with pytest.raises(ConfigurationError, match=problem):
            rollup_params(bad, declared)
    store = MemoryConfigStore({("site", "settings", "rollups"): doc})
    assert load_rollups(store, declared)["r@v1"].n == 7


def test_one_rollups_params_read_from_its_own_section_only() -> None:
    from dataclasses import dataclass  # noqa: PLC0415

    from algotrade.config.site.settings import load_rollup  # noqa: PLC0415

    @dataclass(frozen=True)
    class Params:
        n: int = 5

    other = {"other@v1": {"anything": 1}}  # another rollup's section: not this reader's concern
    store = MemoryConfigStore({("site", "settings", "rollups"): {"r@v1": {"n": 3}, **other}})
    assert load_rollup(store, "r@v1", Params()) == Params(3)
    assert load_rollup(store, "absent@v1", Params()) == Params()  # no section: the defaults
    bad = MemoryConfigStore({("site", "settings", "rollups"): {"r@v1": {"m": 3}}})
    with pytest.raises(ConfigurationError, match=r"unknown keys \['m'\]"):
        load_rollup(bad, "r@v1", Params())


def test_site_rollups_toml_loads_for_every_registered_rollup() -> None:
    from algotrade.config.site.settings import rollup_params  # noqa: PLC0415
    from algotrade.features.registry import GROUPS  # noqa: PLC0415

    doc = tomllib.loads((SITE / "rollups.toml").read_text())
    params = rollup_params(doc, {k: r.params for k, r in GROUPS.items()})
    assert params["option_liquidity@v1"] == GROUPS["option_liquidity@v1"].params  # defaults
    assert params["price_stats@v2"] == GROUPS["price_stats@v2"].params


def figi_store(rows: list[dict[str, str]]) -> MemoryConfigStore:
    return MemoryConfigStore({}, overrides={"figi": rows})


def test_figi_overrides_load_through_the_universe_loader() -> None:
    rows = [
        {"symbol": "dfac", "figi": "BBG011DXY5J0", "note": "first FIGI; vendor flips"},
        {"symbol": "MMEDV", "figi": "", "note": "when-issued line: no FIGI of its own"},
    ]
    settings = load_universe(figi_store(rows))
    assert settings.figi_overrides == {"DFAC": "BBG011DXY5J0", "MMEDV": None}


def test_the_committed_figi_overrides_file_loads() -> None:
    load_universe(open_config_store(REPO_ROOT / "config"))  # header + comments only: valid


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([{"symbol": "A", "figi": "BBG1", "note": ""}], "line 2: figi 'BBG1' is not a composite"),
        ([{"symbol": "", "figi": "BBG011DXY5J0", "note": ""}], "line 2: symbol is required"),
        (
            [{"symbol": "A", "figi": "", "note": ""}, {"symbol": "a", "figi": "", "note": ""}],
            "line 3: A is listed twice",
        ),
        (
            [
                {"symbol": "A", "figi": "BBG011DXY5J0", "note": ""},
                {"symbol": "B", "figi": "BBG011DXY5J0", "note": ""},
            ],
            "line 3: BBG011DXY5J0 is forced for two symbols",
        ),
        ([{"symbol": "A", "figi": "", "why": ""}], r"unknown column\(s\) \['why'\]"),
    ],
)
def test_figi_override_errors_name_the_line(rows: list[dict[str, str]], message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        load_universe(figi_store(rows))


def test_etf_holdings_settings_and_the_issuer_sections() -> None:
    sources = SourcesSettings.from_document(site("sources"))
    assert (sources.etf.refresh_days, sources.etf.keep_top, sources.etf.per_night) == (7, 100, 200)
    assert (sources.etf.fallback_scope, sources.etf.fallback_min_adv_usd) == ("liquid", 5_000_000.0)
    for issuer in ("ssga", "ishares"):  # State Street also serves SPY's membership file
        assert sources.vendor(issuer).enabled and sources.vendor(issuer).raw_retention_days == 14
    document = {
        "etf_holdings": {
            "refresh_days": 3, "keep_top": 0, "fallback_scope": "all", "fallback_min_adv_usd": 2e6,
        }
    }  # fmt: skip
    custom = SourcesSettings.from_document(document)
    assert (custom.etf.refresh_days, custom.etf.keep_top) == (3, 0)
    assert (custom.etf.fallback_scope, custom.etf.fallback_min_adv_usd) == ("all", 2_000_000.0)


def test_the_macro_calendar_threshold_loads() -> None:
    assert SourcesSettings.from_document(site("sources")).min_calendar_future_dates == 1
    document = {"quality": {"min_calendar_future_dates": 3}}
    assert SourcesSettings.from_document(document).min_calendar_future_dates == 3


def test_the_delisted_tickers_floor_loads() -> None:
    assert SourcesSettings.from_document(site("sources")).min_delisted_tickers == 10_000
    document = {"quality": {"min_delisted_tickers": 5}}
    assert SourcesSettings.from_document(document).min_delisted_tickers == 5


def test_the_filings_threshold_loads() -> None:
    assert SourcesSettings.from_document(site("sources")).max_filings_failed == 0.05
    document = {"quality": {"max_filings_failed": 0.2}}
    assert SourcesSettings.from_document(document).max_filings_failed == 0.2


def test_the_chronic_stale_chain_limit_loads() -> None:
    assert SourcesSettings.from_document(site("sources")).max_chain_stale_sessions == 5
    document = {"quality": {"max_chain_stale_sessions": 3}}
    assert SourcesSettings.from_document(document).max_chain_stale_sessions == 3


def test_the_filings_backfill_cap_loads() -> None:
    assert SourcesSettings.from_document(site("sources")).filings_backfill_per_night == 50
    document = {"quality": {"filings_backfill_per_night": 0}}
    assert SourcesSettings.from_document(document).filings_backfill_per_night == 0


def test_a_legacy_spy_holdings_section_keeps_its_switch_under_the_new_name() -> None:
    """Files from before ``[ssga]`` had ``[spy_holdings]``: ``enabled = false`` must still turn
    State Street off, but its pacing (0 s, one request a day) is not inherited by the fund files."""
    off = SourcesSettings.from_document({"spy_holdings": {"enabled": False, "min_interval_s": 0.0}})
    assert not off.vendor("ssga").enabled and off.vendor("ssga").min_interval_s is None
    on = SourcesSettings.from_document({"spy_holdings": {"enabled": True}})
    assert on.vendor("ssga").enabled
    both = SourcesSettings.from_document(
        {"spy_holdings": {"enabled": False}, "ssga": {"enabled": True}}
    )
    assert both.vendor("ssga").enabled  # the new section wins
    assert SourcesSettings.from_document({}).vendor("ssga").enabled


def test_ibkr_and_verification_settings() -> None:
    from algotrade.config.site.settings import (  # noqa: PLC0415
        VerificationSettings,
        load_verification,
    )

    sources = SourcesSettings.from_document(site("sources"))
    assert sources.vendor("ibkr").enabled and sources.vendor("ibkr").raw_retention_days == 30
    assert (sources.ibkr.market_data_type, sources.ibkr.stream_wait_s) == (3, 4.0)
    assert (sources.ibkr.connect_timeout_s, sources.ibkr.request_timeout_s) == (10.0, 60.0)
    ibkr = sources.ibkr
    assert (ibkr.contracts_refresh_days, ibkr.contracts_batch, ibkr.iv_batch) == (30, 25, 50)
    assert (ibkr.iv_history_days, ibkr.iv_backfill_per_night) == (730, 100)
    assert ibkr.historical_min_interval_s == 10.0  # the default is not lowered
    roots = {r.symbol: r for r in ibkr.futures_roots}
    assert ibkr.futures_front == 6 and {"CL", "NG", "GC", "HG", "ZN", "ZB", "VX"} <= set(roots)
    assert (roots["SB"].exchange, roots["SB"].trading_class) == ("NYBOT", "SB")
    named = SourcesSettings.from_document({"ibkr": {"futures_roots": ["vx:cfe:VX"]}})
    assert named.ibkr.futures_roots[0].trading_class == "VX"
    with pytest.raises(ConfigurationError, match="ROOT:EXCHANGE"):
        SourcesSettings.from_document({"ibkr": {"futures_roots": ["CL"]}})
    trial = SourcesSettings.from_document({"ibkr": {"historical_min_interval_s": 5}})
    assert trial.ibkr.historical_min_interval_s == 5.0  # the owner's trial pace
    assert sources.max_verify_failures == 0.10
    store = MemoryConfigStore({("site", "settings", "verification"): site("verification")})
    verification = load_verification(store)
    assert verification == VerificationSettings()  # the file states the defaults
    assert verification.core_symbols[:3] == ("AAPL", "SPY", "QQQ") and verification.rotating == 10
    assert load_verification(MemoryConfigStore({})) == VerificationSettings()
    custom = VerificationSettings.from_document(
        {"sample": {"core_symbols": ["aapl"], "rotating": 0}, "tolerances": {"iv_abs": 0.05}}
    )
    assert (custom.core_symbols, custom.rotating, custom.iv_abs) == (("AAPL",), 0, 0.05)


@pytest.mark.parametrize(
    ("doc", "message"),
    [
        ({"ibkr": {"market_data_type": 5}}, r"\[ibkr\] market_data_type: expected 1 \(live\)"),
        ({"ibkr": {"iv_batch": 0}}, r"\[ibkr\] iv_batch: expected an integer >= 1"),
        (
            {"ibkr": {"historical_min_interval_s": -1}},
            r"\[ibkr\] historical_min_interval_s: expected a number >= 0",
        ),
        (
            {"ibkr": {"historical_min_interval_s": "fast"}},
            r"\[ibkr\] historical_min_interval_s: expected a number",
        ),
        ({"ibkr": {"host": "x"}}, r"\[ibkr\]: unknown keys \['host'\]"),  # host comes from .env
        ({"ibkr": {"max_interval_s": 1}}, r"\[ibkr\]: unknown keys \['max_interval_s'\]"),  # fixed
        ({"quality": {"max_verify_failures": 2}}, "a fraction between 0 and 1"),
    ],
)
def test_ibkr_errors_name_the_key(doc: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        SourcesSettings.from_document(doc)


def test_verification_errors_name_the_key() -> None:
    from algotrade.config.site.settings import VerificationSettings  # noqa: PLC0415

    with pytest.raises(ConfigurationError, match=r"verification.toml \[sample\]: unknown keys"):
        VerificationSettings.from_document({"sample": {"core": ["A"]}})
    with pytest.raises(ConfigurationError, match="warn_multiple: expected a number >= 1"):
        VerificationSettings.from_document({"tolerances": {"warn_multiple": 0.5}})


def test_the_committed_feature_files_load() -> None:
    names = sorted(p.stem for p in (SITE / "features").glob("*/*.toml"))
    store = open_config_store(str(REPO_ROOT / "config"))
    assert store.names("site", "features") == names
    assert names == [
        "allocation",
        "bands",
        "corporate_actions",
        "earnings",
        "event_calendar",
        "filings",
        "forward",
        "fundamentals",
        "liquidity",
        "positioning",
        "price",
        "regime",
        "shorting",
        "statements",
        "swing",
        "volatility",
        "volume",
        "vrp",
        "wings",
    ]
    definitions = load_features(store)
    assert {d.name for d in definitions} >= {"liquidity_class", "div_yield", "near_52w"}
    assert [d.name for d in definitions if d.materialise] == ["div_yield", "pe_ratio"]


def test_pacing_settings_are_typed() -> None:
    cboe_doc = {"min_interval_s": 1, "max_interval_s": 4, "start_interval_s": 2}
    doc = {
        "http": {"backoff_factor": 2, "speedup_after": 10, "max_error_rate": 0.2},
        "cboe": cboe_doc,
        "chains": {"priority_symbols": ["spy", "QQQ"], "order": ["schwab", "cboe"]},
        "massive": {},
    }
    s = SourcesSettings.from_document(doc)
    cboe = s.vendor("cboe")
    assert (cboe.min_interval_s, cboe.max_interval_s, cboe.start_interval_s) == (1.0, 4.0, 2.0)
    assert s.chain_priority_symbols == ("SPY", "QQQ") and s.chain_order == ("schwab", "cboe")
    assert (s.http_backoff_factor, s.http_speedup_after, s.http_max_error_rate) == (2.0, 10, 0.2)
    assert s.vendor("massive").max_interval_s is None  # the registry's default ceiling


def test_description_settings_are_typed_and_zero_turns_the_nightly_requests_off() -> None:
    doc = {
        "massive": {"descriptions_per_night": 0, "descriptions_refresh_days": 90},
        "sec_edgar": {"fund_quarters": 2},
    }
    s = SourcesSettings.from_document(doc)
    assert (s.descriptions_per_night, s.descriptions_refresh_days, s.sec_fund_quarters) == (
        0,
        90,
        2,
    )


def test_the_analyst_vendors_are_personal_licence_with_fmp_s_daily_budget() -> None:
    s = SourcesSettings.from_document(tomllib.loads((SITE / "sources.toml").read_text()))
    assert (s.fmp_licence, s.finnhub_licence, s.fmp_daily_budget) == ("personal", "personal", 200)
    assert (s.vendor("fmp").min_interval_s, s.vendor("finnhub").min_interval_s) == (1.0, 1.0)
    assert SourcesSettings().fmp_daily_budget == 200  # the default is the site value (ADR 0068)


def test_yahoo_is_owner_only_with_its_own_caps_and_cache() -> None:
    site_value = SourcesSettings.from_document(tomllib.loads((SITE / "sources.toml").read_text()))
    assert site_value.yahoo == SourcesSettings().yahoo  # the default is the site value (ADR 0080)
    y = site_value.yahoo
    assert (y.licence, y.per_night, y.refresh_days, y.run_budget_s) == ("yahoo", 360, 14, 900)
    assert (y.standby_days, y.backfill_batch, y.backfill_min_interval_s) == (45, 500, 0.3)
    assert y.cache_dir == "var/cache/yahoo"
    assert site_value.vendor("yahoo").min_interval_s == 1.0
    assert site_value.vendor("yahoo").raw_retention_days == 365  # Yahoo cannot replay a day
    changed = SourcesSettings.from_document({"yahoo": {"per_night": 5, "cache_dir": "x/y"}})
    assert (changed.yahoo.per_night, changed.yahoo.cache_dir) == (5, "x/y")


def test_every_vendor_section_sets_each_of_its_keys_explicitly() -> None:
    """A vendor key the site file does not set falls back to its code default silently: the
    Power-plan edit (#405) folded ``monthly_symbol_budget`` and ``licence`` into a comment line,
    and the 2010+ backfill ran on the free tier's 450 names."""
    from algotrade.config.site.settings import VENDOR_EXTRAS  # noqa: PLC0415

    doc = tomllib.loads((SITE / "sources.toml").read_text())
    missing = {
        section: [key for key in keys if key not in doc[section]]
        for section, keys in VENDOR_EXTRAS.items()
        if section in doc
    }
    assert {s: keys for s, keys in missing.items() if keys} == {}


def test_analyst_snapshot_settings_default_and_validate() -> None:
    settings = SourcesSettings.from_document(site("sources"))
    assert (settings.fmp_refresh_days, settings.finnhub_per_night) == (7, 300)
    assert settings.max_analyst_failed == 0.20 and settings.finnhub_refresh_days == 7
    assert settings.fmp_refused_hold_days == 90
    assert settings.max_analyst_backlog == 0.25
    assert settings.fmp_run_budget_s == 1500
    document = {
        "fmp": {"refresh_days": 3, "run_budget_s": 60},
        "finnhub": {"refresh_days": 5},
        "quality": {"max_analyst_failed": 0.5, "max_analyst_backlog": 0.1},
    }
    changed = SourcesSettings.from_document(document)
    assert changed.fmp_refresh_days == 3 and changed.max_analyst_failed == 0.5
    assert changed.finnhub_refresh_days == 5 and changed.fmp_run_budget_s == 60
    assert changed.max_analyst_backlog == 0.1
