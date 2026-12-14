# -*- coding: utf-8 -*-
"""
The persistence layer.

Most of these assert properties the schema is supposed to guarantee. Testing
them is not redundant with the constraints: it pins down what the surrounding
code does when a constraint is hit, which is the part that can regress.
"""
import os

import pytest


def test_price_writes_are_idempotent(db):
    row = [{"date": "2026-01-05", "ticker": "AAPL", "close": 100.0}]
    db.upsert_prices(row)
    db.upsert_prices([{"date": "2026-01-05", "ticker": "AAPL", "close": 101.0}])

    stored = db.price_history(ticker="AAPL")
    assert len(stored) == 1, "one price per ticker per day, enforced by the primary key"
    assert stored[0]["close"] == 101.0, "a re-fetch should correct the value, not duplicate it"


def test_prices_asof_forward_fills(db):
    db.upsert_prices([
        {"date": "2026-01-05", "ticker": "AAPL", "close": 100.0},
        {"date": "2026-01-07", "ticker": "AAPL", "close": 110.0},
    ])

    # A market closed on the 6th produces no row; valuation must still find the 5th.
    on_holiday = db.prices_asof("2026-01-06")
    assert on_holiday["AAPL"]["close"] == 100.0
    assert on_holiday["AAPL"]["date"] == "2026-01-05", "caller needs to know the quote is stale"

    assert db.prices_asof("2026-01-07")["AAPL"]["close"] == 110.0


def test_prices_asof_ignores_the_future(db):
    db.upsert_prices([{"date": "2026-01-07", "ticker": "AAPL", "close": 110.0}])
    assert db.prices_asof("2026-01-06") == {}, "backfill must never use a later price"


def test_day_over_day_change_comes_from_the_archive(db):
    db.upsert_prices([
        {"date": "2026-01-05", "ticker": "AAPL", "close": 100.0},
        {"date": "2026-01-06", "ticker": "AAPL", "close": 105.0},
    ])
    latest = db.latest_prices_with_change()["AAPL"]
    assert latest["close"] == 105.0
    # approx, not ==: 105/100 - 1 is 0.050000000000000044 in binary floating
    # point. Comparing computed floats exactly is a bug in the test, not a
    # tolerance the code needs.
    assert latest["chg_pct"] == pytest.approx(0.05)


def test_change_is_absent_with_only_one_session(db):
    db.upsert_prices([{"date": "2026-01-05", "ticker": "AAPL", "close": 100.0}])
    assert db.latest_prices_with_change()["AAPL"]["chg_pct"] is None


def test_positions_round_trip_and_are_logged(db):
    db.set_user_position("AAPL", 12.5, 180.25, note="fractional shares")
    stored = db.get_user_positions()["AAPL"]
    assert stored["shares"] == 12.5, "fractional shares are legitimate for a real broker"
    assert stored["avg_cost"] == 180.25

    db.set_user_position("AAPL", 20, 190.0)
    with db.conn() as c:
        entries = c.execute("SELECT COUNT(*) n FROM user_position_log WHERE ticker='AAPL'").fetchone()
    assert entries["n"] == 2, "every edit is appended to the log, nothing is overwritten silently"


def test_deleting_a_position_leaves_its_history(db):
    db.set_user_position("AAPL", 10, 100.0)
    db.delete_user_position("AAPL")
    assert "AAPL" not in db.get_user_positions()
    with db.conn() as c:
        n = c.execute("SELECT COUNT(*) n FROM user_position_log").fetchone()["n"]
    assert n == 1


def test_zero_cash_is_removed_rather_than_stored(db):
    db.set_user_cash("CHF", 500.0)
    assert db.get_user_cash()["CHF"] == 500.0
    db.set_user_cash("CHF", 0)
    assert "CHF" not in db.get_user_cash()


def test_latest_fundamentals_prefers_the_newest_quarter(db):
    db.upsert_fundamentals("2026-Q1", "2026-01-01", [{"ticker": "AAPL", "pe": 30.0, "pe_type": "trailing"}])
    db.upsert_fundamentals("2026-Q2", "2026-04-01", [{"ticker": "AAPL", "pe": 33.0, "pe_type": "trailing"}])
    # A name added later still shows its own most recent snapshot, not nothing.
    db.upsert_fundamentals("2026-Q1", "2026-01-01", [{"ticker": "KO", "pe": 24.0, "pe_type": "forward"}])

    latest = db.latest_fundamentals()
    assert latest["AAPL"]["pe"] == 33.0
    assert latest["AAPL"]["quarter"] == "2026-Q2"
    assert latest["KO"]["pe"] == 24.0


