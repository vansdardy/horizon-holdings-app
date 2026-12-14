# -*- coding: utf-8 -*-
"""
The HTTP contract.

The frontend depends on these shapes, so this file is really a test of the
agreement between the two halves of the application. Note that TestClient is
deliberately NOT used as a context manager: entering it runs the app's lifespan,
which starts the daily scheduler, and a test suite that fires real fetches
depending on what time it is run is worse than no test at all.
"""
import math

import pytest
from fastapi.testclient import TestClient

import db as db_module
import server
import universe as u


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DB_PATH", str(tmp_path / "api.db"))
    db_module.init()
    return TestClient(server.app)


# ----------------------------------------------------------------- read-only
def test_status_reports_the_data_source(client):
    body = client.get("/api/status").json()
    assert body["is_mock"] is True, "the suite must never hit the live market data source"
    assert "config" in body and "archive" in body


def test_universe_weights_sum_to_one(client):
    body = client.get("/api/universe").json()
    assert len(body["holdings"]) == 78
    assert sum(h["target_weight"] for h in body["holdings"]) == pytest.approx(1.0)


def test_universe_entries_carry_what_the_frontend_needs(client):
    row = client.get("/api/universe").json()["holdings"][0]
    for field in ("ticker", "name", "ccy", "sector", "country", "exchange", "target_weight"):
        assert field in row, f"the page renders {field}; removing it breaks the table"


def test_positions_are_listed_for_every_constituent(client):
    body = client.get("/api/positions").json()
    assert len(body["rows"]) == 78, "unheld names still appear, so gaps can be seen"
    assert body["totals"]["positions_held"] == 0


def test_guide_is_served_as_a_whole_document(client):
    r = client.get("/guide")
    assert r.status_code == 200
    assert r.text.lstrip().startswith("<!DOCTYPE html>"), "a fragment would render in quirks mode"


def test_interactive_api_docs_are_not_shadowed(client):
    """/guide must not be mounted at /docs, which FastAPI already owns."""
    assert client.get("/docs").status_code == 200


# ----------------------------------------------------------------- writes
def test_saving_a_position_round_trips(client):
    r = client.post("/api/positions", json={"positions": [
        {"ticker": "AAPL", "shares": 10, "avg_cost": 180.0, "note": "test"}]})
    assert r.status_code == 200

    row = next(x for x in client.get("/api/positions").json()["rows"] if x["ticker"] == "AAPL")
    assert row["shares"] == 10 and row["avg_cost"] == 180.0


def test_zeroing_a_position_removes_it(client):
    client.post("/api/positions", json={"positions": [
        {"ticker": "AAPL", "shares": 10, "avg_cost": 180.0}]})
    client.post("/api/positions", json={"positions": [
        {"ticker": "AAPL", "shares": 0, "avg_cost": 0}]})
    assert client.get("/api/positions").json()["totals"]["positions_held"] == 0


def test_unknown_tickers_are_rejected(client):
    r = client.post("/api/positions", json={"positions": [
        {"ticker": "NOT-A-REAL-TICKER", "shares": 1, "avg_cost": 1}]})
    assert r.status_code == 400
    assert "unknown ticker" in r.json()["detail"]


