# ADR 0090: Option chains through a failover of account-based sources

**Status:** proposed (2026-11-29; architect design; owner decisions listed below are open).
Amends [0014](0014-cboe-options-source.md) (Cboe is no longer the only chain source) and
touches [0012](0012-data-vendors.md) (free first, IBKR for derivatives).

## Context
Cboe's delayed feed answers 403 behind Cloudflare since 2026-11-19: no chains are stored. The
feed is undocumented and unlicensed, and a block is a vendor's decision, so we do not work around
it (no header or agent tricks, no proxy). Chains are needed nightly for ~4.2k underlyings (bid,
ask, open interest, IV and Greeks), so the replacement must be an account-based source the owner
is entitled to use, behind a seam that lets the next failure be a config change.

Considered, with the reason each was kept or dropped:
- **Schwab Market Data `/marketdata/v1/chains`**: one call per underlying with the underlying
  quote; bid / ask, Greeks, IV, open interest. Free with the owner's account. A third-party report
  gives 120 requests a minute; Schwab publishes no figure we have confirmed. Primary.
- **Massive options snapshot**: fallback 1, designed but NOT built; it needs a purchase and a
  check that the tier has bid / ask.
- **Cboe**: kept as the last member, out of the default order of preference.
- Rejected: Tradier (a call per expiry: ~40k a night), Alpaca (indicative quotes, not NBBO),
  IBKR (too slow for 4.2k; a priority-list mode is deferred).

## Decision
1. **`FailoverSource`** (`libs/sources/algotrade_sources/framework/failover.py`, responsibility
   `source-failover`) implements `Source` over ordered members and delegates to ONE active member.
   At the first fetch of a run each member gets one un-retried probe (`ProbeSource`, classified by
   `framework/access.py`); the first ALLOWED becomes active, and none allowed fails the run.
   `name` is the active member's name, so the raw path and the `source` column always name the
   member that answered. Switching happens only between passes (`advance`), never within one.
   Each member keeps its own limiter key, circuit breaker and raw path.
2. **Order by config**: `config/site/sources.toml [chains] order = ["schwab", "cboe"]`, with
   `workers` and `priority_symbols` moved from `[cboe]`. The registry builds the group under the
   name `chains` over the members that are enabled and have credentials; the task asks for
   `ctx.sources["chains"]`. While Schwab is disabled (`[schwab] enabled = false`, the default) the
   nightly runs on Cboe alone, as before.
3. **The chains task** ends a pass, and if the member was blocked in it (circuit open, or
   `SourceDeniedError`) it calls `advance()` and runs that pass's failed names on the next member
   as a new pass. Run stats record `served_by` and the failover reasons.
4. **Fail closed.** A Schwab 401 (after one token refresh) or 403, or a refused refresh token,
   raises `SourceDeniedError`; it never returns `None`, which the task would store as `NO_CHAIN`.
5. **Schwab adapter** (`vendors/schwab/`): `auth.py` turns the refresh token into a 30-minute
   access token held in memory through the registry's transport hook; credentials only from
   `ALGOTRADE_SCHWAB_APP_KEY`, `_APP_SECRET`, `_REFRESH_TOKEN`, never logged, stored or in a URL.
   `option_chains.py` normalises into the same `chains/underlying_quotes` and
   `chains/option_quotes` columns as Cboe's parse: IV from percent to decimal, epoch milliseconds
   to the New York session date, non-standard roots skipped, `iv30` null (UNKNOWN downstream,
   never 0; `iv30_cboe`, `iv_history(source="cboe")` and the `iv30_cboe` verification check read
   a null as no value). Pacing `[schwab] min_interval_s = 0.55` (~109 a minute) until the limit is
   confirmed.

## Consequences
- The 7-day refresh-token expiry means the owner re-consents every week; a lapse is a loud
  FAILED chains step, never missing data stored as "no chain".
- Rows from before and after the switch carry different `source` values and different IV models;
  nothing downstream filters by chain source.
- Follow-ups not built: an owner-run `schwab-login` command, a `make doctor` warning for a
  near-expiry token, the Massive member, a recorded Schwab payload (the committed fixture follows
  the documented schema).

## Follow-ups (not fixed here)
- The session date after midnight: Schwab's New York date is taken from the underlying's last
  trade, which an after-midnight quote could move to the next day.
- `chains/status` is stamped with the LAST member's name (`source.name` at publish), though rows
  carry the member that answered each; `served_by` in the run stats is the full record.
- The underlying `close` is null (Schwab's `close` is the previous close, stored as
  `prev_close`) until a recorded payload settles it.
- Probe policy: only a DENIED member is excluded; a limited or unclassifiable probe leaves it a
  candidate (the first ALLOWED serves, else the first such member).

## Owner decisions (open)
1. **Licence of Schwab-derived rows and features**: an owner decision; recommended
   `licence = "personal"` and owner-only until Schwab's market-data terms are confirmed
   (ADR 0028). Today `option_outcomes.py` (`PRICE_SOURCE`) and `data/outcomes/chain.py` (`CBOE`)
   label every chain row `cboe` / licence `open`; a Schwab row must not inherit that. The
   fitness test `tests/architecture/ingestion/test_chain_source_labelling.py` fails while
   `schwab` is in the enabled `[chains] order` until both read the stored `source` column (the
   labelling itself is not built).
2. **Buying Massive options** as fallback 1 (and confirming its tier has bid / ask).
3. **The weekly re-consent burden**, and confirming Schwab's real request limit (120 a minute is
   third-party-reported).