def test_backup_produces_a_readable_copy(db, tmp_path):
    db.upsert_prices([{"date": "2026-01-05", "ticker": "AAPL", "close": 100.0}])
    dest = tmp_path / "backup.db"
    db.backup_to(str(dest))

    assert os.path.getsize(dest) > 0
    import sqlite3
    c = sqlite3.connect(str(dest))
    assert c.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 1
    c.close()


def test_renamed_tickers_carry_their_data_across(db):
    """
    Exchanges retire symbols. Old rows must follow the rename, or saved positions
    and price history are silently orphaned.
    """
    old, new = next(iter(db.TICKER_RENAMES.items()))
    db.upsert_prices([{"date": "2026-01-05", "ticker": old, "close": 250.0}])
    db.set_user_position(old, 5, 240.0)

    db._migrate_renamed_tickers()

    assert not db.price_history(ticker=old)
    assert db.price_history(ticker=new)[0]["close"] == 250.0
    assert new in db.get_user_positions()


def test_archive_summary_counts_what_is_stored(db):
    db.upsert_prices([
        {"date": "2026-01-05", "ticker": "AAPL", "close": 1.0},
        {"date": "2026-01-05", "ticker": "KO", "close": 2.0},
        {"date": "2026-01-06", "ticker": "AAPL", "close": 3.0},
    ])
    s = db.archive_summary()
    assert (s["price_rows"], s["price_dates"], s["tickers_covered"]) == (3, 2, 2)
    assert s["first_date"] == "2026-01-05" and s["last_date"] == "2026-01-06"


# ------------------------------------------------------------- quote units
# The London Stock Exchange quotes ordinary shares in pence, and Yahoo passes
# that straight through, so a GBP-denominated constituent arrives priced a
# hundred times too high with nothing in the response to say so.
#
# It is worth being precise about what that broke, because the obvious guess is
# wrong. It did NOT move the index NAV: the same inflated price decided how many
# shares to buy AND valued them afterwards, so the error cancelled exactly —
# which is why it survived so long looking healthy. What it corrupted is every
# figure that depends on price alone: share counts a hundred times too small,
# and the market value of a real position typed in from a broker statement a
# hundred times too large.

def test_london_listings_are_known_to_be_quoted_in_pence():
    import universe as u

    pence = u.pence_quoted()
    assert pence, "the universe contains London listings, so some must be pence-quoted"
    for t in pence:
        assert u.UNIVERSE[t]["ccy"] == "GBP"
        assert u.price_divisor(t) == 100.0

    for t in ("AAPL", "NESN.SW", "SAP", "4568.T"):
        assert u.price_divisor(t) == 1.0, f"{t} is not quoted in a minor unit"


def test_pence_migration_leaves_the_fund_worth_exactly_what_it_was(db, monkeypatch):
    import universe as u

    uk = u.pence_quoted()[0]
    other = "AAPL"

    # A database in the old, wrong state: pence prices and the hundredth of the
    # share count that buying at those prices produces.
    db.upsert_prices([
        {"date": "2026-03-02", "ticker": uk, "close": 1200.0},     # £12.00 in pence
        {"date": "2026-03-02", "ticker": other, "close": 300.0},
    ])
    db.save_index_state({uk: 1_000, other: 5_000}, {"GBP": 42.0})
    db.set_meta(db.PENCE_MIGRATION_KEY, "")   # pretend the migration never ran

    before_uk = 1200.0 * 1_000
    db.init()

    after = db.prices_asof("2026-03-02")
    holdings, cash = db.load_index_state()

    assert after[uk]["close"] == 12.0, "the archive should now be in pounds"
    assert holdings[uk] == 100_000, "and the share count should be true"
    assert after[uk]["close"] * holdings[uk] == before_uk, (
        "market value — and therefore NAV — must not move by a penny")

    assert after[other]["close"] == 300.0, "a non-pence listing must be untouched"
    assert holdings[other] == 5_000
    assert cash["GBP"] == 42.0, "cash was already in pounds and is not rescaled"


