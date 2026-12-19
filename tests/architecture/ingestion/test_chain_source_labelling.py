"""Schwab chains stay off until chain outcomes label rows by the stored ``source`` (ADR 0090).

``option_outcomes.py`` stamps every row's ``price_source`` / licence with the constant ``"cboe"``
and ``data/outcomes/chain.py`` reads a row's source as Cboe's: a Schwab row would be labelled
Cboe's open quotes. Until both read the chain row's ``source`` column, ``schwab`` must not be in
the enabled ``[chains] order``. (The labelling is not built here; the licence is an owner decision.)
"""

import tomllib

from tests.conftest import REPO_ROOT

OUTCOMES = REPO_ROOT / "apps/ingestion/algotrade_ingestion/tasks/derived/paths/option_outcomes.py"
READER = REPO_ROOT / "src/algotrade/data/outcomes/chain.py"


def schwab_serves_chains() -> bool:
    doc = tomllib.loads((REPO_ROOT / "config/site/sources.toml").read_text())
    return bool(doc.get("schwab", {}).get("enabled")) and "schwab" in doc["chains"]["order"]


def test_schwab_is_not_a_live_chain_source_while_outcomes_label_every_row_cboe() -> None:
    hardcoded = [
        path.name
        for path, constant in ((OUTCOMES, 'PRICE_SOURCE = "cboe"'), (READER, 'CBOE = "cboe"'))
        if constant in path.read_text()
    ]
    assert not (schwab_serves_chains() and hardcoded), (
        f"[schwab] is enabled in [chains] order but {hardcoded} still label rows 'cboe': make them "
        "read the chain row's stored `source` column first (ADR 0090, owner decision on licence)"
    )
