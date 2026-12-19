# Data vendors

Decision record: [ADR 0012](../adr/0012-data-vendors.md). Researched 2026-10-02; re-check
limits and prices before relying on them. Free vs paid at a glance: [vendor-inventory/inventory.md](vendor-inventory/inventory.md).

Every vendor sits behind the same source interface in `libs/sources/algotrade_sources/`. Adding or
swapping a vendor never touches storage, features, strategies or the UI.

**Pacing is shared.** Each source is declared once in `sources/framework/registry.py` with its
`config/site/sources.toml` section and a limiter key (`schwab`, `cboe`, `nasdaqtrader`, `ssga`,
`nasdaq`, `ishares`, `proshares`, `massive`, `sec`, `treasury`, `fred`, `tiingo`, `fmp`, `finnhub`, `yahoo`, `published`, `ibkr`, `ibkr_historical`). One limiter per key (`sources/framework/limiter.py`)
spaces requests across every worker thread **and every process** on the machine (a lock file
per key under `[http] limits_dir`, default `var/run/limits/`), so a backfill and the nightly
run never exceed a vendor's limit together. The pace is **adaptive** between the section's
`min_interval_s` (floor) and `max_interval_s` (ceiling): a 429 holds every process for its
`Retry-After` (at most 300 s; a vendor asking for more, e.g. a day, is given up on at once: the
request fails with `GaveUpError`, holding nothing, and the run's item budgets move on) and
multiplies the interval by `[http] backoff_factor`; more than
`max_error_rate` errors over the last `error_window` responses slows it down the same way;
`speedup_after` clean responses in a row speed it up by `speedup_factor`, never below the
floor (see [configuration.md](../configuration.md#vendor-pacing)). The IB Gateway session
source (`ibkr`, `ibkr_historical`) is not HTTP and keeps a fixed `min_interval_s`. Retries live in
`sources/framework/http.py`: other failures back off, and one request gives up after
`[http] max_retry_s`. After `[http] breaker_failures` consecutive 403/5xx from a vendor its
circuit opens: the rest of the run's items for that vendor fail at once with
`FETCH_ERROR: <key>: circuit open ...` (run PARTIAL) instead of each burning its retries.

## By use case

| Data | Primary (free) | Alternatives | Notes |
|---|---|---|---|
| Ticker universe | Nasdaq Trader symbol directory (`nasdaqlisted.txt`, `otherlisted.txt`, `options.txt`) | — | Official, free, updated daily |
| S&P 500 membership | SPY daily holdings file (State Street) | — | Membership changes become events |
| ETF holdings (top holdings and weights per fund) | **Issuer daily files**: State Street SPDR workbooks, iShares CSVs, the ProShares daily CSV; **SEC N-PORT** for the funds they do not cover (ADR 0035) | Vanguard / Invesco / ARK sites (no usable public file, see below) | Accepted (ADR 0035) |
| Company details (name, SIC, sector, state, fiscal year end) | SEC EDGAR submissions (free; contact email in the user agent) | Massive ticker details | Implemented, phase 1.7 |
| Event filings (8-K with items; NT 10-K / NT 10-Q, SC TO-I, Form 25 / 25-NSE, 424B4, Form 10 `10-12B`; with acceptance time) | SEC EDGAR submissions: `filings.recent` plus the older pages in `filings.files` (free; same contact and pacing; `sources/vendors/sec/submissions.py`, `sec_filings`) | none | Adapter implemented; the `filings` task stores it (ADR 0050) |
| Event-form filers by day (which CIKs filed one of those forms) | SEC EDGAR daily form index `www.sec.gov/Archives/edgar/daily-index/<YYYY>/QTR<n>/form.<YYYYMMDD>.idx` (free; same contact and pacing; `sources/vendors/sec/daily_index.py`, `sec_daily_index`): fixed-width lines, no items or acceptance time, so the nightly asks only the filers' submissions; a day with no index (weekend, holiday, not yet published) answers 403 `AccessDenied` | none | Implemented; the nightly `filings` reads it (ADR 0050) |
| IPO facts and lock-up expiry (424B4 final prospectuses, any issuer) | SEC EDGAR full-text search `efts.sec.gov/LATEST/search-index?q="lock-up"&forms=424B4` by month (public, used by SEC's own search page, not documented as an API; same contact and pacing; `sec_prospectus_search`), then each prospectus's main document (`sec_prospectus`) and its issuer's submissions (`sec_filings`) for the acceptance instant. Nasdaq's IPO calendar (`api.nasdaq.com/api/ipo/calendar`) is NOT used: its terms of use (nasdaq.com/legal, May 2026) bar automated capture. Recall: a prospectus spelling it only `lockup` is not listed | none | Implemented; the nightly `ipo-lockups` reads the last 30 days, `--since 2005-01-01` backfills (ADR 0050, edge build D8) |
| Form 4 insider transactions, history (2006+; no acceptance time: the sets carry the filing date only) | SEC Insider Transactions Data Sets `www.sec.gov/files/dera/data/insider-transactions-data-sets/<YYYY>q<N>_form345.zip` (free; same contact and pacing; `sources/vendors/sec/form345_bulk.py`, `sec_form345_bulk`): tab-separated tables, `DD-MON-YYYY` dates, published quarterly (a missing file: not yet); the acceptance time of each filing comes from the issuer's submissions (`sec_filings` with the insider forms) | none | Implemented; the `insider` backfill reads it (EB D6) |
| Form 4 insider transactions, per filing (the nightly) | SEC EDGAR ownership XML `www.sec.gov/Archives/edgar/data/<cik>/<accession>/<file>.xml` (free; same contact and pacing; `sources/vendors/sec/form4_xml.py`, `sec_form4_xml`): the submissions' `primaryDocument` names an `xsl...` HTML rendering, the raw XML is the file name without that directory; the daily form index (`sec_daily_index`, forms `4` and `4/A`) names the day's filers | none | Implemented; the nightly `insider` reads it (EB D6) |
| Company description (stocks, ADRs) | Massive ticker overview (`/v3/reference/tickers/{ticker}`; one request per ticker; free tier) | none free | Implemented (ADR 0034): capped per night |
| Fund description (ETFs) | SEC prospectus investment objective (Risk/Return Summary data sets + `company_tickers_mf.json`; official, free) | issuer fund pages (per-site terms, not used) | Implemented (ADR 0034): the objective sentence, ~74% of ETFs |
| Shares outstanding (market cap) | SEC EDGAR company facts (XBRL; free; same contact and pacing) | Massive ticker details (`share_class_shares_outstanding`) | Implemented, phase 2b.4 |
| Revenue, net income, diluted EPS (TTM, P/E) | SEC EDGAR company facts (the same document and request as the share counts) | none planned | Implemented, `financials@v3` |
| Daily stock and ETF bars (swing / momentum) | Massive (formerly Polygon) free tier: all US tickers, 2 years history, 5 calls/min; "grouped daily" = whole market in 1 call | Alpaca (free account), IBKR, Yahoo (unofficial, history backfill only) | |
| IV history / IV rank (enrichment) | **IBKR** (ADR 0028): IB's daily 30-day IV and HV per underlying, years of history; personal-use licence | our IV30 history (from the Cboe chains), the fallback | Implemented: `ibkr_iv@v1`, `iv_rank` with `iv_rank_source` |
| End-of-day option chains | **Failover of account-based sources** (ADR 0090, `[chains] order`): **Schwab Market Data** `/chains` first (below), **Cboe delayed-quotes feed** (ADR 0014; Cloudflare-blocked since 2026-11-19, not evaded) last; Massive options snapshot deferred. The Cboe feed: whole chain + Greeks + IV + OI and the underlying's `iv30` in one request per underlying; about 4.2k requests a night | IBKR for a focused list / cross-check; Schwab Trader API (free with account; Greeks; all expiries in one call; 120 req/min); Tradier (needs a brokerage account for Greeks); Alpaca (free indicative feed, history from 2024-02); Massive options (paid, from ~$29/mo; licensed fallback) | No free source covers end-of-day chains for the whole universe with history. **We build our own IV history from day one.** |
| End-of-day option chains, history 2002 on (survivorship-free) | **HistoricalOptionData Level 2** (DeltaNeutral LLC; $1,495 once, daily or monthly zips of CSVs, the owner downloads them; `sources/vendors/historicaloptiondata`, `hod_files`, a folder source, no HTTP): raw 16:00 bid / ask / last / volume / open interest for about 4,300 underlyings incl. delisted names, plus stock quotes, option statistics, dividends and splits; personal licence | ORATS ($599, 2007 on) | Implemented (ADR 0084): `option-history-import` into its own store, `docs/data/option-history.md` |
| Futures (later) | **IBKR** (contracts, history, including recently expired) | Databento (pay-as-you-go history), Massive futures (paid), Yahoo/Stooq continuous (unofficial, unclear rolls) | |
| Risk-free rates (option pricing) | **U.S. Treasury daily par yield curve** (official, free, no key; one CSV per year) | FRED (`DGS*`, needs a key), SOFR (overnight only) | Implemented, phase 2b.1 (ADR 0021) |
| Analyst estimates, price targets, ratings (free tier) | **Yahoo** (unofficial, owner-only licence, ADR 0080: read per name when FMP has none: `analyst_*@v2`), **FMP** `/stable` (`analyst-estimates` annual, `price-target-consensus`, `grades-consensus`; key in the query string; personal licence) and **Finnhub** (`stock/recommendation`); what each key may call is `analyst/vendor_access` | the paid tiers of both (`period=quarter`, Finnhub `stock/price-target`: DENIED on the free plan) | Adapters, the by-hand `analyst-probe` and the nightly `analyst-snapshot` implemented (ADR 0068); the feature groups `analyst_estimates@v2`, `analyst_targets@v2`, `analyst_ratings@v2`, `analyst_revisions@v2` are built (docs/data/layers.md) |
| Short interest (twice a month) and daily short-sale volume | **FINRA Query API** (`api.finra.org`, anonymous; `consolidatedShortInterest` by `settlementDate`, `regShoDaily` by `tradeReportDate`); `no_ml` tables | `cdn.finra.org` daily files (website terms: no ML, no database), Nasdaq short-interest pages (scraping), FMP (paid) | Implemented (EB D9): `short-interest`, `short-volume` |
| Synthetic | `sources/fixtures/` (golden datasets) | — | Lets the whole pipeline run in CI with no account |

## Schwab Market Data chains (primary for options, ADR 0090)

`GET api.schwabapi.com/marketdata/v1/chains?symbol=<S>&contractType=ALL&includeUnderlyingQuote=true`:
one call per underlying, read with the owner's own developer app (`vendors/schwab/`,
`[schwab] enabled = false` until set up; `ALGOTRADE_SCHWAB_*` in `.env.example`). The refresh token
expires every 7 days (the owner re-consents weekly); a refused token, 401 or 403 raises, never
"no chain". Paced at 0.55 s (the 120 a minute is third-party-reported: **owner to confirm**).
Volatility percent becomes a decimal, the session is the New York date, `iv30` is null (UNKNOWN).
The fixture follows the documented schema, not a recorded payload. Licence: an open owner decision.

## Cboe delayed-quotes feed (last in the chain failover; blocked since 2026-11-19)

`https://cdn-api.cboe.com/api/global/delayed_quotes/options/<SYMBOL>.json` (index options
use a leading underscore, e.g. `_SPX`). Checked 2026-10-02: SPY returned 13,280 contracts.

| Per contract | bid/ask (+ sizes), last, volume, open interest, IV, delta, gamma, vega, theta, rho, theo |
|---|---|
| Per underlying | price, OHLC, previous close, volume, `iv30` |

Caveats, handled in `libs/sources/algotrade_sources/vendors/cboe/option_chains.py`:

- **Not a licensed product:** the undocumented feed behind cboe.com; it can change or disappear.
- Delayed quotes, valid for end-of-day use; `open_interest` is OCC's figure of the previous session;
  Greeks and IV are Cboe's model values (ours, `quant/`, cross-check them).
- **Rate limit (measured 2026-10-03):** Cloudflare allows ~**60 requests per rolling minute**
  (1/s all 200; 2/s and 1.2/s answer 429 `error code: 1015` with `Retry-After` ~47-60 s). Paced at
  `[cboe] min_interval_s = 1.05` (~57/min; 2 workers share the limiter), backing off to
  `max_interval_s = 5.0` on 429s or errors: **~75 min for the ~4.2k-underlying universe**.
- Fetch order: the configured `[chains] priority_symbols` (SPY, QQQ, IWM, sector ETFs, VIX
  ETPs...) and S&P 500 members first, then by the latest `liquidity_class@v1` and chain open
  interest, then the rest alphabetically, so a cut-short run keeps the names that matter.
  A symbol with **no published chain answers 403 with S3's `AccessDenied` XML**: read as NO_CHAIN,
  not counted by the circuit breaker (`missing_chain`); any other 403 (a Cloudflare block, HTML)
  stays an error, and over 25% of optionable names with no chain makes the run PARTIAL.
- Raw responses are about 1–3 GB/day across the universe, so raw retention is limited
  (ADR 0014, `algotrade-ingest purge-raw --keep-days 90`).

## Cboe VIX family indices and VX futures (implemented, EB D3)

Free static files on Cboe's CDN, no key; personal non-commercial use only (https://www.cboe.com/terms/),
never redistributed, so no vendor data is committed (the fixtures are made up in the real format).
Verified 2026-10-17.

- **Indices** `https://cdn.cboe.com/api/global/us_indices/daily_prices/<VIX9D|VIX6M|VVIX|SKEW|COR1M|COR3M|DSPX>_History.csv`
  (a 307 to `cdn-api.cboe.com`, followed): `DATE,OPEN,HIGH,LOW,CLOSE` (VVIX: `DATE,VVIX`, the close
  only), `MM/DD/YYYY`, VIX9D from 2011, VIX6M from 2008, VVIX from 2006. They are
  `[[series]]` of `config/site/series/cboe.toml` (read with `macro.toml`; `published` source, `csv` parser, `IDX:<KEY>` in
  `macro/series`): no code. **VIX and VIX3M stay FRED's** (`VIXCLS`, `VXVCLS`, the same closes). The
  index files' `Last-Modified` was Friday 21:31 UTC (17:31 New York) for Friday's close, so
  `release_lag_days = 1` errs late (vintage = observation + 1 day, ADR 0048).
  **EB D4 (2026-11-01):** SKEW (close only, from 1990-01-02), COR1M and COR3M (OHLC, from 2006-01-03),
  DSPX (close only, from 2014-06-19), measured the same day; same personal-use licence as the rest
  of the Cboe files (no different terms found). Stored although no setup reads them yet (owner tenet).
  **Strategy benchmarks, the rest (2026-11-01):** BFLY (from 1986-06-20), CMBO (1986-06-30), CLL (2008-08-26),
  PPUT (1986-06-30), close only, same files and terms, beside PUT / WPUT / BXM / BXMD / CNDR (ADR 0084).
- **VX futures** `https://cdn.cboe.com/data/us/futures/market_statistics/historical_data/VX/VX_<expiry>.csv`,
  one file per contract holding its whole life: `Trade Date,Futures,Open,High,Low,Close,Settle,Change,
  Total Volume,EFP,Open Interest`. History starts with the 2013 contracts (403 for earlier ones). The
  directory cannot be listed, so `tasks/market/volatility/vx_futures.py` generates the expiries by Cboe's rule
  (monthly: the Wednesday 30 days before the third Friday of the next month, 30 days before the
  preceding business day when that Friday is a holiday; weeklies: every Wednesday; a holiday
  Wednesday moves to the session before: 2024-06-18 and 2014-03-18 exist, the Wednesdays after them
  answer 403) and asks for each; a never-listed expiry answers S3's `AccessDenied` 403
  (`missing_chain`: NO_DATA, not an error, not the circuit breaker). 731 candidates for 2013-2026.
- **Quirks.** `Futures` is the contract MONTH label (`F (Jan 2025)`), also on the weeklies of that
  month, so the expiry is the file's date; before 2013-05-20 `Settle` is 0 (none published); a day
  without a trade has 0 open/high/low/close with a settle: a 0 price is stored null. `Change` and
  `Total Volume` are as published. A file's `Last-Modified` is about 01:05 New York time the day
  AFTER the last trade date it holds (a rewritten 2025 file was modified in December 2025), so a
  night's run after the close does not yet have that night's settle.
- **known_from (ADR 0007 / 0050).** A row has a `known_from` date: the NEXT SESSION after its trade
  date (the file is regenerated ~01:05 ET the morning after), for a backfill and the nightly alike;
  `knowledge_ts` is only the write instant. `data.volatility.vx_futures(session=S)` keeps rows with
  `known_from <= S`. The incremental run writes only rows after the latest stored trade date, so it
  never sees a revised older row; `--force` refetches and writes rows that are new or differ, a
  restated one known from the later of that and the session after the fetch's day (both versions
  kept). Contract days use the NYSE calendar: a CFE-only contract on an NYSE holiday shows as NO_DATA.
  The macro index series use the lag rule above.
- **Pacing** `[cboe_vx] min_interval_s` in `sources.toml`, 0.5 (static S3 objects, no published limit; a 2013-
  backfill is ~730 requests, about 6 minutes). Backfill: `algotrade-ingest vx-futures --from
  2013-01-01 --to 2026-12-31` (`--from` / `--to` bound the expiries; resumable: an interrupted run
  continues from its staging, a finished one never asks for a settled expiry again). The nightly
  `vx-futures` step is optional with a WARN-only check (`vx_futures_fresh`).

## Massive daily bars and corporate actions (implemented, phase 1.4)

Host `https://api.massive.com`; the key (`ALGOTRADE_MASSIVE_API_KEY` in `.env`) is sent as an
`Authorization: Bearer` header, never in URLs, raw files or logs.

| Data | Endpoint | Stored as |
|---|---|---|
| Daily bars, whole market per request | `/v2/aggs/grouped/locale/us/market/stocks/{date}?adjusted=false` | `bars/1d`, **unadjusted**; invalid rows dropped and counted |
| Splits | `/stocks/v1/splits` (date window, paginated) | `events/split` (ratio = split_to / split_from) |
| Dividends | `/stocks/v1/dividends` (date window, paginated) | `events/dividend` (same ex-date amounts summed) |

Free tier: 5 requests/minute, so requests are spaced 12.5 s apart (`[massive]
min_interval_s`, shared by bars, corporate actions and the ticker list). `algotrade-ingest bars
--from 2024-10-01 --to 2026-10-01` backfills two years (~500 requests, ~1h45m) and resumes
where it stopped; nightly fetches the session's bars and a corporate-action window (-7 to +30
days; `[massive]` in `config/site/sources.toml`). Massive preferred tickers (`KIMpL`) are mapped to the universe's ACT style (`KIM$L`).
Prices are adjusted at read time (`none`, `splits`, `total_return`; setting
`[backtest] price_adjustment`).

### Massive delisted tickers (stored first; ADR 0087)

`GET /v3/reference/tickers?market=stocks&active=false&limit=1000`, cursor-paged through
`next_url` (key in the Authorization header only), is the free survivorship-free list of what
the active universe lacks: 23,557 records in 24 pages on 2026-10-24. The `delisted-tickers`
task (in no workflow) writes it as a full snapshot per session to `instruments/delisted_tickers`
(`ticker`, `name`, `exchange` = the MIC, `vendor_type`, `security_type`, `cik`, `figi`,
`share_class_figi`, `end_date`); `end_date` is Massive's `delisted_utc` day, the vendor's last
trading day: identity (the id merge and the data-quality report), never a feature. Gaps, all
measured on that pull: `type` is null before 2017 (28% of the rows; `security_type` is also null
for the unmapped `INDEX`); FIGI covers 3-18% of the names delisted 2010-2018 and 37-78% from
2019; CIK 79-97%; 505 rows (2%) carry no `delisted_utc`; no OTC names and no ETFs before 2016;
a renamed company's old ticker is absent. Tickers go through `act_symbol` like the active list
(`KIMpL` -> `KIM$L`, a lowercase `w` / `r` mark upper-cased); no two records collapsed on it.
Request budget: the shared `massive` limiter (`[massive] min_interval_s` = 12.5 s, the free
tier's 5 a minute), so about 24 requests = 5 minutes; a pull under `[quality]
min_delisted_tickers` (10,000) rows FAILS. Merged into `instruments/listing_history` (ADR 0087); the starts
it lacks come from `/v3/reference/tickers/{T}?date=D` (`delisted-details`, 12.5 s a request). A 60-record slice:
`tests/fixtures/sources/massive/inactive_tickers_slice.json`.

## Tiingo daily prices from 2018 (implemented, ADR 0050)

Host `https://api.tiingo.com`; the key (`ALGOTRADE_TIINGO_API_KEY` in `.env`, a free account) is
sent as an `Authorization: Token` header, never in URLs, raw files or logs. Licence `personal`
(`[tiingo] licence`). One request per ticker returns the whole window:
`/tiingo/daily/{ticker}/prices?startDate=2018-01-01&endDate=D&format=json` (a share class is
written `BRK-B`; an unknown ticker answers 404). The payload's `open` / `high` / `low` /
`close` / `volume` are **unadjusted**; they are stored as `bars/1d` rows with `source =
"tiingo"` by the `bars-history` task (the `adj*` fields are ignored: corporate actions apply at
read time, ADR 0016). `splitFactor` and `divCash` stay in the parsed payload: the task checks
the splits against `events/split` and writes the splits and dividends Massive's shallow history
lacks (`events/split`, and `events/dividend` for ex-dates before Massive's first one, 2024-09;
`divCash` is unadjusted, in the ex-date's share terms, untyped; `known_from` = the ex-date, as
Tiingo gives no declaration date). `bars-history --actions-only --from-listings --since
2002-01-01` stores that history back to 2002 without the bars.

Free tier: 500 unique symbols a month, 50 requests an hour, 1,000 a day, so requests are spaced
72 s apart (`[tiingo] min_interval_s`) and the ~140 scoped names take about 3 hours. The Power
tier ($10 a month) lifts the symbol cap (5,000 requests an hour) for the full tier A / B set.
Why Tiingo: Stooq's daily CSV now answers with a browser-verification page, and Massive's free
tier stops at two years.

### Tiingo supported tickers (adapter on a recorded slice; ADR 0018 amendment)

`https://apimedia.tiingo.com/docs/tiingo/daily/supported_tickers.zip`: one public ZIP with one
CSV (`ticker, exchange, assetType, priceCurrency, startDate, endDate`: the first and last day
Tiingo has prices; 108,972 rows on 2026-10-08, internal / personal licence, so the repo holds
only a 244-row slice, `tests/fixtures/sources/tiingo/supported_tickers_slice.csv`). The
`listing-history` task (in no workflow) keeps USD, NYSE / NASDAQ / AMEX / ARCA / BATS (NYSE
MKT and NYSE ARCA are ours AMEX and ARCA), Stock or ETF and a plain ticker (the file also lists
preferreds, units, notes and expiring warrants as `BC/PA`, `CFX 5.75`, `CAPTW(EXP20260807)`),
and writes `instruments/listing_history`; a live name's `endDate` is the file's latest day and
is stored open. Ids come from `instruments/symbol_history` overlap or, once a meta pull fills
`perma_ticker`, `EQ:TIINGO:<permaTicker>` (never `EQ:<symbol>`). Gate: if `permaTicker` needs a
paid fundamentals plan, edges ED6b returns to ADR 0018.

The meta pull: `GET /tiingo/fundamentals/meta?tickers=a,b,...` (batches of 100) answers one row per
listing that ever used each ticker (`permaTicker`, lowercase `ticker`, `name`, `isActive`; the sector
fields are gated on the free tier). `listing-history` asks it only for tickers whose listings have no
`symbol_history` id; `match_perma` fills `perma_ticker` by a unique match only. A listing's own bars
are `/tiingo/daily/<permaTicker>/prices`; `bars-history --from-listings` fetches by it and never
fetches a reused ticker that has none.

### Closed-end fund NAVs: Nasdaq MFQS `X<ticker>X` on Tiingo (edge build D5)

A closed-end fund of $75 M or more reports its NAV every evening to Nasdaq's Mutual Fund
Quotation Service under `X<ticker>X` (`PHK` -> `XPHKX`); Tiingo's supported-tickers file lists
them as exchange `NMFQS`, asset type `Mutual Fund` (49,827 rows on 2026-10-08, almost all ordinary
mutual funds, so a symbol built from a ticker counts only for a fund the `fund-nav` task has
matched: `XCATX` is a real fund, not Caterpillar's NAV). The series is the same
`/tiingo/daily/<symbol>/prices` request, same pace, same licence, history from 2004. The
`fund-nav` task (`tasks/market/fund_nav.py`, adapters `tiingo/nav.py`) takes the funds from the
reference (`security_type = CEF`, plus stocks named "Closed End Fund": 332 + the Calamos funds),
keeps the id of the fund, not of the NAV symbol, maps a fund only when Tiingo's listing holds its
NAV symbol (273 of 332 CEFs on the 2026-10-08 file), and writes `events/fund_nav` (`nav` the
unadjusted `close`; `known_from` the next session after the NAV date). CEFConnect's JSON has
the same numbers but its terms forbid automation: never used. BDCs have no daily NAV (quarterly,
10-Q `NetAssetValuePerShare`). Budget: one symbol per fund counted with `bars-history`'s
(`tiingo_budget`); about 300 symbols a month, 6 hours a run on the free tier: in no workflow.
The Tiingo licence is personal (`[tiingo] licence`): features derived from `events/fund_nav` must
carry it (ADR 0028), and readers go through `data.events` with `through` = the session.

### 10-K / 10-Q item sections (SEC EDGAR, edge build D10)

The text behind Lazy Prices, risk-factor change and MD&A tone. Per filing, one request for the
`primaryDocument` of the submissions JSON (inline-XBRL HTML, 0.3-10 MB) at
`https://www.sec.gov/Archives/edgar/data/<cik>/<accession>/<primaryDocument>`, on the shared `sec`
limiter (10 requests a second at most, the contact `User-Agent`); the listing is the existing
`sec_filings` source read with the periodic forms (10-K, 10-K/A, 10-Q, 10-Q/A: an amendment is its
own filing with its own accession and acceptance time). `vendors/sec_text/filing_items.py` turns the
HTML into plain text (standard library parser, no dependency) and splits the Item sections with
header patterns written here (EDGAR-CRAWLER is GPL-3: never imported or vendored; EDGAR-CORPUS,
Apache-2.0, is 10-K only to 2020 and 40 GB: not used). Only the sections are stored, never the
HTML (raw saved by the run is the extraction, 7-day retention): `events/filing_text`, one row per
filer (CIK), filing, item and parser version, `text` plain, `quality` OK / SHORT / TRUNCATED /
NOT_FOUND / NO_ITEMS, `known_from` the acceptance session (a later extraction that changes a text
is known only from the fetch's session; `text_sha` lets a re-extraction compare without reading the
text). Kept by default (size): the two highest-value sections, risk factors and MD&A (10-K items
1A and 7; 10-Q `II-1A` and `I-2`); `--items 1,1A,3,7,7A,9A,I-2,I-3,II-1,II-1A` keeps the full
set (the notes to the statements are the Financial Statement and Notes data sets', track E).
**Filer-first (D10b):** the CIKs are every filer of a 10-K / 10-Q in the window, read from the
EDGAR daily form index (the existing `sec_daily_index` source, one request a business day, about
250 a year, no raw copy kept; a weekday with no index that is not an SEC holiday fails the run), so
companies delisted before the first universe snapshot are covered. The full-index and the
submissions JSON were the other candidates: the daily index needs no new source, and a past
window's filer list is recorded in the run's stats so the `--limit` loop does not walk the days
again. **No instrument id is stored**: readers map a CIK to its instruments through the
`instruments/company` snapshot of their own session on every read (`data.filing_text`: by `ids`,
or `ids=None` for the scan of every filer, `ciks` narrowing it; the snapshot used is disclosed,
`pre_snapshot` before the first), so a delisted filer reads with a NULL id and no second copy of a
text is written. **Size and time** (all filers, about 3x the universe's): about 6,500 filers a
year, about 26,000 periodic filings a year, so about 416,000 documents over 2010-2025 (the
universe alone was about 160,000), about 450,000 rows with the default sections. About 55 KB
per filer-year in zstd Parquet is about 5-6 GB for the default sections, about 9 GB for the full
set. Requests: about 416,000 documents plus about 35,000 listings at 5 a second plus parse time,
40-80 hours detached in the three README windows (2021-, 2016-2020, 2010-2015; `--limit` bounds the
CIKs a run, `filing_text_min_free_gb` stops the run PARTIAL on a short disk). The internal disk
holds the default set; the full set wants an external volume (the store location is one setting,
`ALGOTRADE_DATA_URL`), after which a `--items` full run is a new read of every CIK. The nightly
increment (CIKs due a report and silent less than 400 days) is optional and WARN-only. Readers go
through `data.filing_text` (`known_from <= S`, the latest version per item). **Read-ahead and `--live-only`
(ADR 0050, amendment 2026-10-21):** documents are downloaded in threads and parsed in worker processes ahead of
the loop (about 4x at 5 requests a second on the measured set, identical rows), the SEC pace for this task steps
between 8 and 5 requests a second, and `--live-only` reads only the universe's operating companies first (the
recorded filer list stays every filer). **Delisted names for
D1:** the daily index gives CIKs, not tickers, so a delisted listing still has no ticker-to-CIK
mapping in the store; EDGAR's company-names history or the `instruments/company` snapshots over
time are the candidates for D1's Form 25 follow-up (not built here).

#### What reads it: filing text similarity (EB F, PR 1)

`filing_text_change@v1` compares each company's latest 10-K / 10-Q (known in the last five
sessions) with its year-ago filing, and `filing_text_similarity@v1` carries the result (150 days;
the 10-K risk factors 400). Cosine on raw word counts plus Jaccard on word sets, over the Item
sections the store holds; the maths is `quant/text/`, the pairing `features/rollups/text/
comparison.py`. Limits to know before reading a value: **no values exist until the D10 backfill
has run** (the groups are empty on every session before it), and the groups are computed over
history afterwards by `algotrade-ingest rollups --from D --to D2 --only filing_text_change@v1`
then `--only filing_text_similarity@v1` (in that order); **delisted names are uncovered**: the text
is stored for them (D10b) but a group row needs an instrument at the session, so a company with no
instrument in the `instruments/company` snapshot has no row; **Items 1 and 3 are read only if
stored** (the default keeps 1A, 7, I-2 and II-1A; a comparison uses the items present in both
filings); an Item 1A exists only from fiscal 2005; **amendments are excluded** as subject and as
comparator; a filing re-extracted by a later parser version is read from the session that version
ran, never earlier; a text re-extracted from a filing older than the five recent sessions is not
read as news.

### Filing cover shares per class (SEC EDGAR)

A multi-class filer (GOOGL / GOOG, ERIE and its unlisted Class B, BRK) states each class's shares
outstanding on the cover of its periodic report, tagged `dei:EntityCommonStockSharesOutstanding`
on a context whose one dimension is `us-gaap:StatementClassOfStockAxis` (a company's own member,
`goog:CapitalClassAMember`, included); the same member's context carries `dei:TradingSymbol` and
`dei:Security12bTitle`. `vendors/sec_cover/cover_shares.py` reads them from the filing's XBRL
instance (`<primary document stem>_htm.xml`, used only when the filing's `index.json` lists it):
two requests a filing on the shared `sec` limiter (10 requests a second at most, the contact
`User-Agent`). A class with no symbol (unlisted) keeps a null symbol, a single-class filer has a
null class member, a filing with no cover tags (most 40-F) is an empty answer, malformed XML a
`CoverParseError`. Adapter only: the table and the task that stores it follow.

### S&P 500 membership history (fja05680/sp500; edges ED6b-3)

`sp500_ticker_start_end.csv` of https://github.com/fja05680/sp500 (MIT licence, free, no key):
one row per membership interval since 1996 (`ticker, start_date, end_date`, a blank end is a
current member; reliable from about 2001). The `index-membership` task (in no workflow until the
owner has run it) writes `instruments/index_membership` keyed by the ticker the index used at the
time; `data.listings.universe_asof` joins it to the listing alive on the session (ADR 0013's
rule over history). The file is one 28 KB request (`[sp500_history]` in `sources.toml`); the
project's 5.5 MB daily-snapshot file is not read. The repo holds a 77-row slice of the file
(`tests/fixtures/sources/sp500_history/`), recorded 2026-10-08.

### The winners-sample test (edges ED6c)

`algotrade-ingest run winners-sample` fetches Tiingo daily bars from 2010 for a seeded 200-name
sample (100 delisted by year of end date 2011-2020, 50 live since 2010, 50 hand-listed winners)
and writes `var/logs/winners-sample-<session>.json` (per name: first and last bar against the
listing's dates, bar count against the exchange sessions, missing sessions, rows outside the
listing; overall: the share of delisted names with bars to their end date, the gap share, whether
a recycled ticker leaks another company's rows). It writes no table: the raw payloads are in
`raw/source=tiingo`. At most 200 unique symbols of the free tier's 500 a month.

## Analyst data: FMP, Finnhub and Yahoo (adapters, probe, nightly snapshot and feature groups implemented, ADR 0068; Yahoo stored only, ADR 0080)

Both are free-tier, personal-licence vendors (`[fmp]`, `[finnhub]` in `config/site/sources.toml`,
`licence = "personal"`), keyed in `.env`; what is stored is under "What is stored and when" below. Endpoints and
answers verified 2026-10-16 on the owner's free keys (AAPL); the plans change, so the table
`analyst/vendor_access` (the `analyst-probe` task, run by hand) is the record, not this page.

### Financial Modeling Prep

Host `https://financialmodelingprep.com/stable`; key `ALGOTRADE_FMP_API_KEY` as the `apikey`
query parameter, added by the registry's transport and never held by a source, a log line, an
error message or a raw path (`with_query_param`). About 250 calls a day on the free plan:
`[fmp] daily_budget = 200`, `min_interval_s = 1.0`.

| Endpoint | Free plan 2026-10-16 | Answer |
|---|---|---|
| `quote?symbol=` | ALLOWED | one record: price, day range, volume, market cap |
| `analyst-estimates?symbol=&period=annual&page=0&limit=` | ALLOWED | per fiscal period (future ones too): `revenue` / `ebitda` / `ebit` / `netIncome` / `sgaExpense` / `eps` with `Low` / `High` / `Avg`, `numAnalystsRevenue`, `numAnalystsEps` |
| `analyst-estimates?...&period=quarter` | DENIED: 402 `Premium Query Parameter` | text body |
| `price-target-consensus?symbol=` | ALLOWED | `targetHigh`, `targetLow`, `targetConsensus`, `targetMedian` |
| `grades-consensus?symbol=` | ALLOWED | `strongBuy`, `buy`, `hold`, `sell`, `strongSell`, `consensus` |
| `grades?symbol=&limit=` | ALLOWED | one record per rating action: `date`, `gradingCompany`, `previousGrade`, `newGrade`, `action` |

A symbol outside the plan's set also answers 402 (the same sentence, naming `symbol`): on
2026-10-16 CHWY (a mid-cap of the scope list) got 402 on every endpoint while AAPL answered, and
NVDA and JPM answered in a manual test, so the free plan is symbol-gated. Measured the same
day with one `price-target-consensus` call per name: 15 of the 104 scope names, 21 of 25 mega
and large caps and 2 of 25 S&P 500 mid-caps are covered. A 402 is therefore a plan limit, never "no data": it is raised at once and not retried.
The probe asks AAPL and CHWY (`<endpoint>@broad` rows) so the table shows it.

### Finnhub

Host `https://finnhub.io/api/v1`; key `ALGOTRADE_FINNHUB_API_KEY` in an `X-Finnhub-Token` header.
60 calls a minute (`[finnhub] min_interval_s = 1.0`).

| Endpoint | Free plan 2026-10-16 | Answer |
|---|---|---|
| `stock/recommendation?symbol=` | ALLOWED | one record a month, newest first: `period`, `strongBuy`, `buy`, `hold`, `sell`, `strongSell` |
| `stock/recommendation` for CHWY | ALLOWED | the same shape (coverage is not symbol-gated like FMP's) |
| `stock/price-target?symbol=` | DENIED: 403 `You don't have access to this resource` | premium |

### Yahoo Finance (unofficial; owner-only licence `yahoo`, ADR 0080)

No key, no published API terms, and Yahoo's terms forbid scraping, so everything from it is
personal use of the owner only (licence tag `yahoo`: never served to another viewer, never
redistributed). Read through the `yfinance` package's cookie and crumb session
(`vendors/yahoo/client.py`, imported lazily; caches under `[yahoo] cache_dir`, `var/cache/yahoo`),
ONE request a name: `quoteSummary/<SYM>?modules=financialData,earningsTrend,recommendationTrend,calendarEvents,upgradeDowngradeHistory`
gives the target mean / median / high / low, the `0y` and `+1y` consensus EPS and revenue with their
`endDate` and currency, the current recommendation counts, and (item status only, ADR 0080 amendment 2026-10-23c) the next report date and the newest analyst action date. Spike 2026-10-22: 30 requests
(10 at 0.5 s, 20 unpaced) all 200; an unknown symbol 404 after three requests (the crumb dance, which
bypasses the limiter, so `[yahoo] min_interval_s = 1.0`); an ETF 404 `No fundamentals data`. Community
reports say Yahoo answers 429 per IP under heavy use, so the step is capped (`[yahoo] per_night = 60`),
fail-soft and stops after three failures in a row. Not USD: no estimate rows, and no targets when
`financialCurrency` is not USD, until the forward formulas handle currency. It asks only the names
FMP's plan refuses (the "Financial Modeling Prep" section above: 402 is held 90 days). The estimates, targets
and revisions groups read one vendor per name, FMP first, and ratings Finnhub first (`analyst_status.choose_vendor`, `*_source` column,
`@v2`, licence `yahoo`, owner only: ADR 0080).

### What is stored and when

`analyst/vendor_access` (the by-hand probe) and `analyst/estimate_snapshots` (the nightly optional
`analyst-snapshot` step). The snapshot asks FMP for three calls a name (price-target consensus, grades
consensus, annual estimates) as far as `[fmp] daily_budget` allows, due names first (never fetched, then
the stalest past `[fmp] refresh_days`), and Finnhub for one call a name (`[finnhub] per_night`, due on its
own `[finnhub] refresh_days`); a name FMP refuses (402) is `NOT_COVERED` and waits `[fmp] refused_hold_days` (90 days; due names largest market cap first). Each
attempt of a vendor for a name also stores a `kind = "coverage"` row (`period = "current"`, `status`
OK / EMPTY / NOT_COVERED / FAILED), so a refused name is told from one not yet fetched or one whose call
failed from the store alone. With neither key set the nightly step is skipped with a WARN, not failed. The step runs after the
screens and stops calling after `[fmp] run_budget_s` (1500 s; the names left are `OVER_BUDGET` and the
next night continues). A name's cadence is dated by the run's session, from any of its FMP calls. Names: S&P 500 members plus the event-study
scope list. Rows are appended per session (`ts` = fetch instant, `knowledge_ts` = publish instant),
licence `personal` (Yahoo's `yahoo`). History starts at the first fetch: no vendor serves a point-in-time
history, so none is backdated (ADR 0068). The same step then asks Yahoo (one call a name, `source = "yahoo"`,
`[yahoo] per_night` names a night, due every `[yahoo] refresh_days`, largest cap first, own `[yahoo] run_budget_s`)
for the names FMP refuses; a 404 is `NOT_COVERED` and waits four refresh windows; its calls are not counted
in FMP's budget (ADR 0080).

## FINRA short interest and daily short-sale volume (implemented, EB D9)

Anonymous Query API, `https://api.finra.org/data/group/otcMarket/name/<dataset>` (`[finra]` in
`config/site/sources.toml`, 1,200 sync requests a minute per IP documented, paced at 0.5 s). A GET
ignores filters, so a filtered read is a POST with `compareFilters` (the source names the filter in
the URL, the registry's `query_transport` sends it); pages are 5,000 rows, `offset` stops at
500,000. No credential is used; if FINRA ever requires one, it is a free Public credential at
developer.finra.org (an owner action: the secret expires yearly).

| Dataset | Partition | History | Table |
|---|---|---|---|
| `consolidatedShortInterest` | `settlementDate` (the 15th and the last business day) | 2017-12-29 onward (211 dates checked 2026-10-17) | `events/short_interest` |
| `regShoDaily` | `tradeReportDate` (one row per symbol and facility: NCTRF, NQTRF, NYTRF, ADF; we sum them) | a rolling one year | `events/short_volume` |

**`known_from`** (`tasks/shorting/schedule.py`): short interest is published on the 7th business
day after settlement (schedule page: 2026-09-30 -> 2026-10-09, 2026-10-15 -> 2026-10-26); the time
of day is not stated, so a row is known from the session after the publication date. Daily
volume is posted by 18:00 ET and sometimes re-posted, so it is known from the session after the
trade date. FINRA keeps only the latest revision of a settlement date, so a stored date is never
refetched (the first-seen value is the point-in-time one; `--force` overrides). Names are the
reference snapshot's (`SymbolResolver`); unknown tickers are dropped and counted.

**Terms, and why the tables are `no_ml`.** The API terms (finra-api-terms-service, 2026-03-19) and
the equity-data terms (specific-terms-equity-data, 2022-12-20) carry no machine-learning clause
and allow non-commercial personal or professional use with FINRA named as the source. The finra.org
website terms (2023-11-09, which govern the `cdn.finra.org` files) bar use "in conjunction with any
machine learning, neural network, deep learning, predictive analytics or other artificial
intelligence" and building a database from the site. We read the API only (so the daily volume
before the API's rolling year is not backfilled), and mark both tables `no_ml = true` in
`architecture/tables.toml` as a precaution: rule screens may read them, but no learned scorer may
(`services/evaluation/training/no_ml.py`, which `training_frame` runs; the rows are never passed
to the text model either). `tests/architecture/data/test_no_ml_tables.py` keeps the flags and the code
one set. Quality: the volume covers off-exchange prints only (a venue-biased proxy of shorting, not
short interest); days to cover uses FINRA's own average daily volume.

## Company and fund descriptions (implemented, ADR 0034)

One table, `instruments/description` (columns in [layers.md](layers.md)), written by the
`descriptions` task (`algotrade-ingest descriptions`). Checked live on 2026-10-04 and 2026-10-05.

**Stocks and ADRs: Massive ticker overview.** `GET https://api.massive.com/v3/reference/tickers/{ticker}`,
same key, header and `massive` limiter as the bars (`sources/vendors/massive/overview.py`).

| Ticker | Result on the free tier |
|---|---|
| AAPL, KO, PLTR, TSM | 200 with `description` (470 to 790 characters), `homepage_url`, `total_employees`, `list_date`, `market_cap`, `sic_description` (US issuers) |
| SPY, QQQ, XLK, ARKK, JEPI, BITO | 200 with identity fields only (name, FIGI, CIK, `list_date`): **no description for ETFs** |
| ZZZZ (unknown) | 404, read as "nothing there" |

We store `description`, `homepage_url` and `total_employees`; a response took 0.2 to 0.5 s.
At 5 requests a minute 5.7k stocks and ADRs take about 20 hours, so the nightly step asks for at
most `[massive] descriptions_per_night` (100, about 21 minutes, after bars and screens) in this
order: `[chains] priority_symbols`, S&P 500 members by liquidity, names with a liquidity class,
the rest. A ticker is asked again after `descriptions_refresh_days` (365, on a slot day by key).
Stocks Massive has no text for (and 404s) are stored as markers and asked again after 30 days
(new IPOs), not every night. Every ingest command runs under the one ingest lock, so a hand
run keeps the scheduled nightly (it exits busy; a later start catches up) and the API's
on-demand screens waiting for its whole length, and the nightly step itself holds the lock
about 21 minutes longer: keep hand runs to about 300 stocks (about an hour).

**ETFs: SEC prospectus investment objective.** Two official files, with the same contact
`User-Agent`, `sec` limiter and `[sec_edgar]` section as the other SEC sources
(`sources/vendors/sec/fund_objectives.py`):

| File | Used for |
|---|---|
| `https://www.sec.gov/files/company_tickers_mf.json` (1.2 MB) | fund ticker to series id (`S000...`) and class id |
| `https://www.sec.gov/files/investment/data/other/investment-company-series-class-information/investment-company-series-class-<year>.csv` (8 MB, yearly, `SecFundSeries`) | every registered series and share class with series / class names, class ticker and trust CIK: the ETFs the map above misses are matched by ticker or by name (`tasks/profile/fund_series.py`, ADR 0034) |
| `https://www.sec.gov/files/dera/data/mutual-fund-prospectus-risk/return-summary-data-sets/<year>q<n>_rr1.zip` (~80 MB, 640k facts) | `txt.tsv` tag `ObjectivePrimaryTextBlock` per series, `sub.tsv` for the filing date and form |

A fund is in a quarter's file only if it filed a prospectus then, so the task reads the last
`[sec_edgar] fund_quarters` (6) completed quarters, once each (a quarter is published about ten
days after it ends; until then the file answers 404 and is tried again the next night), keeps
the latest filing per series and stores it for every ETF with that ticker. Measured on the
local universe (5,764 ETFs, 2026-10-05): 5 published quarters give **4,267 ETFs (74%)** in about
90 seconds; 11 quarters give 4,382 (76%). The rest are not in the SEC fund map or file no such
exhibit: commodity and currency trusts (GLD, SLV, USO), unit trusts (SPY, DIA, MDY), ETNs.
Text is cleaned (`&amp;`, spaces before punctuation, `long -term`, `?Fund?`); some apostrophes
are lost in the SEC's XBRL ("The Funds investment objective"). The objective is one or two
sentences ("... seeks to track the performance of ..."), not marketing copy. Considered and not
used: issuer fund pages (a different layout and terms per issuer), Massive's paid ETF add-on,
Wikipedia (licence and coverage).

**Backfill (owner action):** `algotrade-ingest descriptions --only funds` (ETFs, one run, about
2 minutes, ~0.5 GB of zips kept 7 days as raw), then `algotrade-ingest descriptions --limit 300`
repeatedly (300 stocks take about an hour, the S&P 500 is the first ~500; each run holds the
ingest lock). The nightly then continues at 100 a night. `--symbols AAPL,KO` describes named
stocks now (never capped); `--force` asks again and, with `--only funds`, replaces ETF text
that reads differently from the cleaned text, whatever its filing date (the repair for text
stored by an older cleaning).

## Nasdaq earnings calendar (implemented, phase 1.3)

`https://api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD`: free, no key, unofficial
(browser user agent required). One request per date returns every company reporting that day
with timing (pre-market / after hours / not supplied), the EPS forecast and number of
estimates; past dates add the reported EPS and surprise. `algotrade-ingest earnings` stores a
60-day forward window nightly in `events/earnings`, plus the last 7 days (`lookback_days`: those
reports now carry the reported EPS and surprise, and `last_earnings_date` stays current), in the
partition of the run's session, so date changes stay point-in-time; `--start` in the past
backfills. About 2 minutes a night
(requests spaced by `[nasdaq_earnings] min_interval_s`, 0.5 s).

## U.S. Treasury par yield curve (implemented, phase 2b.1)

`https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/<year>/all?type=daily_treasury_yield_curve&field_tdr_date_value=<year>&page&_format=csv`:
official, free, no key (checked 2026-10-03: 200 OK, ~20 KB per year, the current year up to
the latest business day; a year with nothing published returns an empty body). One row per
date the bond market was open, newest first: `Date` (MM/DD/YYYY) then constant-maturity par
yields in percent: `1 Mo`, `1.5 Month` (from Feb 2025), `2 Mo` (from Oct 2018), `3 Mo`,
`4 Mo` (from Oct 2022), `6 Mo`, `1 Yr`, `2 Yr`, `3 Yr`, `5 Yr`, `7 Yr`, `10 Yr`, `20 Yr`,
`30 Yr`. Missing cells (tenors not yet published) are left out, not stored as gaps.
`sources/vendors/treasury/par_yields.py` turns each cell into a `rates/treasury` row (tenor,
days, par yield and continuous rate as decimals; conventions in ADR 0021).
`algotrade-ingest rates --from 2024-01-01 --to <date>` backfills with one request per year;
nightly re-checks the last `[treasury] lookback_days` (10) and writes only curve dates not
yet stored. Paced by `[treasury] min_interval_s` (1 s; no published limit). The curve is
published after the close, and the bond market keeps its own holidays (Columbus Day,
Veterans Day), so a session can lack its own curve: `data.rates.curve` uses the latest one.

## FRED and ALFRED (implemented adapter, ADR 0048)

`https://api.stlouisfed.org/fred/series/observations` (St. Louis Fed; free, **key required**:
`ALGOTRADE_FRED_API_KEY`, from a free account at fredaccount.stlouisfed.org). For a revised series we ask for the
full real-time period (`realtime_start=1776-07-04`, `realtime_end=9999-12-31`,
`file_type=json`), so ALFRED returns **one row per observation and per value it has had**:
`realtime_start` is the day that value became known, our `vintage_date`. FRED writes a missing
observation as `"."`; it is stored as a null value. One request returns up to 100,000 rows
(`limit` / `offset`; the adapter pages until `count`); a revised monthly or quarterly series
is a few thousand rows, a daily market series (`DGS10`, `T10Y3M`) one row per day.
`sources/vendors/fred/observations.py` returns the one normalised series shape
(`sources/framework/series.py`: `series`, `obs_date`, `vintage_date`, `value`, `code`).

- **The 2,000-vintage cap.** FRED refuses a real-time period holding more than 2,000 vintage
  dates (HTTP 400 `exceeds the maximum number of vintage dates`), which any daily series does
  over the full period. The unrevised daily market series (`T10Y3M`, `T10Y2Y`, `BAMLH0A0HYM2`,
  `BAMLC0A0CM`, `BAA10Y`, `DFII10`, `RRPONTSYD`, `DCOILWTICO`, and the index levels `SPX`
  (`SP500`), `COMP`, `VIX`, `VIX3M`) are `pit = "lag"`: one plain request for the current values
  (no real-time period), the vintage dated by the registry's release lag. A revised (`alfred`)
  series that is refused anyway is split: the adapter halves the real-time period until FRED
  accepts each window, unites the windows' rows (deduplicated on `date` and `realtime_start`,
  a span cut at a window edge rejoined) and saves them as one document.
- **The key is a query parameter** (FRED has no header form): the registry's transport appends
  `api_key` to every URL (`SourceSpec.query_param`), so the URL the adapter builds, the retry
  loop's messages and the raw-store path (keyed by series, not URL) never hold it.
- **Pacing:** `[fred] min_interval_s = 0.5` (FRED allows 120 requests a minute);
  `[fred] base_url` is the API root. An unknown series id answers 400 `series does not exist`
  and reads as "nothing there"; any other 400 (a bad key) is an error.
- **Cadence:** nightly, with the `macro` task (`tasks/macro/series.py`): FRED series change at
  their release dates (daily to monthly; claims weekly), and a refetch returns the whole history
  so a new vintage of an old observation is picked up; without `ALGOTRADE_FRED_API_KEY` the
  task skips the FRED series, logs why and counts them in the run record.
- **Terms:** FRED's own series are free to use, key and attribution; **licence `open`**. Series
  FRED republishes from third parties carry their own terms: the ICE BofA credit spreads
  (`BAML*`) are **licence `personal`** (FRED limits their history and forbids redistribution),
  the same word ADR 0028 uses for IBKR.
- **Release dates** (`sources/vendors/fred/releases.py`, `fred_release_dates`, ADR 0050): the
  same key and limiter. `release/dates?release_id=N&include_release_dates_with_no_data=true`
  lists a release's past dates and the scheduled future ones (CPI, id 10: 2026-10-14,
  2026-11-10, 2026-12-10 as of 2026-10-06); an unknown release id answers 200 with an empty
  list. Recorded: `tests/fixtures/sources/fred/release_dates_10_cpi.json`. The adapter only
  fetches and normalises (`release_id`, `release_date`); the calendar task comes later.

## Published series files (implemented adapter, ADR 0048)

Series with no FRED or ALFRED feed are read from the publisher's own file by one data-driven
adapter (`sources/vendors/published/csv_series.py`): the registry entry
(`config/site/macro.toml`) names the `url`, the `parser`, the `date_column` and the
`value_column`, so one more CSV is a config entry, not code. A published file has no vintages:
`vintage_date` is null and the registry's release lag (the `lagged` rule) is applied downstream.
Paced by `[published] min_interval_s` (1 s); one request per file, refetched by the series'
`cadence`.

| File | Format | Used as | Terms |
|---|---|---|---|
| Fed Excess Bond Premium, `ebp_csv.csv` (Federal Reserve Board) | `csv`: `date,gz_spread,ebp,est_prob`, monthly, `value_column = "ebp"` | credit risk premium | public Fed Notes data: `open` |
| OFR Financial Stress Index (financialresearch.gov) | `csv`: `Date,OFR FSI,Credit,Equity valuation,...`, daily | market stress | OFR public data: `open` |
| Stooq daily history (`stooq.com/q/d/l/?s=<symbol>&i=d`) | `csv`: `Date,Open,High,Low,Close,Volume`, `value_column = "Close"` | not used: it now answers a JavaScript browser-verification page (HTML), so `SPX` comes from FRED `SP500` | free for personal use, no redistribution: **`personal`** |
| Barclays Shiller CAPE, `cape.csv` (`indices.cib.barclays/file.app?action=shared&path=shiller/cape.csv`) | `cape_csv`: `Date` (`dd/mm/yyyy` month-ends) + 26 country columns, 1981-12-, `0` and `#VALUE!` = no value | country CAPE, `MACRO:CAPE_<COUNTRY>` (EB D7) | terms not retrievable (decision log 2026-10-17): **`personal`**, one pull per 28 days, never redistributed |
| Kenneth French data library, 7 daily US zips (`mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/`: 3 and 5 factors, momentum, short- and long-term reversal, 12 and 49 industries) | `french_zip`: a zip of one CSV (CRLF, a preamble, then sections that start at a header line with an empty first cell, `YYYYMMDD` dates, percent returns), `section` 1 (value weighted) or 2 (equal weighted, the industry files), `-99.99` / `-999` = no value; declared as `[[file]]` blocks in `config/site/series/french.toml`, point in time as the CAPE file with a 70-day lag, `cadence = "monthly"`, one request per zip; fixtures `french_*.zip` are trimmed real files (vintage `202609 CRSP`) | factors and industry returns, `MACRO:FF3_*`, `FF5_*`, `FF_MOM`, `FF_ST_REV`, `FF_LT_REV`, `IND12_*`, `IND12EW_*`, `IND49_*`, `IND49EW_*` (ADR 0089) | no terms of use stated; files carry only "Copyright <year> Eugene F. Fama and Kenneth R. French", built from CRSP: **`personal`** pending the owner, one pull per 28 days, never redistributed, cite Fama and French |
| Shiller `ie_data.xls` (Yale) | `shiller_xls`: a legacy `.xls` workbook | CAPE, long-run earnings | academic data, credit the author: `open` |

**Country CAPE point in time:** the file has no vintages and is re-estimated. A month first
seen is known from month end + 45 days (`release_lag_days`; Barclays posts within about two
weeks, so this errs late); a month whose value changes on a later pull is a new `lagged`
vintage dated that run's session, never before the fetch. The 26 series share one request per
run (the adapter reads a URL once) and `refetch_days = 28` keeps it to one pull a month.
`tests/fixtures/sources/published/cape.csv` is hand-built in the file's format, not vendor
data.

The fixtures in `tests/helpers/payloads/` are written from these documented formats, not
recorded: CI never calls the network. **Follow-up:** `shiller_xls` raises
`NotImplementedError` because reading `.xls` needs `xlrd`, which is not a dependency
(`openpyxl` reads only `.xlsx`); adding it is its own PR. Stooq's download now sits behind a
JavaScript challenge: the `published` adapter raises on a body that is not the expected table
(HTML, empty, missing columns), quoting its first 80 characters, so the macro step records a
`FETCH_ERROR` for that series only (ADR 0048). FRED's `SP500` has only 10 years of daily
history: a long daily SPX series (before 2016) needs another source, and Shiller's monthly file
(the `xlrd` follow-up above) covers the scorecard's older episodes at monthly resolution.

## ETF holdings (implemented, ADR 0035)

One adapter per issuer behind `HoldingsSource` (`framework/base.py`); the `etf-holdings` task
reads a fund from the first adapter that lists it. Probed 2026-10-05 with the project
User-Agent (SEC: the contact from `ALGOTRADE_SEC_CONTACT`), a handful of requests each, one a
second or slower.

| Issuer | What we read | Coverage | Lag |
|---|---|---|---|
| State Street (SPDR), `[ssga]` | The public fund finder (`/bin/v1/ssmp/fund/fundfinder?country=us&language=en&role=intermediary&product=etfs&ui=fund-finder`, 0.85 MB) lists each fund's `Holdings-daily` workbook path; one `.xlsx` per fund (20 to 190 KB). Equity funds: Name, Ticker, Identifier (CUSIP), SEDOL, Weight, Sector, Shares Held, Local Currency; bond funds: no ticker, ISIN, Par Value | 181 of the 183 US SPDR ETFs: SPY, XL*, DIA, MDY, SPYG... (not GLD, GLDM) | 1 day |
| iShares, `[ishares]` | The product screener JSON (`/us/product-screener/product-screener-v3.1.jsn?...`, 1.9 MB) maps 526 tickers to fund pages; each page offers `<page>/latest-holdings.csv` (a schema.org DataDownload; 0.1 to 4 MB). Funds that overlay futures (IJH, IJR) publish `Market Weight` and `Notional Weight` instead of `Weight (%)`: the adapter reads `Market Weight` (it adds up to 100%; the futures line has none and is dropped). Weights have two decimals, so the adapter uses each line's share of the market values when they agree; foreign lines print local tickers (Roche as `ROP`) | 526 listed funds; metal trusts (SLV) answer HTTP 400 | 1 day |
| ProShares, `[proshares]` | `accounts.profunds.com/etfdata/psdlyhld.csv` (1.8 MB, linked from `proshares.com/resources/data-downloads`; preamble, then `Fund Ticker, Fund Name, Security Ticker, Security Sedol, Security Description, Coupon, Maturity Date, Shares/Contracts, Exposure Value (Notional + G/L), Market Value`): 173 funds, 20k lines, `AS OF` date in the second row. No weights: share of gross exposure (ADR 0035). Futures and swaps carry no ticker; a line with a ticker is an equity or ETF | UVXY, SVXY, VIXY and the other ProShares funds N-PORT lags or misses | 1 day |
| SEC N-PORT, `[sec_edgar]` | `files/company_tickers_mf.json` (ticker to trust CIK and series), `data.sec.gov/submissions/CIK<cik>.json` (the trust's N-PORT-P list), the filing's `-index-headers.html` (names its series; the list does not), then `primary_doc.xml` (0.1 to 4 MB: name, CUSIP / ISIN, `pctVal` per line; no tickers) | Every registered fund: Vanguard, Invesco QQQ, Schwab, ARK... Not unit trusts (SPY, DIA) or commodity / crypto trusts | 60 to 150 days, quarterly |

Coverage of the 5,730 active ETFs of the 2026-10-02 universe (listed by an adapter's directory):
State Street 181 (3.2%), iShares 480 more (8.4%), so **661 funds (11.5%) have a daily file**;
SEC N-PORT lists 3,949 of the rest. `fallback_scope = "optionable"` reads the 480 of them that are
optionable (**1,141 funds, 19.9%**, and **630 of the 767 optionable ETFs, 82%**); the default,
`"liquid"`, adds the funds with a 20-session dollar volume of at least `fallback_min_adv_usd`
($5M: up to ~940 more non-optionable ETFs, measured 2026-10-05). `fallback_scope = "all"` reaches 4,610 funds (80.5%) at the
cost of a long first pass. Not covered by anything: gold and silver trusts outside iShares
(GLD, USO), the VIX ETPs (UVXY, VXX, SVXY, VIXY) and crypto trusts, which hold no securities
lines. A real sample of 53 funds on 2026-10-05 (SPY, QQQ, VOO, VTI, 6 SPDR and iShares funds, 33
optionable N-PORT funds picked at random or by name): every daily-file fund read; N-PORT found
a filing for 32 of 33 (the one miss, NVYY, has no N-PORT filing in its trust's list); as-of dates are 2026-10-01/02 for
daily files and 2026-05-31 to 2026-07-31 for N-PORT (funds with other fiscal years report on
other months). The first N-PORT fund of a large trust costs a few hundred small header
requests (ProShares, Tidal, GraniteShares: 270 to 630 N-PORT filings in the list, about two
minutes), the rest of the trust is free for that run.

Not used, with the reason:

- **Vanguard** (`investor.vanguard.com/.../portfolio-holding/stock`): a single-page app, the API
  path answers the HTML shell. N-PORT covers the funds.
- **Invesco** (`dng-api.invesco.com/.../holdings/fund?idType=ticker`): HTTP 406 for our
  User-Agent. We do not present a browser identity to get past it. N-PORT covers QQQ.
- **ARK** (`assets.ark-funds.com/.../ARK_INNOVATION_ETF_ARKK_HOLDINGS.csv`): a daily CSV, but its
  robots.txt disallows every crawler. N-PORT covers ARKK.
- **Massive / Nasdaq** free tiers: no ETF holdings endpoint.

A sources.toml from before the `[ssga]` section (it had `[spy_holdings]`) keeps working: the sources use the defaults, enabled and a 1 s pace.

State Street's and iShares' robots.txt files do not disallow these paths, and the owner accepted
their terms of use for these public files (2026-10-05). ProShares' host (`accounts.profunds.com`)
has no robots.txt (404) and `proshares.com/robots.txt` does not disallow `/resources`; the file
is linked from ProShares' own data-downloads page, whose terms say the content is for
information, education and non-commercial purposes: this project is personal and non-commercial.
The owner accepted ProShares' terms on that basis, for personal, non-commercial use only
(2026-10-05; ADR 0035 amendment): the data must not be redistributed or used commercially.
`enabled = false` in `[ssga]`, `[ishares]` or `[proshares]` turns an issuer off.

Linking: a holding's ticker becomes an instrument id through `SymbolResolver`, only for lines
the issuer says are U.S. listings (iShares: Location United States and asset class Equity;
State Street has no exchange or country column: an equity line with a ticker, in USD, with a
CUSIP or a CINS, the letter-first code that Linde, Accenture, Chubb and other foreign-domiciled
U.S. listings print). N-PORT prints no tickers: its lines are matched by CUSIP or CINS to the
instrument the State Street files linked beside it (`data.funds.holdings.known_cusips`, which
keeps the instrument id as stored), so SPDR funds are read first. Cash, futures, bonds and unmatched lines keep their name only.

Pacing and cost: `[ssga]`, `[ishares]` and `[proshares]` 1 s between requests, SEC 0.2 s; raw files are kept
14 days (SEC 7; this includes SPY's membership file, which was kept 90 days before `[ssga]`
existed: the membership lives in the tables). Each fund is read once a week on its own slot day
(`[etf_holdings] refresh_days`), N-PORT funds once per 90 days at most, funds an issuer lists
but has no file for once a window. The nightly reads at most `[etf_holdings] per_night` (200)
funds from one due list across all issuers (never read first, then the oldest read first), after
bars and chains, so the first pass takes 6 weekday nights; in steady state a daily-file fund is
read every 7 to 8 days and an N-PORT fund every ~91 days; the CLI is uncapped. A new read
replaces a fund's rows only if it passes the sanity checks (ADR 0035 decision 6); otherwise
last read's rows stay and the run is PARTIAL. A fund whose read failed or was rejected waits
before it is tried again, longer each time in a row (1 or 2 days, then double, up to 30;
N-PORT 30), funds that failed sort after healthy ones, and every issuer with funds due keeps at
least 20% of the nightly slots, so a broken issuer cannot starve the others. A collapsed
position count that three reads agree on is accepted, and `--force` accepts a read with the
checks off. An issuer whose fund list cannot be read tonight keeps its funds (they are not
handed to N-PORT) and the run is PARTIAL. `[ssga] etf_files = false` turns off only the
SPDR fund files; SPY's S&P 500 membership file follows `[ssga] enabled`. N-PORT data is
public 60 to 150 days after its period (a 90-day slot can add up to 90 more); stored rows carry
`filed` and are hidden from reads before it.
Backfill by hand: `algotrade-ingest etf-holdings [--limit N] [--symbols SPY,QQQ] [--force]`.

## SEC EDGAR company details (implemented, phase 1.7)

| Data | Endpoint | Used for |
|---|---|---|
| CIK ↔ ticker ↔ exchange | `https://www.sec.gov/files/company_tickers_exchange.json` (one request) | CIK when the reference has none |
| One company | `https://data.sec.gov/submissions/CIK##########.json` | name, SIC code + description, state of incorporation, fiscal year end, website, former names, exchanges |

Free, no key. SEC's [fair-access policy](https://www.sec.gov/os/accessing-edgar-data) requires
a `User-Agent` naming the requester with a contact email and allows at most 10 requests/second.
The email comes only from `ALGOTRADE_SEC_CONTACT` in `.env`; it is never stored, logged or
committed. Requests are spaced 0.2 s apart (`[sec_edgar] min_interval_s`, shared by the
ticker map and submissions).

`algotrade-ingest company-details [--date D] [--force] [--limit N]` (and the nightly step after
the universe build, skipped unless `[sec_edgar] enabled` and the contact are set) writes a full
`instruments/company` snapshot per session. The CIK comes from the reference (Massive, phase
1.5) or, when missing, from the SEC ticker map (`BRK-B` → `BRK.B`, `ABR-PD` → `ABR$D`).
Incremental: only CIKs never stored or past their refresh slot (once per `refresh_days`, 30,
[spread over the window](#refreshes-spread-over-the-window)) are requested, so the first run
makes ~6k requests (~25 min) and a nightly run about 1/30 of them. 404 (no filings,
common for funds) is counted as `no_submissions`, not a failure; 403 and 5xx are failures
(run PARTIAL). Checked 2026-10-02: 13,295 reference rows, 6,055 distinct CIKs from the SEC
map; most ETFs have no CIK in that map and get no company row (UNKNOWN to selections).

`sector` is a heuristic mapping of SIC code ranges to market sectors (Technology, Health Care,
Financials, …; `sources/vendors/sec/sic.py`), falling back to one sector per SIC division;
`industry` is the SEC's SIC description and `sic_division` the official division.

## SEC EDGAR company facts (implemented, phase 2b.4)

`https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`: every non-dimensional XBRL
fact a company has filed (up to ~5 MB; requested gzip-compressed, ~10x smaller). Same contact
`User-Agent`, `sec` limiter and `[sec_edgar]` section as the other SEC sources
(`sources/vendors/sec/company_facts.py`, source `sec_company_facts`). We keep five concepts in
`instruments/shares` and the statement lines below in `instruments/statements` (ADR 0067). The
document is downloaded whole either way, so neither the financial concepts nor the statement lines
cost an extra request.

| Concept | Short name | Kept per filing |
|---|---|---|
| `dei:EntityCommonStockSharesOutstanding` (cover page, as of a date just before filing) | `dei` | each value; several values for one date are classes (companyfacts drops the class labels) and are summed, `class_values` counts them |
| `us-gaap:WeightedAverageNumberOfSharesOutstandingBasic` | `weighted_basic` | the filing's current period: latest period end, then the shortest span (comparatives and year-to-date dropped) |
| `ifrs-full:WeightedAverageShares` | `ifrs_weighted` | as `weighted_basic`; read by `fundamentals@v5` for non-ADR instruments only. A count tagged in `units` instead of `shares` (royalty trusts) is read from it; `unit` keeps the one read |
| `us-gaap:Revenues`, else `RevenueFromContractWithCustomerExcludingAssessedTax`, else `SalesRevenueNet` (USD) | `revenue` | every quarter, half-year, nine-month and annual period (see below); all three tags are kept (`tag`), `financials@v3` prefers them in this order and never subtracts across tags |
| `us-gaap:NetIncomeLoss` (USD) | `net_income` | the same periods; losses are kept |
| `us-gaap:EarningsPerShareDiluted` (USD per share) | `eps_diluted` | the same periods; negative values are kept |

**Financials (flows).** Unlike the share counts they are durations, so each row keeps
`period_start` and `period_end` (a year-to-date and a quarterly fact share an end date), and
the amount is in `value` with `unit` (`usd`, `usd_per_share`). Only periodic filings count
(10-K, 10-Q, 20-F, 40-F and their amendments; proxy statements and 8-Ks are dropped) and only
spans of about 3, 6, 9 or 12 months: the year-to-date facts are how `financials@v3` derives the
fourth quarter (annual minus nine months). A period is repeated as a comparative in every
later filing, so we keep the filing that first reported it plus any later filing whose value
differs (a restatement), per tag. A point-in-time read then sees exactly what was public on each date,
at about 400 to 500 rows per company instead of several thousand (a full re-parse and an incremental store date every fact the same way). Facts in a currency other than USD
are ignored, so those issuers have no financials (null, not an error).

**Statement lines (`instruments/statements`, ADR 0067).** The same document, parsed a second time
by `statement_concepts.py` + `company_facts.parse_statements`: 16 concepts, 39 us-gaap tags, USD only,
periodic forms only. Every tag found is stored in `tag` (the first filing of a period plus later
filings that changed the value, per tag), and no tag is chosen over another here: the roll-up that
reads a concept ranks them. The list is best tag first; for alternatives of one figure it is the
preference, for `debt`, `liabilities` and `current` (parts or related figures) it only orders the
output.

| Concept | Period | us-gaap tags |
|---|---|---|
| `cost_of_revenue` | duration | `CostOfRevenue`, `CostOfGoodsAndServicesSold`, `CostOfGoodsSold` |
| `gross_profit` | duration | `GrossProfit` |
| `operating_income` | duration | `OperatingIncomeLoss` |
| `pretax_income` | duration | `IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest`, `IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments` |
| `income_tax` | duration | `IncomeTaxExpenseBenefit` |
| `interest_expense` | duration | `InterestExpense`, `InterestExpenseNonoperating`, `InterestExpenseDebt` |
| `da` | duration | `DepreciationDepletionAndAmortization`, `DepreciationAndAmortization`, `DepreciationAmortizationAndAccretionNet` |
| `ocf` | duration | `NetCashProvidedByUsedInOperatingActivities`, `NetCashProvidedByUsedInOperatingActivitiesContinuingOperations` |
| `capex` | duration | `PaymentsToAcquirePropertyPlantAndEquipment`, `PaymentsToAcquireProductiveAssets` |
| `cash` | instant | `CashAndCashEquivalentsAtCarryingValue`, `CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents` |
| `sti` | instant | `ShortTermInvestments`, `MarketableSecuritiesCurrent` |
| `debt` | instant | the parts: `LongTermDebt`, `LongTermDebtNoncurrent`, `LongTermDebtCurrent`, `DebtCurrent`, `ShortTermBorrowings`, `CommercialPaper`, `LongTermDebtAndCapitalLeaseObligations`, `LongTermDebtAndCapitalLeaseObligationsCurrent`, `LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities`, `DebtLongtermAndShorttermCombinedAmount` |
| `assets` | instant | `Assets` |
| `liabilities` | instant | `Liabilities`, `LiabilitiesAndStockholdersEquity` (stored so a roll-up can derive liabilities) |
| `equity` | instant | `StockholdersEquity`, `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest` |
| `current` | instant | `AssetsCurrent`, `LiabilitiesCurrent` |

A duration follows the flows' rule (spans of 3, 6, 9 and 12 months; cash flow lines are cumulative
from the fiscal year start, so a quarter is a difference of two rows of one tag); an instant is a
balance at `period_end` with no `period_start`, deduplicated per (tag, date). A filer that does not
tag a concept has no row for it: a roll-up reports that as null with `NOT_TAGGED`, never as 0, and
sums `debt` parts only within ONE `accn` (ADR 0067). Checked against the 1,975 company documents
in the store on 2026-10-16: every tag above exists; about 600 statement rows per company on average
(median 386, largest 1,815 of 114 sampled documents; Apple 1,726 over its full history). Banks have
no `cost_of_revenue`, `gross_profit` or `operating_income` (US Bancorp: assets, liabilities, equity,
pretax income, tax, operating cash flow and short-term borrowings only), and some issuers tag no debt
at all (Power Integrations).

Every row keeps `filed` (point in time), `period_end`, `form` and `accn`; amendments (10-K/A)
are their own rows with a later `filed`. Zero counts are dropped; a 404 (no XBRL facts, most
funds) is `NO_FACTS`, not a failure.

`algotrade-ingest shares [--date D] [--force] [--limit N]` (nightly after company details)
stores new facts in `instruments/shares` and `instruments/statements` (docs/data/layers.md), from
one fetch of each company's document; a CIK is fetched when either table is due. The CIK comes from the latest
`instruments/company` snapshot, else the reference. **Classes:** companyfacts has no
class-specific counts, so every instrument of a CIK (GOOGL and GOOG) gets the company total.
Most multi-class issuers no longer tag the cover count, so they fall back to the weighted
average; Berkshire's last facts are from 2015 (class A equivalents), so BRK.A / BRK.B are
`STALE` in `fundamentals@v5`, not wrong.

Checked live 2026-10-05 (financials, sessions up to 2026-10-02, scratch copy of the store): AAPL
TTM revenue $466.8B (four quarters to 2026-06-27, filed 2026-07-31), net income $128.9B, diluted
EPS 8.71, P/E 38.3; MSFT TTM revenue $331.8B (= its fiscal year to 2026-06-30), EPS 17.96, P/E
28.8; KO $49.3B, EPS 3.18, P/E 26.9; NVDA $303.0B, EPS 7.91, P/E 29.6, revenue growth 83%;
RIVN a loss (EPS -2.57), P/E null; SPY no facts. JPM tags quarterly revenue differently, so its
revenue is annual (`ttm_basis` ANNUAL).

Checked live 2026-10-03 (closes of 2026-10-02): AAPL 14.594B shares (dei, as of 2026-07-17)
→ $4.87T; KO 4.302B (dei, 2026-04-28) → $368.5B; GOOGL / GOOG 12.151B (weighted basic, Q2
2026) → $4.17T / $4.14T; BRK.B STALE. Four requests took ~0.3 s each.

**Backfill:** `algotrade-ingest shares` once (~6k CIKs at the 0.2 s `sec` pacing plus
download: about 30 to 40 minutes, ~1 GB of gzip raw kept 7 days, `[sec_edgar] raw_retention_days`), then
`algotrade-ingest rollups --from <first session> --to <last session> --only fundamentals@v5`.
A crashed run resumes where it stopped (same session); `--limit N` splits it into chunks. The
`instruments/statements` backlog (CIKs with share counts and no statements marker yet) is fetched
`[sec_edgar] statements_backfill_per_night` (400) a night (5,260 CIKs), so it finishes in about 14 nights
by itself, the event scope and the S&P 500 first, then optionable liquid names (ADR 0067); the roll-up that reads it waits for the last of them.

**Adding the financials to a store that already has share counts:** a CIK is refetched only
on its 30-day slot, so run `algotrade-ingest shares --force` once (same cost; only facts not
stored yet are written), then `algotrade-ingest rollups --from <first session> --to <last
session> --only financials@v3` (compute alone measured at about 3 s for a synthetic frame of 6000 companies; not yet measured end to end). A CIK
that has not been refetched yet shows `NO_FACTS` financials.
**Acceptance time** (ADR 0067 amendment 2026-10-17). The facts carry a filing DATE; SEC dates a filing
accepted until 17:30 New York time that day, after the 16:00 close. The `shares` task also reads each fetched
CIK's submissions (`sec_filings`, `https://data.sec.gov/submissions/CIK##########.json` and its older pages,
every form back to 2009: one to a few extra requests per CIK through the shared `sec` limiter) and stores each
fact's `acceptanceDateTime` as `accepted_ts` (UTC) in `instruments/shares` and `instruments/statements`.
`financials@v3`, `fundamentals@v5`, `growth_history@v2`, `income_statement@v2`, `cash_flow@v2` and `balance_sheet@v2` count a fact from the first session whose close is after it.
Backfill (owner, from the main checkout, once): `ACCEPTANCE_VERSION_DATE` (`company_facts.py`) counts every
CIK fetched before it as backlog, refetched under the nightly cap (`backfill_per_night`, 400), no command; to do
it at once run `algotrade-ingest run shares --force` (refetches every CIK, outside the cap; only the facts
without a time that now have one are written, under their old keys), then
`algotrade-ingest rollups --from <first session> --to <last session> --only financials@v3,fundamentals@v5,growth_history@v2,income_statement@v2,cash_flow@v2,balance_sheet@v2`
and, once those are complete, `algotrade-ingest retire-features --group financials@v2 --dry-run` (then without
`--dry-run`), the same for `fundamentals@v3`, `growth_history@v1`, `income_statement@v1`, `cash_flow@v1`, `balance_sheet@v1`. Facts never refetched keep a null time and count from the
session after `filed` (never the old rule).
A change to the tag lists bumps `STATEMENT_TAGS_VERSION_DATE` (`statement_concepts.py`): the `shares` task counts a
statements marker older than it as backlog and refetches it under the nightly cap, no `--force`.

### Refreshes spread over the window

Incremental SEC tasks (`company-details`, `shares`) refetch a CIK once per refresh window
(`[sec_edgar] refresh_days`, `facts_refresh_days`; 30 days), on the CIK's own slot day
(`crc32(CIK) % window`; `tasks/framework/refresh.py`). After a one-night backfill the CIKs
come due spread evenly over the next 30 nights (~200 a night) instead of all on night 30; a
slot day without a run is picked up by the next run. New CIKs always come first, then the
stalest, so `--limit` works through a backlog oldest first; `--force` refetches all. The `shares` task's statements backlog (CIKs new to a table) is ordered by priority instead of CIK (ADR 0067).

## IBKR

### Live verification through IB Gateway (implemented, read-only)

[ADR 0026](../adr/0026-live-verification-ibkr.md). The nightly `verify` task compares a
session's stored values with IBKR's, through a local **IB Gateway** and `ib_async` (the
maintained fork of `ib_insync`). **Read-only by construction**, three layers:

1. `sources/vendors/ibkr/gateway.py` (`IbkrMarketData`) is the only module that imports
   `ib_async`; it exposes market data only and wraps the `IB` object in a guard that raises
   `ReadOnlyViolationError` for anything but the market-data calls it names. It never calls
   `IB.connect` (which syncs positions and account updates even with `readonly=True`): it
   performs only the API handshake.
2. `tests/libs/sources/vendors/ibkr/test_read_only_guard.py` fails on any order or account API reference
   (`placeOrder`, `cancelOrder`, `reqPositions`, `accountValues`, ...) in `src/` or `apps/`;
   an import-linter contract keeps `ib_async` imports in the facade.
3. The gateway's own **Read-Only API** setting (owner setup: README, "Live verification").

| Request (`ctx.sources["ibkr"]`, key) | IB call | Pacing |
|---|---|---|
| `bars/<SYM>`: ~260 daily TRADES bars (split-adjusted by IB) | `reqHistoricalData` | `ibkr` + `ibkr_historical` |
| `iv/<SYM>`: the underlying's 30-day implied vol, daily | `reqHistoricalData` (`OPTION_IMPLIED_VOLATILITY`) | `ibkr` + `ibkr_historical` |
| `div/<SYM>`: IB dividends (past / next 12 months) + close | `reqMktData` tick 456, streamed up to `stream_wait_s`, then `cancelMktData` | `ibkr` |
| `option_params/<SYM>`: listed expirations and strikes | `reqSecDefOptParams` | `ibkr` |
| `option/<SYM>/<expiry>/<C|P>/<strike>`: a snapshot quote | `qualifyContracts` + `reqTickers` | `ibkr` |
| `futures/<ROOT>/<EXCHANGE>/<CLASS>/<N>`: the N nearest unexpired contracts of a futures root and their quotes (the nightly `futures-curves` task, table `rates/futures_curve`; `[ibkr] futures_roots`, `futures_front`) | `reqContractDetails` (a contract lookup) + `reqMktData` tick 588 streamed, then `cancelMktData` | `ibkr` |

- **Futures curves** (EB D11): a row's `price` depends on the read clock against the contract's
  OWN next session open (`next_open`, from `ContractDetails.tradingHours`; IB rolls its `close`
  tick then, and it differs: CME 18:00 New York, CBOT grains ZC/ZS/ZW 20:00, ICE sugar SB the next
  morning (no overnight session), a holiday Monday from the Sunday evening), one `price_kind` per
  root and session. (a) Before `next_open`: `last`, the session's own last trade, `price_kind =
  last` (IB's `close` is still the day before's settle). (b) From it until 12:00 New York on the
  next weekday (`SETTLE_BOUND`, before the earliest next settlement: sugar about 12:55, gold
  13:30, crude 14:30, the Treasury futures about 15:00): `close` is exactly the session's exchange
  settle, `price_kind = settle`; `last` is the next trade date's trading and ignored. (c) Later:
  nothing is stored, every root `NO_DATA` with the reason (a catch-up too late). A root whose
  `tradingHours` are missing or unparsable (or whose contracts disagree) is `NO_DATA` too: fail
  closed. `contract_month` is the delivery month (`ContractDetails.contractMonth`; CLZ6 stops
  trading in November but is `2026-12`). Roots whose exchange the account has no market data for
  come back with no price and are a `NO_DATA` item (WARN `futures_roots_served`), never a
  failure. History accrues from the first night; IB's expired-contract history (`includeExpired`,
  about 2 years, paced as historical requests) is not used, a backfill would be a separate task.
- **Pacing** (`[ibkr]`): every message waits `min_interval_s = 0.02` (IB allows 50
  messages/s); every historical request also waits `historical_min_interval_s = 10` (60 per
  10 minutes, never two identical requests within 10 s). Two shared limiter keys, `ibkr` and
  `ibkr_historical`, across threads and processes. About 7 minutes for ~22 names.
- **Market data type** `market_data_type`: 3 delayed (free, the default) or 1 live (needs a
  market data subscription). Historical bars do not depend on it.
- **Session lifecycle**: a `SessionSource` (`sources/framework/base.py`) built unconnected by
  the registry; `probe` checks the port (no API), `opened(source)` connects for the task and
  always disconnects. Gateway down: the nightly step is SKIPPED with
  "IB Gateway not reachable on host:port", never FAILED.
- **Raw**: every answer is saved as JSON under `raw/source=ibkr/dataset=market_data/`,
  kept `raw_retention_days = 30`.
- **Config**: `config/site/sources.toml [ibkr]` (`enabled = false` until the owner sets it
  up), host / port / client id from `ALGOTRADE_IBKR_HOST` / `_PORT` / `_CLIENT_ID`; what is
  verified and the tolerances in `config/site/verification.toml` (configuration.md).

### Enrichment: contract ids and IV history (implemented, read-only)

[ADR 0028](../adr/0028-ibkr-enrichment-source.md). IBKR enriches our own data; nothing it
gives replaces a free source, and what derives from it carries `licence = personal`
(personal-use market data). Same facade, same allowlisted calls (no new IB call was needed):

| Request (key) | IB call | Pacing | Table |
|---|---|---|---|
| `contracts__<SYM>+<SYM>...`: conid, primary exchange, security type, currency | `qualifyContracts` (one call per `contracts_batch` = 25) | `ibkr` (one slot per contract) | `instruments/ibkr_contracts` (task `ibkr-contracts`) |
| `volhist__<SYM>__<CONID>__<from>`: IB's daily 30-day implied vol from a date to the session (no HV: `hv30_ibkr` comes from the nightly snapshot) | `reqHistoricalData` x 1 (`OPTION_IMPLIED_VOLATILITY`) | `ibkr` + `ibkr_historical` | `volatility/ibkr_iv30`, `source_kind = history` (task `ibkr-iv --from/--to`) |
| `vols__<SYM>:<CONID>+...`: the IV and HV now | `reqMktData` generic ticks 106 + 104, `iv_batch` = 50 streams together, then `cancelMktData` | `ibkr` | `volatility/ibkr_iv30`, `source_kind = snapshot` (nightly `ibkr-iv`) |
| `quotes__<SYM>__<expiry>__<strike>+...`: the calls and puts of an expiry at those strikes now (bid, ask, last, close, volume, IB's model IV and delta) | `qualifyContracts` (once per contract per session) + `reqMktData` streams (bid and ask, or `stream_wait_s`), then `cancelMktData` | `ibkr` (one slot per contract) | `live/option_quotes` (the API's `/chains/{id}/live`, ADR 0028) |

- **Contracts**: every instrument of the option-chain coverage; new and renamed names the
  same night, the rest once per `contracts_refresh_days = 30` on a slot day by key (like the
  SEC refreshes); a name IB does not know is `NOT_FOUND` (asked again next run). Full snapshot
  per run. About 4.2k contracts in ~170 batches: a few minutes the first time.
- **Pacing, measured 2026-10-03** (paper login, delayed data type 3): a two-year IV or HV
  request answers in under a second; the wait is the limiter. IB's rules: no identical
  request within 15 s, no 6+ for one contract and tick type within 2 s, at most 60 per 10
  minutes (IBKR documents that rule only for bars of 30 s or less; daily bars are "soft"
  throttled, at most 50 open). We keep `historical_min_interval_s = 10` (a setting, `[ibkr]`)
  for every historical request, so a backfill costs **1 request (IV only) x 10 s per
  underlying: ~12 h for ~4.2k names**, the most liquid first (option tier A / B on either
  side or liquidity class HIGH / MEDIUM, then by 20-session dollar volume). It is resumable
  per underlying (an underlying whose history an earlier finished run fetched from the same
  start or earlier is skipped), `--limit N` caps a run, and the nightly continues it for
  `iv_backfill_per_night = 100` names (~17 min). The owner may trial
  `historical_min_interval_s = 5`, then 3, watching the `ibkr_historical` pacing stats,
  timeouts and error 162.
- **Unanswered is not empty**: `ib_async` returns an empty bar list on a timeout or an IB
  error. The facade watches IB's error events and the elapsed time of each historical
  request and raises a retryable error for a timeout, an error of that request (162 pacing
  violation, ...) or a lost connection (1100, HMDS farm down); the backfill retries a name
  3 times (30 s then 60 s back-off on the shared limiter), then records it `FETCH_ERROR`
  (pending: the next run or a resume fetches it; later runs try such names after every
  untried one) and stops after 5 such names in a row. An error a retry cannot fix (no
  permissions, no security definition) is `FETCH_ERROR` at once, without retries.
  `NO_DATA` (done for good) only when IB answered with no bars (or its own 162 "query
  returned no data"). A run that cannot connect is PARTIAL, never COMPLETE, and still
  publishes what a resumed run had staged.
- **Nightly snapshot**: tick 106 (option implied vol of the underlying) works on delayed data
  on a paper login (checked 2026-10-03: AAPL, SPY, MSFT answered within 1 s; HV can lag, so a
  batch waits up to `stream_wait_s` for both). ~4.2k names in batches of 50: a few minutes.
  The snapshot is written to the session; a later history backfill of that session replaces
  it (runs merge per instrument, latest wins), keeping the stored HV (history rows have no
  HV of their own; a second backfill of a session keeps it too).
- **Features**: `ibkr_iv@v1` (IV30 / HV30 and the 252-session rank, percentile and status on
  IB's IV, the `iv_history@v2` rules); `iv_rank` / `iv_percentile` prefer it and fall back to
  ours, `iv_rank_source` says which (`config/site/features/options/volatility.toml`).
- **Gateway down or `[ibkr]` disabled**: both steps are SKIPPED with a WARN; `iv_rank` falls
  back to ours, labelled `ours`.

## What IBKR gives us

**Good for:**

- **Futures**: contract definitions, roll and expiry information, and historical bars. This
  is the main reason futures can be added later without a new vendor.
- **Option chains on a focused list**: chain structure (expiries and strikes) comes back
  in one call; quotes come with IB-computed IV and Greeks.
- **Stocks and ETF bars**: a second source to cross-check the free vendor.
- **Execution later**: the `Broker` protocol in `execution/` gets an IBKR adapter, so
  paper and live trading reuse strategy and risk code unchanged.

**Limits that shape the design:**

- Historical data pacing: **no more than 60 requests per 10 minutes**, no identical
  requests within 15 s (the `verify` task paces every historical request 10 s apart) ([IB docs](https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-data-limitations/pacing-violations-for-small-bars-30-secs-or-less)).
  The IBKR adapter must have a built-in rate limiter and resumable jobs.
- Quotes are per contract, and there is a cap on simultaneous market data lines. Pulling
  ~1M option contracts every night is **not practical**; IBKR suits a curated options
  universe (for example S&P 500 + the most liquid ETFs) rather than every optionable name.
- Needs TWS or IB Gateway running locally (with periodic re-login). The adapter treats
  "gateway down" as a normal, alertable failure.
- Live data needs market data subscriptions (for example the US Securities Snapshot and
  Futures Value Bundle, about $10/mo, waived above a monthly commission threshold); OPRA
  options data is a separate, small add-on. Delayed data is free for many products.
- IB's Greeks come from IB's own model. We still compute Greeks ourselves in `quant/`, so
  the numbers stay consistent if we switch vendors; IB values are kept as a cross-check.

## Options universe coverage

With the Cboe feed the **full** optionable universe (about 4.2k underlyings) is covered
nightly. IBKR is no longer needed for option chains; it remains the plan for futures, for
cross-checks and for execution.