def test_pence_migration_runs_once(db):
    import universe as u

    uk = u.pence_quoted()[0]
    db.upsert_prices([{"date": "2026-03-02", "ticker": uk, "close": 1200.0}])
    db.save_index_state({uk: 1_000}, {})
    db.set_meta(db.PENCE_MIGRATION_KEY, "")

    db.init()
    db.init()
    db.init()

    assert db.prices_asof("2026-03-02")[uk]["close"] == 12.0, (
        "a second run must not divide again — the flag, not the values, decides")
    assert db.load_index_state()[0][uk] == 100_000


# ------------------------------------------------- in-progress sessions
# A market that is open right now already has a bar for today holding its live
# price. Fetch at 23:00 in New York and Tokyo is mid-morning: the Japanese
# constituents return a bar dated tomorrow with an intraday number in it, while
# nobody else has reached that session. Valuing on that date writes a NAV point
# for a day that has barely happened, and stores intraday numbers as closes.

def _rows(date_to_tickers):
    return [{"ticker": t, "close": 10.0, "date": d}
            for d, ts in date_to_tickers.items() for t in ts]


def test_a_session_only_tokyo_has_reached_is_not_valued():
    import marketdata

    universe_size = 78
    japan = [f"J{i}.T" for i in range(8)]
    everyone = japan + [f"X{i}" for i in range(70)]

    rows = _rows({
        "2026-08-20": everyone,   # a real, complete global session
        "2026-08-21": japan,      # Tokyo mid-session; nobody else has opened
    })
    assert marketdata._last_complete_session(rows, universe_size) == "2026-08-20", (
        "eight of seventy-eight constituents is not a global session, whatever "
        "the calendar says")


def test_the_newest_complete_session_is_still_chosen():
    import marketdata

    everyone = [f"X{i}" for i in range(78)]
    rows = _rows({"2026-08-19": everyone, "2026-08-20": everyone})
    assert marketdata._last_complete_session(rows, 78) == "2026-08-20"


def test_a_session_missing_only_europe_is_still_valued():
    """The common case: Yahoo has not published continental closes yet, but the
    session genuinely happened and the majority of the index has it."""
    import marketdata

    rest = [f"X{i}" for i in range(50)]          # US, UK, Japan, Canada
    europe = [f"E{i}" for i in range(28)]
    rows = _rows({"2026-08-19": rest + europe, "2026-08-20": rest})
    assert marketdata._last_complete_session(rows, 78) == "2026-08-20"


def test_a_thin_but_finished_session_is_valued(monkeypatch):
    """2026-09-07: only London and Tokyo traded, 19 of 78. Those are genuine
    closes, and valuing the day with the rest carried forward is what this app
    does for every holiday. Rejecting it cost a day of NAV — the point appeared
    only when the next evening's fetch backfilled it."""
    import marketdata

    traded = [f"L{i}.L" for i in range(8)] + [f"T{i}.T" for i in range(11)]
    everyone = traded + [f"X{i}" for i in range(59)]
    rows = _rows({"2026-09-04": everyone, "2026-09-07": traded})
    resolved = {t: t for t in everyone}

    # Their session has closed, so the quote can confirm the day is real.
    monkeypatch.setattr(marketdata, "_quote_close",
                        lambda t, sym, day: 10.0 if day == "2026-09-07" else None)
    assert marketdata._last_complete_session(rows, 78, resolved) == "2026-09-07"


def test_a_thin_session_still_open_is_not_valued(monkeypatch):
    """The other side of the same coin: Tokyo mid-morning while New York sleeps.
    The quote refuses to call it a close, so the day is not valued."""
    import marketdata

    japan = [f"T{i}.T" for i in range(8)]
    everyone = japan + [f"X{i}" for i in range(70)]
    rows = _rows({"2026-08-20": everyone, "2026-08-21": japan})
    resolved = {t: t for t in everyone}

    monkeypatch.setattr(marketdata, "_quote_close", lambda t, sym, day: None)
    assert marketdata._last_complete_session(rows, 78, resolved) == "2026-08-20"


def test_a_clear_majority_is_accepted_without_asking_the_quote_service(monkeypatch):
    """An obviously real session must not spend requests proving it."""
    import marketdata

    asked = []
    monkeypatch.setattr(marketdata, "_quote_close",
                        lambda t, sym, day: asked.append(day))
    rest = [f"X{i}" for i in range(50)]
    europe = [f"E{i}" for i in range(28)]
    rows = _rows({"2026-08-19": rest + europe, "2026-08-20": rest})
    assert marketdata._last_complete_session(rows, 78, {t: t for t in rest + europe}) == "2026-08-20"
    assert asked == [], "a majority session is self-evident; no quote needed"