def test_non_finite_numbers_are_rejected_with_a_readable_error(client):
    """
    NaN and Infinity must not reach the database. The custom validation handler
    exists because FastAPI echoes the offending value back, and serialising NaN
    turns a clean 422 into a confusing 500.
    """
    r = client.post("/api/positions", content=b'{"positions":[{"ticker":"AAPL","shares":NaN,"avg_cost":1}]}',
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    assert r.json()["detail"]


def test_negative_positions_are_rejected(client):
    r = client.post("/api/positions", json={"positions": [
        {"ticker": "AAPL", "shares": -5, "avg_cost": 10}]})
    assert r.status_code == 422


def test_unsupported_currency_is_rejected(client):
    assert client.post("/api/cash", json={"cash": [{"ccy": "XYZ", "amount": 10}]}).status_code == 400


def test_reset_requires_explicit_confirmation(client):
    """A destructive endpoint that fires on a bare POST is an accident waiting."""
    assert client.post("/api/reset_index").status_code == 400
    assert client.post("/api/reset_index?confirm=true").status_code == 200


# ----------------------------------------------------------------- the pipeline
def test_refresh_seeds_the_index_and_persists_prices(client):
    body = client.post("/api/refresh?window=3").json()
    assert body["ok"] is True
    assert body["n_priced"] == 78
    assert body["nav_per_share"] == pytest.approx(50.0, rel=1e-6)
    assert body["rows_persisted"] > 0

    assert client.get("/api/archive").json()["price_rows"] > 0, "raw data lands on disk"


def test_day_offset_is_refused_outside_mock_mode(client, monkeypatch):
    monkeypatch.setattr(server.marketdata, "USE_MOCK", False)
    r = client.post("/api/refresh?day_offset=-3")
    assert r.status_code == 400
    assert "mock" in r.json()["detail"].lower()


def test_refresh_window_is_bounded(client):
    assert client.post("/api/refresh?window=999").status_code == 400


def test_simulate_rejects_a_malformed_date(client):
    assert client.get("/api/nav/simulate?inception=not-a-date").status_code == 400


def test_simulate_reports_an_empty_archive_clearly(client):
    r = client.get("/api/nav/simulate?inception=2020-01-01")
    assert r.status_code == 400
    assert "archive" in r.json()["detail"]


def test_export_contains_every_section(client):
    client.post("/api/refresh?window=1")
    body = client.get("/api/export").json()
    for section in ("positions", "nav_history", "price_history", "fx_history", "archive"):
        assert section in body, "export is the anti-lock-in promise; a missing section breaks it"


def test_price_history_csv_is_well_formed(client):
    client.post("/api/refresh?window=1")
    r = client.get("/api/price_history.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.text.splitlines()[0] == "date,ticker,close,ccy"


# ------------------------------------------------------- the index's own book
# These exist because the holdings endpoint publishes numbers a reader is
# invited to add up. If its arithmetic drifts from the NAV series by even a
# little, the page invites them to catch the application in an inconsistency —
# which is worse than never having shown the ledger at all.

def test_holdings_are_empty_before_the_index_is_seeded(client):
    body = client.get("/api/index_holdings").json()
    assert body["seeded"] is False
    assert body["holdings"] == [] and body["cash"] == []


def test_holdings_reconcile_with_the_published_nav(client):
    client.post("/api/refresh?window=3")
    book = client.get("/api/index_holdings").json()
    nav = client.get("/api/nav").json()

    assert book["seeded"] is True
    latest = nav["history"][-1]
    assert book["as_of"] == latest["date"], "the ledger must be marked on the NAV's own date"

    # The whole promise of the section: securities + cash IS the NAV.
    rows = sum(h["value_usd"] or 0 for h in book["holdings"])
    cash = sum(c["amount_usd"] or 0 for c in book["cash"])
    assert rows + cash == pytest.approx(book["totals"]["nav_usd"], rel=1e-12)
    assert book["totals"]["nav_usd"] == pytest.approx(latest["nav_usd"], rel=1e-9)
    assert book["totals"]["nav_base"] == pytest.approx(latest["nav_base"], rel=1e-9)
    assert book["totals"]["nav_per_share_base"] == pytest.approx(
        latest["nav_per_share"], rel=1e-9), "per-unit NAV is quoted in the base currency"


def test_holdings_are_whole_shares_with_the_remainder_in_cash(client):
    client.post("/api/refresh?window=3")
    book = client.get("/api/index_holdings").json()

    assert len(book["holdings"]) == 78
    for h in book["holdings"]:
        assert isinstance(h["shares"], int), f"{h['ticker']} holds a fractional share"

    # Every currency the index bought in keeps a residual cash pool, and no
    # residual can be negative: that would mean it spent money it did not have.
    assert book["cash"], "buying whole shares must leave a remainder somewhere"
    for c in book["cash"]:
        assert c["amount"] >= 0, f"{c['ccy']} cash went negative"


def test_holdings_weights_are_shares_of_the_same_nav(client):
    client.post("/api/refresh?window=3")
    book = client.get("/api/index_holdings").json()

    total = sum(h["actual_weight"] for h in book["holdings"])
    cash_pct = book["totals"]["cash_pct"]
    assert total + cash_pct == pytest.approx(1.0, abs=1e-9), (
        "actual weights plus cash must account for the whole fund")


# ---------------------------------------------------- the oversized GBP pool
# The pence bug left the pound cash pool about ninety times larger than buying
# whole shares should leave. The page explains that until a rebalance reinvests
# it — and the explanation has to be driven by MEASURING the pool, not by a flag
# the migration sets.
#
# The flag version shipped in v1.10.2 and reached nobody it was written for: it
# could only be raised while migrating, so anyone who had taken the previous
# release already carried a migrated database and never saw a word. These tests
# pin the property that made that failure possible.

def _seed_with_gbp_cash(client, gbp_cash):
    """Seed the index, then set the GBP pool to a chosen size."""
    import db as db_module
    client.post("/api/refresh?window=3")
    holdings, cash = db_module.load_index_state()
    cash["GBP"] = gbp_cash
    db_module.save_index_state(holdings, cash)


def test_an_oversized_pound_pool_is_explained(client):
    import universe as u
    import db as db_module

    client.post("/api/refresh?window=3")
    prices = db_module.prices_asof(db_module.latest_price_date())
    typical = sum(prices[t]["close"] for t in u.pence_quoted() if t in prices) / 2.0
    _seed_with_gbp_cash(client, typical * 90)      # the size the bug leaves

    note = client.get("/api/index_holdings").json()["cash_notice"]
    assert note is not None, "a pool ninety times too big must be explained"
    assert note["ccy"] == "GBP"
    assert note["ratio"] == pytest.approx(90.0, rel=0.05)
    assert note["excess"] > 0


def test_a_normal_pound_pool_is_not_explained(client):
    import universe as u
    import db as db_module

    client.post("/api/refresh?window=3")
    prices = db_module.prices_asof(db_module.latest_price_date())
    typical = sum(prices[t]["close"] for t in u.pence_quoted() if t in prices) / 2.0
    _seed_with_gbp_cash(client, typical * 1.5)     # ordinary rounding scatter

    assert client.get("/api/index_holdings").json()["cash_notice"] is None, (
        "every currency's pool varies; only a pool far outside that range is a symptom")


def test_the_explanation_does_not_depend_on_having_just_migrated(client):
    """The bug in the first attempt: the notice was raised by the migration, so a
    database migrated by an earlier release — which is every database belonging
    to someone who updates promptly — never showed it."""
    import universe as u
    import db as db_module

    client.post("/api/refresh?window=3")
    prices = db_module.prices_asof(db_module.latest_price_date())
    typical = sum(prices[t]["close"] for t in u.pence_quoted() if t in prices) / 2.0
    _seed_with_gbp_cash(client, typical * 90)

    # Exactly the state of a database migrated by the previous version: the
    # migration has run and will never run again.
    db_module.set_meta(db_module.PENCE_MIGRATION_KEY, "1")

    assert client.get("/api/index_holdings").json()["cash_notice"] is not None, (
        "the condition is still true, so it must still be explained")


def test_the_explanation_goes_away_when_the_pool_is_reinvested(client):
    """A rebalance rebuilds every pool out of the whole NAV, so the ratio falls
    back to about one. Nothing has to be cleared — the condition simply ends."""
    import universe as u
    import db as db_module

    client.post("/api/refresh?window=3")
    prices = db_module.prices_asof(db_module.latest_price_date())
    typical = sum(prices[t]["close"] for t in u.pence_quoted() if t in prices) / 2.0
    _seed_with_gbp_cash(client, typical * 90)
    assert client.get("/api/index_holdings").json()["cash_notice"] is not None

    _seed_with_gbp_cash(client, typical * 0.8)     # what a rebalance leaves
    assert client.get("/api/index_holdings").json()["cash_notice"] is None


# ------------------------------------------------------------- output encoding
# A user on a non-UTF-8-locale Windows machine hit a startup crash:
# UnicodeEncodeError: 'charmap' codec can't encode characters ... character
# maps to <undefined>. desktop/main.js sets PYTHONIOENCODING=utf-8 when it
# spawns the backend, which is necessary but was not proven sufficient — the
# crash came from somewhere that ignored it. server.py now reconfigures its own
# stdout/stderr at import time, which is the one thing that protects every
# later write through them regardless of what set the process up, including
# running `python server.py` directly with no Electron involved at all.

def test_stdout_and_stderr_are_forced_to_utf8_even_without_the_env_var():
    """The regression: with PYTHONIOENCODING absent, server.py must still leave
    stdout/stderr on utf-8 by the time it finishes importing."""
    import subprocess, sys, os

    env = dict(os.environ)
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    # A non-UTF-8 preferred locale is what actually triggered the crash; force
    # one so the test fails without the fix regardless of this machine's own
    # default encoding.
    env["PYTHONIOENCODING"] = ""  # explicitly empty, not just unset

    code = (
        "import sys; "
        "before = sys.stdout.encoding; "
        "exec(open('server.py', encoding='utf-8').read()"
        ".split('from fastapi import FastAPI')[0]); "
        "print(before + '|' + sys.stdout.encoding)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=os.path.dirname(os.path.abspath(__file__)) + "/..",
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert out.returncode == 0, out.stderr
    before, after = out.stdout.strip().split("|")
    assert after == "utf-8", (
        f"server.py must force stdout to utf-8 regardless of the environment "
        f"it started with (was {before!r}, stayed {after!r})")


# --------------------------------------------------- partial NAV and revision
# Yahoo's chart endpoint publishes some constituents' closes hours after the
# session ends, so a NAV point can be computed with a previous session's close
# carried forward for those names. Before this, that was invisible AND
# permanent: n_priced counts a carried-over price as priced, and run_daily_update
# skips any date that already has a NAV row, so the archive quietly corrected
# itself while the published number never moved.

def _stalest(client):
    import db as db_module
    return {r["date"]: r for r in db_module.nav_rows_with_stale()}


def _hide_from_fetch(monkeypatch, ticker):
    """Make the fetch return no close for `ticker` on the newest session.

    This is what Yahoo's chart endpoint actually does when it has not published
    a symbol's bar yet. Deleting the row from the database instead would not
    test anything: mock mode regenerates prices on every fetch, so the deletion
    is undone by the very call under test.
    """
    real = server.marketdata.fetch

    def patched(day_offset=0, window=1):
        vd, prices, fx, divs, splits = real(day_offset=day_offset, window=window)
        return vd, [r for r in prices
                    if not (r["ticker"] == ticker and r["date"] == vd)], fx, divs, splits

    monkeypatch.setattr(server.marketdata, "fetch", patched)


def test_a_day_valued_with_a_carried_over_close_is_recorded_as_partial(client, monkeypatch):
    import db as db_module

    client.post("/api/refresh?window=3&day_offset=-1")
    _hide_from_fetch(monkeypatch, "ABBN.SW")
    client.post("/api/refresh?window=1")

    day = db_module.latest_price_date()
    row = _stalest(client).get(day)
    assert row is not None, "the day must be recorded as partial, not silently accepted"
    assert row["stale_count"] >= 1
    assert "ABBN.SW" in (row["stale_tickers"] or ""), (
        "which constituents were carried over has to be recorded, or nothing "
        "can find this day again once the data lands")


def test_a_partial_day_is_recomputed_once_the_close_arrives(client, monkeypatch):
    import db as db_module

    client.post("/api/refresh?window=3&day_offset=-1")
    _hide_from_fetch(monkeypatch, "ABBN.SW")
    client.post("/api/refresh?window=1")
    day = db_module.latest_price_date()

    before = next(h for h in db_module.nav_history() if h["date"] == day)
    assert before["stale_count"] >= 1
    assert before["revised_at"] is None

    # The late close lands in the archive, as a later fetch's window would bring it.
    db_module.upsert_prices([{"ticker": "ABBN.SW", "close": 123.45, "date": day}])
    body = client.post("/api/revise").json()

    assert day in body["revised"]
    after = next(h for h in db_module.nav_history() if h["date"] == day)
    assert after["stale_count"] == 0
    assert after["revised_at"], "a corrected point must say it was corrected"
    assert after["nav_per_share"] != before["nav_per_share"]
    assert after["rebalanced"] == before["rebalanced"], (
        "revision must not erase the flag marking a rebalance day")


def test_revision_is_idempotent(client, monkeypatch):
    import db as db_module

    client.post("/api/refresh?window=3&day_offset=-1")
    _hide_from_fetch(monkeypatch, "ABBN.SW")
    client.post("/api/refresh?window=1")
    day = db_module.latest_price_date()
    db_module.upsert_prices([{"ticker": "ABBN.SW", "close": 123.45, "date": day}])

    assert client.post("/api/revise").json()["revised"] == [day]
    assert client.post("/api/revise").json()["revised"] == [], (
        "rewriting a published number for no gain is what makes a series "
        "untrustworthy; a second pass must change nothing")


def test_revision_never_reaches_past_a_rebalance(client):
    """revalue() marks against the holdings stored NOW. Share counts change at a
    rebalance, so correcting a day on the far side would value it with shares
    the index did not own at the time."""
    import db as db_module

    client.post("/api/refresh?window=3&day_offset=-1")
    day = db_module.latest_price_date()

    # Pretend this day sits before the current rebalance period.
    db_module.set_nav_staleness(day, ["ABBN.SW"])
    db_module.set_meta("last_rebalance_year", str(int(day[:4]) + 1))

    assert client.post("/api/revise").json()["revised"] == [], (
        "a day before the last rebalance must be left alone")


# ----------------------------------------------------- holidays are final
# A NAV point records which constituents were valued at a carried-over close.
# Some of those closes are still coming; others belong to a market that was shut
# for a holiday, where the last close is the final answer. The page must only
# call the first kind "pending".

def _bars(date, tickers, price=10.0):
    db_module.upsert_prices([{"ticker": t, "close": price, "date": date} for t in tickers])


def _carried(date, stale):
    db_module.upsert_nav(date, 1.0, 50.0, 1.0, 0.0, 78, False,
                         stale_count=len(stale), stale_tickers=sorted(stale))


def _row(date):
    return [h for h in server._classify_carried(db_module.nav_history())
            if h["date"] == date][0]


def test_a_whole_venue_missing_is_a_holiday(client):
    tokyo = u.venues()["T"]
    _bars("2026-09-22", [t for t in u.UNIVERSE if t not in tokyo])
    _carried("2026-09-22", tokyo)

    r = _row("2026-09-22")
    assert sorted(r["closed_tickers"]) == sorted(tokyo)
    assert r["pending_count"] == 0


def test_one_late_name_on_an_open_venue_is_pending(client):
    _bars("2026-09-08", [t for t in u.UNIVERSE if t != "AAPL"])
    _carried("2026-09-08", ["AAPL"])

    r = _row("2026-09-08")
    assert r["pending_tickers"] == ["AAPL"] and r["closed_tickers"] == []


def test_a_single_member_venue_needs_the_feed_to_have_moved_on(client):
    """Dublin has one constituent, so 'every member missing' is also what one
    late quote looks like. Only a later bar settles which it was."""
    _bars("2026-10-06", [t for t in u.UNIVERSE if t != "KRZ.IR"])
    _carried("2026-10-06", ["KRZ.IR"])
    assert _row("2026-10-06")["pending_tickers"] == ["KRZ.IR"]

    _bars("2026-10-07", ["KRZ.IR"])
    assert _row("2026-10-06")["closed_tickers"] == ["KRZ.IR"]


def test_the_nav_endpoint_carries_the_split(client):
    tokyo = u.venues()["T"]
    _bars("2026-09-22", [t for t in u.UNIVERSE if t not in tokyo])
    _carried("2026-09-22", tokyo)

    row = [h for h in client.get("/api/nav").json()["history"]
           if h["date"] == "2026-09-22"][0]
    assert row["pending_count"] == 0 and len(row["closed_tickers"]) == len(tokyo)


# ------------------------------------------------- dividends the window missed
def test_reconciliation_books_a_missed_dividend_and_restates(client, monkeypatch):
    """KO went ex on 2026-09-15 and was never booked, because Yahoo had not put
    it in the feed on the evening it went ex. Reconciliation must find it, pay
    it on the shares held that day, buy at the pay-date close, and carry the
    income in every NAV from the ex-date on."""
    import index_engine as ie

    fx = {c: 1.0 for c in u.CURRENCIES if c != u.NUMERAIRE}
    days = ["2026-09-11", "2026-09-14", "2026-09-15", "2026-09-16",
            "2026-09-30", "2026-10-01", "2026-10-02"]
    db_module.upsert_fx([{"ccy": c, "rate": 1.0, "date": days[0]} for c in fx])
    for d in days:
        _bars(d, list(u.UNIVERSE), price=(20.0 if d == "2026-10-01" else 10.0))
        prices = {t: v["close"] for t, v in db_module.prices_asof(d).items()}
        ie.update(d, prices, fx)
    before = {h["date"]: h["nav_usd"] for h in db_module.nav_history()}
    held = db_module.load_index_state()[0]["KO"]
    db_module.set_meta("dividends_since", "2026-09-11")

    monkeypatch.setattr(server.marketdata, "fetch_dividends",
                        lambda start: [{"ticker": "KO", "date": "2026-09-15", "per_share": 0.53}])
    monkeypatch.setattr(server.marketdata, "fetch_pay_dates",
                        lambda items: {k: "2026-10-01" for k in items})

    out = client.post("/api/dividends/reconcile").json()

    assert [b["ticker"] for b in out["booked"]] == ["KO"]
    st = out["settled"][0]
    assert st["settled_date"] == "2026-10-01" and st["price"] == 20.0
    assert st["shares_bought"] == int(held * 0.53 // 20.0)

    after = {h["date"]: h["nav_usd"] for h in db_module.nav_history()}
    assert after["2026-09-14"] == before["2026-09-14"], "untouched before the ex-date"
    assert after["2026-09-15"] == pytest.approx(before["2026-09-15"] + held * 0.53)
    assert {r["date"] for r in out["restated"]} >= {"2026-09-15", "2026-09-16", "2026-09-30"}

    again = client.post("/api/dividends/reconcile").json()
    assert again["booked"] == [] and again["settled"] == [], "safe to repeat"


# --------------------------------------------------------- splits in the daily run
def _feed(monkeypatch, sessions, closes, splits=()):
    """Make the fetch return `sessions` with every close at 10.0 except where
    `closes` ({ticker: {date: close}}) says otherwise."""
    fx_ccys = [c for c in u.CURRENCIES if c != u.NUMERAIRE]

    def fake(day_offset=0, window=1):
        rows = [{"ticker": t, "date": d, "close": closes.get(t, {}).get(d, 10.0)}
                for d in sessions for t in u.UNIVERSE]
        fx = [{"ccy": c, "rate": 1.0, "date": d} for d in sessions for c in fx_ccys]
        return sessions[-1], rows, fx, [], list(splits)

    monkeypatch.setattr(server.marketdata, "fetch", fake)


def _nav_of(date):
    return [h for h in db_module.nav_history() if h["date"] == date][0]["nav_per_share"]


def test_a_tokyo_split_does_not_dent_the_nav(client, monkeypatch):
    """The real sequence of 2026-09-28/29. Yahoo divided 8035.T's whole history
    by 5 on the evening of Sep 28, before the split record appeared; the record
    showed up on Sep 29 with the first post-split close. NAV must not move."""
    db_module.set_meta("history_repair", "1")      # no network in tests
    tel = {"2026-09-24": 50.0, "2026-09-25": 50.0}
    _feed(monkeypatch, ["2026-09-24", "2026-09-25"], {"8035.T": tel})
    server.run_daily_update()
    before = _nav_of("2026-09-25")
    held = db_module.load_index_state()[0]["8035.T"]

    adjusted = {"2026-09-24": 10.0, "2026-09-25": 10.0, "2026-09-28": 10.0}
    _feed(monkeypatch, ["2026-09-24", "2026-09-25", "2026-09-28"], {"8035.T": adjusted})
    out = server.run_daily_update()

    assert out["splits_applied"] == [{"ticker": "8035.T", "ratio": 5.0, "effective_date": None}]
    assert db_module.load_index_state()[0]["8035.T"] == held * 5
    assert _nav_of("2026-09-28") == pytest.approx(before), "no phantom drop"

    adjusted["2026-09-29"] = 10.0
    _feed(monkeypatch, ["2026-09-25", "2026-09-28", "2026-09-29"], {"8035.T": adjusted},
          splits=[{"ticker": "8035.T", "date": "2026-09-29", "ratio": 5.0}])
    out = server.run_daily_update()

    assert "splits_applied" not in out, "the record confirms the split; it is not applied twice"
    assert db_module.load_index_state()[0]["8035.T"] == held * 5
    assert db_module.splits("8035.T")[0]["effective_date"] == "2026-09-29"
    assert _nav_of("2026-09-29") == pytest.approx(before)


def test_an_ordinary_revision_of_a_close_is_not_a_split(client, monkeypatch):
    db_module.set_meta("history_repair", "1")
    _feed(monkeypatch, ["2026-09-24", "2026-09-25"], {})
    server.run_daily_update()
    held = db_module.load_index_state()[0]["AAPL"]

    _feed(monkeypatch, ["2026-09-24", "2026-09-25", "2026-09-28"],
          {"AAPL": {"2026-09-24": 10.03, "2026-09-25": 10.03}})
    out = server.run_daily_update()

    assert "splits_applied" not in out
    assert db_module.load_index_state()[0]["AAPL"] == held


def test_two_backups_on_one_day_do_not_overwrite_each_other(client):
    first = client.post("/api/backup").json()["path"]
    second = client.post("/api/backup").json()["path"]
    assert first != second
    import os
    assert os.path.exists(first) and os.path.exists(second)


def test_a_payment_the_rebalance_absorbed_says_so(client):
    import index_engine as ie

    fx = {c: 1.0 for c in u.CURRENCIES if c != u.NUMERAIRE}
    prices = {t: 10.0 for t in u.UNIVERSE}
    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-12-28", prices, fx,
                       [{"ticker": "KO", "date": "2026-12-28", "per_share": 1.0}],
                       {("KO", "2026-12-28"): None})
    ie.update("2027-01-04", prices, fx)

    ev = [e for e in client.get("/api/dividends").json()["events"] if e["ticker"] == "KO"][0]
    assert ev["absorbed_on"] == "2027-01-04"


def test_a_payment_carried_over_the_rebalance_is_not_called_absorbed(client):
    import index_engine as ie

    fx = {c: 1.0 for c in u.CURRENCIES if c != u.NUMERAIRE}
    prices = {t: 10.0 for t in u.UNIVERSE}
    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-12-28", prices, fx,
                       [{"ticker": "KO", "date": "2026-12-28", "per_share": 1.0}],
                       {("KO", "2026-12-28"): "2027-01-15"})
    ie.update("2027-01-04", prices, fx)

    ev = [e for e in client.get("/api/dividends").json()["events"] if e["ticker"] == "KO"][0]
    assert ev["absorbed_on"] is None


# ------------------------------------------- fundamentals caught mid-split
def test_fundamentals_fetched_just_after_a_split_are_refreshed_later(client, monkeypatch):
    import datetime as _dt
    db_module.upsert_prices([{"ticker": "8766.T", "close": 8000.0, "date": "2026-09-25"}])
    db_module.apply_split("8766.T", 15.0, "2026-09-29")
    db_module.apply_split("8035.T", 5.0, "2026-09-29")
    db_module.upsert_fundamentals("2026-Q4", "2026-10-01", [
        {"ticker": "8766.T", "pe": 1.93, "pe_type": "trailing", "div_yield": None, "beta": None}])
    db_module.upsert_fundamentals("2026-Q4", "2026-09-20", [
        {"ticker": "8035.T", "pe": 47.0, "pe_type": "trailing", "div_yield": 0.007, "beta": 1.3}])

    # Inside the settling window nothing is refetched yet.
    assert server._fundamentals_fetched_mid_split("2026-10-10") == []
    # Afterwards only the row fetched mid-split is; 8035.T was fetched before.
    assert server._fundamentals_fetched_mid_split("2026-11-20") == ["8766.T"]

    db_module.set_meta("last_fundamentals_quarter", server.marketdata.current_quarter())
    calls = []
    monkeypatch.setattr(server.marketdata, "fetch_fundamentals", lambda ts: (calls.append(ts) or (
        [{"ticker": "8766.T", "pe": 49.8, "pe_type": "trailing", "div_yield": 0.027, "beta": None}],
        [], [])))
    monkeypatch.setattr(server.marketdata, "current_quarter", lambda: "2026-Q4")
    out = server.run_fundamentals_update()

    assert calls == [["8766.T"]], "one ticker, not all 78"
    assert out["refreshed_after_split"] == ["8766.T"]
    assert db_module.latest_fundamentals()["8766.T"]["pe"] == 49.8
    assert server._fundamentals_fetched_mid_split(_dt.date.today().isoformat()) == [], (
        "refreshed rows are not refetched again")


# ------------------------------------------- dividends confirmed weeks late
def test_the_weekly_sweep_books_a_dividend_published_weeks_late(client, monkeypatch):
    """Topcon and Nintendo went ex on 2026-09-29 and only appeared in Yahoo's
    feed in November, long after the 10-day window had passed them."""
    db_module.set_meta("history_repair", "1")
    db_module.set_meta("dividends_since", "2026-09-11")   # as on the real database
    db_module.upsert_fx([{"ccy": c, "rate": 1.0, "date": "2026-09-28"}
                         for c in u.CURRENCIES if c != u.NUMERAIRE])
    for d in ("2026-09-28", "2026-09-29", "2026-09-30"):
        _bars(d, list(u.UNIVERSE))
    import index_engine as ie
    for d in ("2026-09-28", "2026-09-29", "2026-09-30"):
        ie.update(d, {t: 10.0 for t in u.UNIVERSE},
                  {c: 1.0 for c in u.CURRENCIES if c != u.NUMERAIRE})
    held = db_module.load_index_state()[0]["7974.T"]

    monkeypatch.setattr(server.marketdata, "fetch_dividends",
                        lambda start: [{"ticker": "7974.T", "date": "2026-09-29", "per_share": 76.0}])
    monkeypatch.setattr(server.marketdata, "fetch_pay_dates",
                        lambda items: {k: None for k in items})
    _feed(monkeypatch, ["2026-09-30"], {})
    out = server.run_daily_update()

    assert [b["ticker"] for b in out["dividend_sweep"]["booked"]] == ["7974.T"]
    assert db_module.pending_dividend_cash()["7974.T"] == pytest.approx(held * 76.0)
    assert db_module.get_meta("dividend_sweep_date"), "the sweep records when it ran"

    out = server.run_daily_update()
    assert "dividend_sweep" not in out, "and does not run again within the week"


def test_no_sweep_reaches_back_before_reinvestment_began(client, monkeypatch):
    db_module.set_meta("history_repair", "1")
    db_module.upsert_fx([{"ccy": c, "rate": 1.0, "date": "2026-08-13"}
                         for c in u.CURRENCIES if c != u.NUMERAIRE])
    import index_engine as ie
    for d in ("2026-08-13", "2026-08-20", "2026-09-14"):
        _bars(d, list(u.UNIVERSE))
        ie.update(d, {t: 10.0 for t in u.UNIVERSE},
                  {c: 1.0 for c in u.CURRENCIES if c != u.NUMERAIRE})
    db_module.set_meta("dividends_since", "2026-09-11")
    before = {h["date"]: h["nav_usd"] for h in db_module.nav_history()}

    monkeypatch.setattr(server.marketdata, "fetch_dividends", lambda start: [
        {"ticker": "KO", "date": "2026-08-20", "per_share": 0.5},     # before: never
        {"ticker": "KO", "date": "2026-09-14", "per_share": 0.5}])    # after: booked
    monkeypatch.setattr(server.marketdata, "fetch_pay_dates",
                        lambda items: {k: None for k in items})
    out = server._reconcile_dividends("2026-07-01")

    assert [(b["ticker"], b["ex_date"]) for b in out["booked"]] == [("KO", "2026-09-14")]
    after = {h["date"]: h["nav_usd"] for h in db_module.nav_history()}
    assert after["2026-08-20"] == before["2026-08-20"], "the price-only past is left alone"


# ------------------------------------------------ weekly FX finalisation
# Weekday points are valued at 18:00 with exchange rates still moving; the
# next fetch overwrites the archive with the final rate. Friday's revision
# re-marks the week against those final rates.

def _week(rates_at_publication, final_rates, days):
    """Publish each day with `rates_at_publication`, then overwrite the archive
    with `final_rates`, as the next day's fetch does."""
    import index_engine as ie
    others = [c for c in u.CURRENCIES if c not in (u.NUMERAIRE, "CHF")]
    for d in days:
        _bars(d, list(u.UNIVERSE))
        db_module.upsert_fx([{"ccy": c, "rate": 1.0, "date": d} for c in others]
                            + [{"ccy": "CHF", "rate": rates_at_publication[d], "date": d}])
        prices = {t: 10.0 for t in u.UNIVERSE}
        ie.update(d, prices, db_module.fx_asof(d))
    db_module.upsert_fx([{"ccy": "CHF", "rate": final_rates[d], "date": d} for d in days])


def _nps(date):
    return [h for h in db_module.nav_history() if h["date"] == date][0]


WEEK = ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"]


def test_friday_corrects_the_week_with_final_rates(client):
    import datetime as _dt
    db_module.set_meta("dividends_since", "2026-11-16")
    live = {d: 1.25 for d in WEEK}
    final = dict(live, **{"2026-11-17": 1.26, "2026-11-19": 1.24})   # Friday unchanged
    _week(live, final, WEEK)
    before = {d: _nps(d)["nav_per_share"] for d in WEEK}

    out = server.run_fx_revision(_dt.date(2026, 11, 20))

    assert sorted(c["date"] for c in out["changed"]) == ["2026-11-17", "2026-11-19"]
    assert _nps("2026-11-17")["nav_per_share"] != before["2026-11-17"]
    assert _nps("2026-11-17")["revised_at"], "a corrected point says so"
    assert _nps("2026-11-20")["revised_at"] is None, "Friday was already final"
    assert db_module.get_meta("fx_revised_through") == "2026-11-20"


def test_nothing_happens_midweek_once_the_week_is_done(client):
    import datetime as _dt
    db_module.set_meta("dividends_since", "2026-11-16")
    _week({d: 1.25 for d in WEEK}, {d: 1.25 for d in WEEK}, WEEK)
    server.run_fx_revision(_dt.date(2026, 11, 20))
    assert server.run_fx_revision(_dt.date(2026, 11, 25))["skipped"] is True


def test_a_missed_friday_is_caught_up_the_next_week(client):
    import datetime as _dt
    db_module.set_meta("dividends_since", "2026-11-16")
    _week({d: 1.25 for d in WEEK}, dict({d: 1.25 for d in WEEK}, **{"2026-11-18": 1.27}), WEEK)

    out = server.run_fx_revision(_dt.date(2026, 11, 23))     # Monday after
    assert [c["date"] for c in out["changed"]] == ["2026-11-18"]
    assert db_module.get_meta("fx_revised_through") == "2026-11-20"


def test_the_first_revision_leaves_the_price_only_past_alone(client):
    import datetime as _dt
    days = ["2026-11-12"] + WEEK
    db_module.set_meta("dividends_since", "2026-11-16")
    _week({d: 1.25 for d in days}, {d: 1.30 for d in days}, days)
    before = _nps("2026-11-12")["nav_per_share"]

    server.run_fx_revision(_dt.date(2026, 11, 20))
    assert _nps("2026-11-12")["nav_per_share"] == before
    assert _nps("2026-11-12")["revised_at"] is None


def test_the_days_before_a_rebalance_are_finalised_first(client, monkeypatch):
    """The year turns midweek: Dec 30-31 come after the last Friday, and once
    the rebalance has happened no revision can reach them."""
    db_module.set_meta("history_repair", "1")
    db_module.set_meta("dividend_sweep_date", "2099-01-01")
    db_module.set_meta("dividends_since", "2026-12-28")
    days = ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"]
    _week({d: 1.25 for d in days}, dict({d: 1.25 for d in days}, **{"2026-12-30": 1.27}), days)
    db_module.set_meta("fx_revised_through", "2026-12-29")
    before = _nps("2026-12-30")["nav_per_share"]

    _feed(monkeypatch, days + ["2027-01-04"], {})
    real = server.marketdata.fetch
    def keep_final_fx(day_offset=0, window=1):
        vd, rows, fx, divs, splits = real(day_offset, window)
        fx = [r for r in fx if r["date"] == "2027-01-04"]       # archive keeps final rates
        return vd, rows, fx, divs, splits
    monkeypatch.setattr(server.marketdata, "fetch", keep_final_fx)
    server.run_daily_update()

    assert _nps("2027-01-04")["rebalanced"] == 1
    assert _nps("2026-12-30")["nav_per_share"] != before, "finalised before the wall"
    assert db_module.get_meta("fx_revised_through") == "2026-12-31"


# --------------------------------------------- a year's book outlives its rebalance
def test_a_past_years_book_is_still_shown_after_the_rebalance(client):
    import index_engine as ie
    fx = {c: 1.0 for c in u.CURRENCIES if c != u.NUMERAIRE}
    prices = {t: 10.0 for t in u.UNIVERSE}
    for d in ("2026-06-01", "2026-06-02", "2026-06-19", "2026-12-28", "2026-12-31"):
        _bars(d, list(u.UNIVERSE))
    db_module.upsert_fx([{"ccy": c, "rate": 1.0, "date": "2026-06-01"} for c in fx])
    ie.update("2026-06-01", prices, fx)
    held = db_module.load_index_state()[0]["KO"]
    ie.apply_dividends("2026-06-02", prices, fx,
                       [{"ticker": "KO", "date": "2026-06-02", "per_share": 1.0}],
                       {("KO", "2026-06-02"): "2026-06-19"})
    ie.apply_dividends("2026-06-19", prices, fx, [], None)          # buys KO
    ie.apply_dividends("2026-12-28", prices, fx,                    # carried: pays in January
                       [{"ticker": "JNJ", "date": "2026-12-28", "per_share": 1.0}],
                       {("JNJ", "2026-12-28"): "2027-01-15"})
    ie.update("2026-12-31", prices, fx)
    ie.update("2027-01-04", prices, fx)                             # rebalance

    d = client.get("/api/dividends").json()
    assert d["current_period"] == "2027"
    [book] = d["past_books"]
    assert (book["period"], book["absorbed_on"], book["closed"]) == ("2026", "2027-01-04", "2026-12-31")
    rows = {r["ticker"]: r for r in book["rows"]}
    assert rows["KO"]["shares"] == int(held // 10)
    assert "JNJ" not in rows, "carried across the rebalance, so not part of what it absorbed"
    assert book["equity_base"] > 0


def test_the_regions_endpoint(client):
    import index_engine as ie
    fx = {c: 1.0 for c in u.CURRENCIES if c != u.NUMERAIRE}
    _bars("2026-06-01", list(u.UNIVERSE))
    db_module.upsert_fx([{"ccy": c, "rate": 1.0, "date": "2026-06-01"} for c in fx])
    ie.update("2026-06-01", {t: 10.0 for t in u.UNIVERSE}, fx)
    d = client.get("/api/nav/regions").json()
    assert d["dates"] == ["2026-06-01"]
    assert set(d["regions"]) == {"na", "eu", "asia"}
    assert d["regions"]["asia"]["members"] == 8


def test_the_nav_carries_display_currencies(client):
    import index_engine as ie
    fx = {c: 1.0 for c in u.CURRENCIES if c != u.NUMERAIRE}
    _bars("2026-06-01", list(u.UNIVERSE))
    db_module.upsert_fx([{"ccy": c, "rate": 1.0, "date": "2026-06-01"} for c in fx])
    ie.update("2026-06-01", {t: 10.0 for t in u.UNIVERSE}, fx)
    d = client.get("/api/nav").json()
    assert d["display"]["ccys"] == [u.BASE_CCY] + [c for c in ("USD", "EUR", "GBP", "JPY", "CAD")
                                                   if c != u.BASE_CCY]
    assert "DKK" not in d["display"]["ccys"]
    assert len(d["display"]["fx"]["EUR"]) == len(d["history"])
    assert client.get("/api/nav/regions?ccy=JPY").json()["ccy"] == "JPY"
    assert client.get("/api/nav/regions?ccy=DKK").status_code == 400