# ------------------------------------------------- dividend pay-date vetting
# Yahoo reports a pay date beside an ex-date that it updates on a different
# schedule, so the two can describe different payments. Measured on the real
# universe: absent for all 47 London / Tokyo / European listings, and a full
# year stale for all six Swiss ones, because those pay annually and the field
# lags by exactly one payment cycle. A quarterly payer would lag less visibly.

def _pay_date(monkeypatch, raw, ex_date="2026-09-15"):
    import marketdata as md

    class FakeTicker:
        def __init__(self, sym):
            self.info = {"dividendDate": raw}

    monkeypatch.setattr(md, "USE_MOCK", False)
    fake = type("M", (), {"Ticker": FakeTicker})
    monkeypatch.setitem(__import__("sys").modules, "yfinance", fake)
    return md.fetch_pay_dates([("KO", ex_date)])[("KO", ex_date)]


def _ts(iso):
    import datetime as dt

    d = dt.date.fromisoformat(iso)
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp())


def test_a_normal_pay_date_is_accepted(monkeypatch):
    """KO in real life: ex 2026-09-15, pay 2026-10-01."""
    assert _pay_date(monkeypatch, _ts("2026-10-01")) == "2026-10-01"


def test_a_pay_date_before_its_ex_date_is_rejected(monkeypatch):
    """The Swiss case: the ex-date moved on, the pay date did not."""
    assert _pay_date(monkeypatch, _ts("2025-09-20")) is None


def test_a_pay_date_a_whole_quarter_out_is_rejected(monkeypatch):
    """Belongs to the next payment, not the one being accrued."""
    assert _pay_date(monkeypatch, _ts("2026-12-15")) is None


def test_a_missing_pay_date_is_not_invented(monkeypatch):
    """Every London, Tokyo and European listing lands here. The cash then waits
    as cash, which is the specified behaviour: idle money beats a guessed date."""
    assert _pay_date(monkeypatch, None) is None


def test_mock_mode_publishes_no_pay_dates():
    import marketdata as md

    assert md.fetch_pay_dates([("KO", "2026-09-15")]) == {("KO", "2026-09-15"): None}


# --------------------------------------------------- the pending-cash ledger
def test_pending_cash_survives_and_is_cleared_by_the_rebalance(db):
    db.add_dividend_pending("2026-09-15", "KO", 1000.0, "2026-10-01")
    db.add_dividend_pending("2026-09-15", "JNJ", 500.0, None)

    assert db.pending_dividend_cash() == {"KO": 1000.0, "JNJ": 500.0}
    assert len(db.dividend_pending()) == 2

    # Only KO has matured, and only once its pay date has arrived.
    assert db.dividend_pending(matured_on="2026-09-30") == []
    matured = db.dividend_pending(matured_on="2026-10-01")
    assert [r["ticker"] for r in matured] == ["KO"], (
        "a NULL pay date must never mature, however late the session")

    # A rebalance absorbs what has arrived or will never be dated, and keeps
    # what is still to be paid.
    db.add_dividend_pending("2026-12-28", "PG", 700.0, "2027-01-15")
    db.clear_dividend_state("2027-01-04")
    assert db.pending_dividend_cash() == {"PG": 700.0}


def test_an_accrual_is_never_recorded_twice(db):
    db.add_dividend_pending("2026-09-15", "KO", 1000.0, "2026-10-01")
    db.add_dividend_pending("2026-09-15", "KO", 1000.0, "2026-10-01")
    assert db.pending_dividend_cash() == {"KO": 1000.0}


def test_an_older_database_gets_its_current_period_recorded(db):
    db.save_index_state({"KO": 100, "AAPL": 50}, {"USD": 12.5})
    db.set_meta("inception_date", "2026-08-13")
    with db.conn() as c:
        c.execute("DELETE FROM index_periods")
        c.execute("DELETE FROM index_period_cash")
    db.init()
    [p] = db.index_periods()
    assert p["start"] == "2026-08-13"
    assert p["holdings"] == {"KO": 100, "AAPL": 50} and p["cash"] == {"USD": 12.5}
    db.init()
    assert len(db.index_periods()) == 1, "idempotent"

