# -*- coding: utf-8 -*-
"""
The index mechanics.

These are the tests that matter most in this project. Everything else can be
re-derived from the price archive; a NAV series that is quietly wrong cannot,
because nobody notices until the number has been believed for months.
"""
import math

import pytest

import index_engine as eng
import universe as u


# --------------------------------------------------------------- conversion
def test_numeraire_needs_no_rate(fx):
    assert eng.to_usd(100.0, u.NUMERAIRE, fx) == 100.0
    assert eng.from_usd(100.0, u.NUMERAIRE, fx) == 100.0


def test_conversion_round_trips():
    fx = {"CHF": 1.25}
    assert eng.from_usd(eng.to_usd(80.0, "CHF", fx), "CHF", fx) == pytest.approx(80.0)


def test_missing_rate_is_an_error_not_a_guess(fx):
    """A missing rate must never be treated as 1.0 — that silently mis-values."""
    with pytest.raises(ValueError, match="missing FX"):
        eng.to_usd(100.0, "CHF", {})


# --------------------------------------------------------------- allocation
def test_allocation_buys_whole_shares_only(fx, prices):
    holdings, _ = eng._allocate(1_000_000.0, prices, fx)
    assert holdings, "expected some holdings"
    for ticker, n in holdings.items():
        assert isinstance(n, int), f"{ticker} got a fractional share count"


def test_allocation_residual_is_kept_as_cash(fx, prices):
    """Nothing may be lost to rounding: shares + cash must equal what went in."""
    nav = 1_000_000.0
    holdings, cash = eng._allocate(nav, prices, fx)

    equity = sum(prices[t] * n for t, n in holdings.items())   # all prices are 1 USD-equivalent
    residual = sum(cash.values())
    assert equity + residual == pytest.approx(nav, rel=1e-9)


def test_allocation_respects_target_weights(fx, prices):
    """A score-6 name should get roughly twice a score-3 name."""
    holdings, _ = eng._allocate(10_000_000.0, prices, fx)
    weights = u.target_weights()
    big = max(u.UNIVERSE, key=lambda t: u.UNIVERSE[t]["score"])
    small = min(u.UNIVERSE, key=lambda t: u.UNIVERSE[t]["score"])
    ratio_held = holdings[big] / holdings[small]
    ratio_target = weights[big] / weights[small]
    assert ratio_held == pytest.approx(ratio_target, rel=0.02)


def test_unpriced_constituents_are_renormalised_away(fx, prices):
    """
    A name with no price is dropped and the rest are scaled up to fill the gap.
    Without this the portfolio would silently sit partly in cash and understate
    its own return.
    """
    dropped = next(iter(prices))
    partial = {t: p for t, p in prices.items() if t != dropped}

    holdings, cash = eng._allocate(1_000_000.0, partial, fx)
    assert dropped not in holdings

    equity = sum(partial[t] * n for t, n in holdings.items())
    assert equity + sum(cash.values()) == pytest.approx(1_000_000.0, rel=1e-9)


def test_allocation_without_any_prices_is_refused(fx):
    with pytest.raises(ValueError, match="no priced constituents"):
        eng._allocate(1000.0, {}, fx)


# --------------------------------------------------------------- valuation
def test_mark_reports_unpriced_held_positions(fx, prices):
    holdings, cash = eng._allocate(1_000_000.0, prices, fx)
    held = next(t for t, n in holdings.items() if n > 0)

    _, _, unpriced = eng._mark(holdings, cash, {t: p for t, p in prices.items() if t != held}, fx)
    assert held in unpriced


def test_mark_ignores_tickers_that_left_the_universe(fx, prices):
    """Stored state can name a constituent that no longer exists; that must not crash."""
    equity, cash_usd, unpriced = eng._mark({"DELISTED-XYZ": 100}, {}, prices, fx)
    assert equity == 0.0 and unpriced == []


# --------------------------------------------------------------- seeding
def test_seeds_at_exactly_fifty_per_share(db, fx, prices):
    result = eng.update("2026-01-05", prices, fx)
    assert result["nav_per_share"] == pytest.approx(50.0, rel=1e-9)
    assert result["rebalanced"] is True
    assert result["base_ccy"] == u.BASE_CCY


def test_seeding_records_its_currency(db, fx, prices):
    eng.update("2026-01-05", prices, fx)
    assert db.get_meta("index_base_ccy") == u.BASE_CCY
    assert db.get_meta("inception_date") == "2026-01-05"


def test_update_is_idempotent(db, fx, prices):
    """Re-running the same day must not double-count or drift."""
    first = eng.update("2026-01-05", prices, fx)
    second = eng.update("2026-01-05", prices, fx)
    assert first["nav_usd"] == pytest.approx(second["nav_usd"])
    assert len(db.nav_history()) == 1


# ------------------------------------------------- the refusal that matters
def test_refuses_to_write_nav_when_a_held_position_is_unpriced(db, fx, prices):
    """
    The single most important behaviour in the application.

    Valuing a held position at zero understates NAV in a way that looks like a
    real market move. One missing price was measured at a phantom -2.17% day.
    A gap in the record is recoverable; a wrong number is not.
    """
    eng.update("2026-01-05", prices, fx)

    holdings, _ = db.load_index_state()
    held = next(t for t, n in holdings.items() if n > 0)
    missing = {t: p for t, p in prices.items() if t != held}

    with pytest.raises(eng.StaleValuationError) as excinfo:
        eng.update("2026-01-06", missing, fx)

    assert held in str(excinfo.value), "the error must name the offending ticker"
    assert len(db.nav_history()) == 1, "no NAV row may be written for the failed day"


def test_refuses_to_change_denomination_midway(db, fx, prices, monkeypatch):
    """A NAV series that switches currency is two incomparable series glued together."""
    eng.update("2026-01-05", prices, fx)
    monkeypatch.setattr(u, "BASE_CCY", "USD" if u.BASE_CCY != "USD" else "EUR")

    with pytest.raises(eng.StaleValuationError, match="seeded in"):
        eng.update("2026-01-06", prices, fx)


def test_reset_clears_the_index_but_keeps_market_data(db, fx, prices):
    db.upsert_prices([{"date": "2026-01-05", "ticker": "AAPL", "close": 1.0}])
    db.set_user_position("AAPL", 10, 100.0)
    eng.update("2026-01-05", prices, fx)

    db.reset_index()

    assert db.nav_history() == []
    assert db.get_meta("inception_date") is None
    assert db.price_history(), "price archive must survive a reset"
    assert "AAPL" in db.get_user_positions(), "user positions must survive a reset"


# --------------------------------------------------------------- rebalance
def test_rebalances_on_the_first_session_of_a_new_year(db, fx, prices):
    eng.update("2026-12-30", prices, fx)
    same_year = eng.update("2026-12-31", prices, fx)
    assert same_year["rebalanced"] is False

    new_year = eng.update("2027-01-04", prices, fx)
    assert new_year["rebalanced"] is True


# --------------------------------------------------------------- statistics
def test_stats_are_empty_without_history(db):
    assert eng.stats() == {"points": 0}


def test_total_return_tracks_price_moves(db, fx, prices):
    eng.update("2026-01-05", prices, fx)
    doubled = {t: p * 2 for t, p in prices.items()}
    eng.update("2026-01-06", doubled, fx)

    s = eng.stats()
    assert s["points"] == 2
    # Not exactly 100%: whole-share rounding leaves cash behind, which does not
    # double. Slightly under is the correct answer, and pinning it down is how a
    # regression in the cash handling would be noticed.
    assert 0.90 < s["total_return"] < 1.00


def test_simulate_touches_no_stored_state(db, fx, prices):
    eng.update("2026-01-05", prices, fx)
    before = db.nav_history()

    series = eng.simulate(
        ["2026-01-05", "2026-01-06"],
        lambda d: {t: {"close": p, "date": d} for t, p in prices.items()},
        lambda d: fx,
    )

    assert len(series) == 2
    assert series[0]["nav_per_share"] == pytest.approx(50.0, rel=1e-9)
    assert db.nav_history() == before, "simulation must not write anything"


# ------------------------------------------------------------------ dividends
# Reinvested income is kept in its own book so its contribution stays visible,
# it compounds because the shares it buys earn dividends themselves, and the
# annual rebalance absorbs it.
#
# The rule these tests exist to protect: the cash is credited on the EX-DATE
# (the price gaps down that morning, so the value is real from then) but it buys
# shares only on the PAY DATE, at the close of that session as stored in the
# price archive. Money that has not arrived cannot buy anything.

def _div(ticker, date, per_share):
    return [{"ticker": ticker, "date": date, "per_share": per_share}]


def _pay(ticker, ex_date, pay_date):
    return {(ticker, ex_date): pay_date}


def _archive(db, date, price=10.0, skip=()):
    """Store a close for every constituent on `date`, and FX at 1.0, as the
    daily fetch does. Restatement reads both back from the archive."""
    db.upsert_prices([{"ticker": t, "close": price, "date": date}
                      for t in u.UNIVERSE if t not in skip])
    db.upsert_fx([{"ccy": c, "rate": 1.0, "date": date}
                  for c in u.CURRENCIES if c != u.NUMERAIRE])


def _nav(db, date):
    return [h for h in db.nav_history() if h["date"] == date][0]


def test_the_ex_date_credits_cash_and_buys_nothing(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)          # seed
    held = db.load_index_state()[0]["KO"]
    assert held > 0

    r = ie.apply_dividends("2026-06-02", prices, fx,
                           _div("KO", "2026-06-02", 1.0),
                           _pay("KO", "2026-06-02", "2026-06-19"))

    assert len(r["accrued"]) == 1 and r["settled"] == []
    e = r["accrued"][0]
    assert e["shares_held"] == held
    assert e["gross"] == pytest.approx(held * 1.0)
    assert e["shares_bought"] == 0, "nothing may be bought before the cash arrives"
    assert e["pay_date"] == "2026-06-19"
    assert db.load_dividend_state()[0] == {}, "no shares on the ex-date"
    assert db.pending_dividend_cash()["KO"] == pytest.approx(held * 1.0)


def test_accrued_cash_is_in_nav_before_it_is_paid(db, fx, prices):
    """The reason accrual happens on the ex-date at all: the price gaps down
    that morning, so leaving the money out would show a dip that never happened."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    before = _nav(db, "2026-06-01")["nav_usd"]
    held = db.load_index_state()[0]["KO"]

    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-19"))
    r = ie.update("2026-06-02", prices, fx)

    assert r["dividend_equity_usd"] == 0, "no shares yet"
    assert r["dividend_cash_usd"] == pytest.approx(held * 1.0)
    assert r["nav_usd"] == pytest.approx(before + held * 1.0)


def test_the_pay_date_buys_at_that_sessions_archived_close(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    held = db.load_index_state()[0]["KO"]
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-19"))
    _archive(db, "2026-06-19", 20.0)      # the price doubled by the pay date

    st = ie.apply_dividends("2026-06-19", prices, fx, [], None)["settled"][0]

    assert st["price"] == 20.0 and st["settled_date"] == "2026-06-19"
    assert st["shares_bought"] == int(held * 1.0 // 20.0)
    assert db.load_dividend_state()[0]["KO"] == st["shares_bought"]
    assert db.pending_dividend_cash() == {}


def test_a_late_run_still_buys_at_the_pay_date_close(db, fx, prices):
    """The purchase price must not depend on when the job happens to run. A
    settlement made days late, or for a dividend recorded late, still buys at
    the close of the session the money arrived in."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-19"))
    _archive(db, "2026-06-19", 20.0)
    _archive(db, "2026-06-24", 40.0)

    st = ie.apply_dividends("2026-06-24", prices, fx, [], None)["settled"][0]
    assert st["settled_date"] == "2026-06-19" and st["price"] == 20.0


def test_a_pay_date_on_a_closed_day_settles_at_the_next_close(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-22"))
    _archive(db, "2026-06-22", 10.0, skip={"KO"})     # KO's market shut that day
    _archive(db, "2026-06-23", 12.0)

    assert ie.apply_dividends("2026-06-22", prices, fx, [], None)["settled"] == []
    st = ie.apply_dividends("2026-06-23", prices, fx, [], None)["settled"][0]
    assert st["settled_date"] == "2026-06-23" and st["price"] == 12.0


def test_a_close_not_yet_archived_makes_the_payment_wait(db, fx, prices):
    """Buying at a carried-over price would be a guess about a day not seen yet."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-19"))

    assert ie.apply_dividends("2026-06-19", prices, fx, [], None)["settled"] == []
    assert db.pending_dividend_cash().get("KO", 0) > 0
    _archive(db, "2026-06-19")
    assert len(ie.apply_dividends("2026-06-19", prices, fx, [], None)["settled"]) == 1


def test_without_a_pay_date_the_cash_waits_indefinitely(db, fx, prices):
    """As specified: idle cash is preferable to shares bought on a guessed date."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    held = db.load_index_state()[0]["KO"]
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", None))
    for day in ("2026-06-19", "2026-09-01", "2026-12-31"):
        _archive(db, day)
        assert ie.apply_dividends(day, prices, fx, [], None)["settled"] == []

    assert db.load_dividend_state()[0] == {}
    assert db.pending_dividend_cash()["KO"] == pytest.approx(held * 1.0)


def test_dividend_shares_earn_dividends_too(db, fx, prices):
    """The compounding the separate book exists to make visible."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    main = db.load_index_state()[0]["KO"]
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-19"))
    _archive(db, "2026-06-19")
    bought = ie.apply_dividends("2026-06-19", prices, fx, [], None)["settled"][0]["shares_bought"]
    assert bought > 0

    second = ie.apply_dividends("2026-09-02", prices, fx,
                                _div("KO", "2026-09-02", 1.0),
                                _pay("KO", "2026-09-02", "2026-09-18"))["accrued"][0]
    assert second["shares_held"] == main + bought


def test_the_same_dividend_is_never_accrued_twice(db, fx, prices):
    """A ten-day fetch window sees the same ex-date on many consecutive days."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    rows, pays = _div("KO", "2026-06-02", 1.0), _pay("KO", "2026-06-02", "2026-06-19")
    first = ie.apply_dividends("2026-06-02", prices, fx, rows, pays)
    again = ie.apply_dividends("2026-06-02", prices, fx, rows, pays)

    assert len(first["accrued"]) == 1 and again["accrued"] == []
    held = db.load_index_state()[0]["KO"]
    assert db.pending_dividend_cash()["KO"] == pytest.approx(held * 1.0)


def test_the_same_dividend_is_never_settled_twice(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-19"))
    _archive(db, "2026-06-19")
    _archive(db, "2026-06-22")
    first = ie.apply_dividends("2026-06-19", prices, fx, [], None)["settled"]
    again = ie.apply_dividends("2026-06-22", prices, fx, [], None)["settled"]

    assert again == []
    assert db.load_dividend_state()[0]["KO"] == first[0]["shares_bought"]


def test_dividend_shares_count_towards_nav(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    before = _nav(db, "2026-06-01")["nav_usd"]
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-03"))
    _archive(db, "2026-06-03")
    ie.apply_dividends("2026-06-03", prices, fx, [], None)
    r = ie.update("2026-06-03", prices, fx)

    assert r["dividend_equity_usd"] > 0
    assert r["nav_usd"] > before


def test_the_rebalance_absorbs_the_dividend_book(db, fx, prices):
    """As requested: the dividend portfolio is emptied at the rebalance and its
    shares go back into the pot with everything else."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-03"))
    _archive(db, "2026-06-03")
    ie.apply_dividends("2026-06-03", prices, fx, [], None)
    assert db.load_dividend_state()[0].get("KO", 0) > 0
    before = ie.update("2026-06-03", prices, fx)["nav_usd"]

    r = ie.update("2027-01-04", prices, fx)
    assert r["rebalanced"] is True
    shares, cash = db.load_dividend_state()
    assert shares == {} and cash == {}
    assert r["dividend_equity_usd"] == 0
    assert r["nav_usd"] == pytest.approx(before, rel=1e-6), (
        "absorbing the book must move the shares, not the value")


def test_the_rebalance_absorbs_cash_still_waiting_on_a_pay_date(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    held = db.load_index_state()[0]["KO"]
    ie.apply_dividends("2026-12-30", prices, fx, _div("KO", "2026-12-30", 1.0),
                       _pay("KO", "2026-12-30", None))
    before = ie.update("2026-12-30", prices, fx)["nav_usd"]
    assert db.pending_dividend_cash()["KO"] == pytest.approx(held * 1.0)

    r = ie.update("2027-01-04", prices, fx)
    assert r["rebalanced"] is True
    assert db.pending_dividend_cash() == {}
    assert r["nav_usd"] == pytest.approx(before, rel=1e-6)
    later = ie.update("2027-01-05", prices, fx)
    assert later["dividend_cash_usd"] == 0, "absorbed income must not be counted twice"


# -------------------------------------------- the ledger, and dates in the past
# Until v1.15 every valuation read the dividend book as it stood *now*. A
# backfilled or revised session therefore carried income that went ex after it
# — the Sep 7 2026 point, revised on Sep 18, picked up a week of later payments.

def test_the_ledger_reproduces_the_running_totals(db, fx, prices):
    """Rebuilding the book from the payment history must agree with the
    running totals exactly, or every past valuation would drift from the
    present one."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-06-02", prices, fx,
                       _div("KO", "2026-06-02", 1.37) + _div("JNJ", "2026-06-02", 0.91),
                       {("KO", "2026-06-02"): "2026-06-19", ("JNJ", "2026-06-02"): None})
    _archive(db, "2026-06-19", 13.0)
    ie.apply_dividends("2026-06-19", prices, fx, [], None)
    ie.apply_dividends("2026-09-02", prices, fx, _div("KO", "2026-09-02", 1.11),
                       _pay("KO", "2026-09-02", "2026-09-18"))
    _archive(db, "2026-09-18", 17.0)
    ie.apply_dividends("2026-09-18", prices, fx, [], None)

    shares, cash = ie.dividend_book_asof("2026-12-31")
    run_shares, run_cash = db.load_dividend_state()
    pending = db.pending_dividend_cash()
    assert shares == run_shares
    for t in set(cash) | set(run_cash) | set(pending):
        assert cash.get(t, 0) == pytest.approx(run_cash.get(t, 0) + pending.get(t, 0), abs=1e-6)


def test_a_backfilled_session_does_not_see_income_booked_after_it(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-06-05", prices, fx, _div("KO", "2026-06-05", 1.0),
                       _pay("KO", "2026-06-05", None))
    r = ie.update("2026-06-03", prices, fx)     # an earlier session, computed later
    assert r["dividend_cash_usd"] == 0


def test_a_revision_does_not_credit_a_past_day_with_later_income(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    original = ie.update("2026-06-03", prices, fx)["nav_usd"]
    ie.apply_dividends("2026-06-05", prices, fx, _div("KO", "2026-06-05", 1.0),
                       _pay("KO", "2026-06-05", None))
    ie.update("2026-06-05", prices, fx)

    again = ie.revalue("2026-06-03", prices, fx, False)["nav_usd"]
    assert again == pytest.approx(original)


def test_a_late_dividend_uses_the_shares_held_on_its_ex_date(db, fx, prices):
    """Shares bought after the ex-date are not entitled to the payment."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    main = db.load_index_state()[0]["KO"]
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-19"))
    _archive(db, "2026-06-19")
    assert ie.apply_dividends("2026-06-19", prices, fx, [], None)["settled"][0]["shares_bought"] > 0

    # Went ex on Jun 10, before that purchase, but only appeared on Jun 25.
    late = ie.accrue_dividends("2026-06-10", _div("KO", "2026-06-10", 0.5),
                               _pay("KO", "2026-06-10", None))[0]
    assert late["shares_held"] == main
    assert late["book_date"] == "2026-06-10"


def test_restating_puts_late_income_into_every_nav_from_its_ex_date(db, fx, prices):
    """The repair for a dividend recorded late: its cash belongs in every NAV
    from the ex-date on, and only those points are rewritten."""
    import index_engine as ie

    for d in ("2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04", "2026-06-05"):
        _archive(db, d)
        ie.update(d, prices, fx)
    before = {h["date"]: h["nav_usd"] for h in db.nav_history()}
    held = db.load_index_state()[0]["KO"]

    ie.accrue_dividends("2026-06-03", _div("KO", "2026-06-03", 1.0),
                        _pay("KO", "2026-06-03", None))
    changed = {c["date"] for c in ie.restate_series("2026-06-03")}

    assert changed == {"2026-06-03", "2026-06-04", "2026-06-05"}
    after = {h["date"]: h for h in db.nav_history()}
    for d in ("2026-06-01", "2026-06-02"):
        assert after[d]["nav_usd"] == before[d] and after[d]["revised_at"] is None
    for d in changed:
        assert after[d]["nav_usd"] == pytest.approx(before[d] + held * 1.0)
        assert after[d]["revised_at"], "a corrected number must say it was corrected"


def test_a_dividend_recorded_after_a_rebalance_uses_the_holdings_before_it(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    pre = db.load_index_state()[0]["KO"]
    moved = dict(prices, KO=25.0)              # the rebalance buys fewer KO
    ie.update("2027-01-04", moved, fx)
    assert db.load_index_state()[0]["KO"] != pre

    late = ie.accrue_dividends("2026-12-30", _div("KO", "2026-12-30", 1.0),
                               _pay("KO", "2026-12-30", None))[0]
    assert late["shares_held"] == pre, "owed on what was held going into the ex-date"
    assert late["book_date"] == "2027-01-05", (
        "the rebalance already redistributed the old book, so the cash joins the new one")


# ------------------------------------------------------------------ splits
# On 2026-09-29 Tokyo Electron split 5-for-1 and Tokio Marine 15-for-1. The
# index kept its old share counts and valued them at the new prices, under-
# stating NAV by 2.2% for three weeks. Everything is now kept in the current
# share basis: a split multiplies the shares and divides the archived closes,
# so every past session is worth exactly what it was.

def test_a_split_leaves_every_past_session_worth_the_same(db, fx, prices):
    import index_engine as ie

    for d in ("2026-09-24", "2026-09-25", "2026-09-28"):
        _archive(db, d)
        ie.update(d, prices, fx)
    held = db.load_index_state()[0]["8035.T"]

    db.apply_split("8035.T", 5.0, "2026-09-29")

    assert db.load_index_state()[0]["8035.T"] == held * 5
    assert db.closes_on("8035.T", ["2026-09-25"])["2026-09-25"] == pytest.approx(2.0)
    assert ie.restate_series("2026-09-24") == [], "the value of no past session moves"


def test_the_repair_only_rescales_closes_still_in_the_old_basis(db):
    """The daily window had already overwritten recent bars with Yahoo's
    adjusted closes. Dividing those again would be as wrong as not dividing
    the older ones."""
    db.upsert_prices([{"ticker": "8035.T", "close": 50650.0, "date": "2026-09-15"},
                      {"ticker": "8035.T", "close": 10338.0, "date": "2026-09-16"},
                      {"ticker": "8035.T", "close": 11505.0, "date": "2026-09-29"}])
    yahoo = {"2026-09-15": 10130.0, "2026-09-16": 10338.0, "2026-09-29": 11505.0}

    _, rescaled, left = db.apply_split("8035.T", 5.0, "2026-09-29", verify=yahoo)

    got = db.closes_on("8035.T", list(yahoo))
    assert (rescaled, left) == (1, 1)
    assert got == {"2026-09-15": pytest.approx(10130.0), "2026-09-16": 10338.0,
                   "2026-09-29": 11505.0}


def test_holdings_bought_after_a_split_are_not_multiplied(db, fx, prices):
    import index_engine as ie

    _archive(db, "2026-10-01")
    ie.update("2026-10-01", prices, fx)          # seeded after the split
    held = db.load_index_state()[0]["8035.T"]

    db.apply_split("8035.T", 5.0, "2026-09-29")
    assert db.load_index_state()[0]["8035.T"] == held


def test_dividend_shares_follow_a_later_split(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-06-02", prices, fx, _div("KO", "2026-06-02", 1.0),
                       _pay("KO", "2026-06-02", "2026-06-19"))
    _archive(db, "2026-06-19")
    bought = ie.apply_dividends("2026-06-19", prices, fx, [], None)["settled"][0]["shares_bought"]

    db.apply_split("KO", 2.0, "2026-07-01")
    ie.apply_dividends("2026-08-03", prices, fx, _div("KO", "2026-08-03", 1.0),
                       _pay("KO", "2026-08-03", "2026-08-20"))
    _archive(db, "2026-08-20", 5.0)
    later = ie.apply_dividends("2026-08-20", prices, fx, [], None)["settled"][0]["shares_bought"]

    assert db.load_dividend_state()[0]["KO"] == bought * 2 + later, (
        "shares bought before the split double; shares bought after it do not")
    assert ie.dividend_book_asof("2026-12-31")[0]["KO"] == bought * 2 + later


def test_a_dividend_on_the_day_of_a_split_is_paid_per_old_share(db, fx, prices):
    """8035.T paid 384 JPY per pre-split share on its split date."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    old = db.load_index_state()[0]["8035.T"]
    db.apply_split("8035.T", 5.0, "2026-09-29")

    e = ie.accrue_dividends("2026-09-29", _div("8035.T", "2026-09-29", 384.0),
                            _pay("8035.T", "2026-09-29", None))[0]
    assert e["shares_held"] == old * 5
    assert e["gross"] == pytest.approx(old * 384.0)


def test_a_fractional_split_keeps_the_exact_share_count(db, fx, prices):
    """3-for-2 turns whole shares into a fraction; truncating would drop value."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    db.save_index_state({"KO": 3}, db.load_index_state()[1])
    db.apply_split("KO", 1.5, "2026-07-01")
    assert db.load_index_state()[0]["KO"] == 4.5


def test_a_payment_due_after_the_rebalance_is_carried_across_it(db, fx, prices):
    """Ex in December, paid in January: not cash on the day of the rebalance, so
    the rebalance must not redistribute it. It stays in NAV as cash waiting, and
    buys the payer's shares on its pay date, in the new book."""
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    held = db.load_index_state()[0]["KO"]
    ie.apply_dividends("2026-12-28", prices, fx, _div("KO", "2026-12-28", 1.0),
                       _pay("KO", "2026-12-28", "2027-01-15"))
    before = ie.update("2026-12-28", prices, fx)["nav_usd"]

    r = ie.update("2027-01-04", prices, fx)
    assert r["rebalanced"] is True
    assert r["nav_usd"] == pytest.approx(before), "carried or not, value is unchanged"
    assert r["dividend_cash_usd"] == pytest.approx(held * 1.0), "still in NAV, as cash waiting"
    assert db.pending_dividend_cash()["KO"] == pytest.approx(held * 1.0), "not absorbed"
    main_after = sum(n * 10.0 for n in db.load_index_state()[0].values())
    assert main_after <= before - held * 1.0 + 1e-6, "the rebalance did not spend it"
    assert ie.revalue("2027-01-04", prices, fx, True)["nav_usd"] == pytest.approx(r["nav_usd"]), (
        "re-marking the rebalance day later must find the same carried cash")

    _archive(db, "2027-01-15")
    st = ie.apply_dividends("2027-01-15", prices, fx, [], None)["settled"][0]
    assert st["settled_date"] == "2027-01-15" and st["shares_bought"] == int(held // 10)
    assert db.load_dividend_state()[0]["KO"] == st["shares_bought"]
    assert ie.update("2027-01-15", prices, fx)["nav_usd"] == pytest.approx(before)
    assert ie.dividend_book_asof("2027-01-20")[0] == db.load_dividend_state()[0]


def test_at_a_rebalance_only_dateless_or_arrived_cash_is_absorbed(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-12-18", prices, fx,
                       _div("KO", "2026-12-18", 1.0) + _div("JNJ", "2026-12-18", 1.0)
                       + _div("PG", "2026-12-18", 1.0),
                       {("KO", "2026-12-18"): None,              # never dated
                        ("JNJ", "2026-12-18"): "2026-12-31",     # arrived, not yet spent
                        ("PG", "2026-12-18"): "2027-01-12"})     # still to come
    _archive(db, "2026-12-31", skip={"JNJ"})                     # so JNJ could not buy yet
    before = ie.update("2026-12-31", prices, fx)["nav_usd"]

    assert ie.update("2027-01-04", prices, fx)["nav_usd"] == pytest.approx(before)
    assert set(db.pending_dividend_cash()) == {"PG"}


def test_a_split_keeps_shares_bought_by_a_carried_payment(db, fx, prices):
    import index_engine as ie

    ie.update("2026-06-01", prices, fx)
    ie.apply_dividends("2026-12-28", prices, fx, _div("KO", "2026-12-28", 1.0),
                       _pay("KO", "2026-12-28", "2027-01-15"))
    ie.update("2027-01-04", prices, fx)
    _archive(db, "2027-01-15")
    bought = ie.apply_dividends("2027-01-15", prices, fx, [], None)["settled"][0]["shares_bought"]

    db.apply_split("KO", 2.0, "2027-02-01")
    assert db.load_dividend_state()[0]["KO"] == bought * 2
    assert ie.dividend_book_asof("2027-02-05")[0]["KO"] == bought * 2


def test_a_change_in_the_base_rate_alone_is_restated(db, fx, prices, monkeypatch):
    """Nothing held in the base currency: the USD value does not move at all,
    only the reported one does. It must still be rewritten."""
    import index_engine as ie
    import universe
    held = {t: v for t, v in prices.items() if universe.UNIVERSE[t]["ccy"] != u.BASE_CCY}
    _archive(db, "2026-06-01")
    ie.update("2026-06-01", prices, fx)
    db.save_index_state({t: n for t, n in db.load_index_state()[0].items() if t in held},
                        db.load_index_state()[1])
    _archive(db, "2026-06-02")
    ie.update("2026-06-02", prices, fx)
    before = [h for h in db.nav_history() if h["date"] == "2026-06-02"][0]
    db.upsert_fx([{"ccy": u.BASE_CCY, "rate": 1.10, "date": "2026-06-02"}])

    changed = ie.restate_series("2026-06-02")
    after = [h for h in db.nav_history() if h["date"] == "2026-06-02"][0]
    assert [c["date"] for c in changed] == ["2026-06-02"]
    assert after["nav_base"] != pytest.approx(before["nav_base"])


# ------------------------------------------------------------------ regions
def test_every_constituent_and_currency_has_a_region():
    counts = {r: sum(1 for t in u.UNIVERSE if u.region(t) == r) for r in u.REGIONS}
    assert counts == {"na": 31, "eu": 39, "asia": 8}
    assert u.region("ARM") == "eu" and u.region("CRH") == "eu", "by where they are based"
    for c in u.CURRENCIES:
        u.region_of_ccy(c)


def _region_days(db, fx, prices, days):
    import index_engine as ie
    for d in days:
        _archive(db, d)
        ie.update(d, prices, fx)


def test_the_regions_add_up_to_the_nav(db, fx, prices):
    import index_engine as ie
    _region_days(db, fx, prices, ["2026-06-01", "2026-06-02"])
    ie.apply_dividends("2026-06-03", prices, fx, _div("KO", "2026-06-03", 1.0),
                       _pay("KO", "2026-06-03", None))
    _region_days(db, fx, prices, ["2026-06-03"])
    out = ie.region_series()
    assert out["dates"] == ["2026-06-01", "2026-06-02", "2026-06-03"]
    assert out["max_gap"] < 1e-9
    for r in u.REGIONS:
        assert out["regions"][r]["level"][0] == pytest.approx(50.0)


def test_a_move_in_one_region_moves_only_that_line(db, fx, prices):
    import index_engine as ie
    _region_days(db, fx, prices, ["2026-06-01"])
    up = {t: (20.0 if u.region(t) == "asia" else 10.0) for t in prices}
    db.upsert_prices([{"ticker": t, "close": up[t], "date": "2026-06-02"} for t in up])
    db.upsert_fx([{"ccy": c, "rate": 1.0, "date": "2026-06-02"} for c in fx])
    ie.update("2026-06-02", up, fx)
    lv = {r: ie.region_series()["regions"][r]["level"] for r in u.REGIONS}
    assert lv["na"][1] == pytest.approx(50.0) and lv["eu"][1] == pytest.approx(50.0)
    assert lv["asia"][1] == pytest.approx(100.0, rel=0.01), "Asia doubled, give or take its cash"


def test_a_dividend_is_income_for_the_payers_region(db, fx, prices):
    import index_engine as ie
    _region_days(db, fx, prices, ["2026-06-01"])
    ie.apply_dividends("2026-06-02", prices, fx, _div("ARM", "2026-06-02", 1.0),
                       _pay("ARM", "2026-06-02", None))
    _region_days(db, fx, prices, ["2026-06-02"])
    lv = {r: ie.region_series()["regions"][r]["level"][1] for r in u.REGIONS}
    assert lv["eu"] > 50.0, "ARM trades in New York but is a UK company"
    assert lv["na"] == pytest.approx(50.0)


def test_the_rebalance_does_not_step_any_regional_line(db, fx, prices):
    """It moves money between regions; that is a change in weight, not a return."""
    import index_engine as ie
    _region_days(db, fx, prices, ["2026-06-01"])
    tilted = {t: (12.0 if u.region(t) == "na" else 10.0) for t in prices}
    db.upsert_prices([{"ticker": t, "close": tilted[t], "date": "2026-12-31"} for t in tilted])
    db.upsert_fx([{"ccy": c, "rate": 1.0, "date": "2026-12-31"} for c in fx])
    ie.update("2026-12-31", tilted, fx)
    db.upsert_prices([{"ticker": t, "close": tilted[t], "date": "2027-01-04"} for t in tilted])
    db.upsert_fx([{"ccy": c, "rate": 1.0, "date": "2027-01-04"} for c in fx])
    assert ie.update("2027-01-04", tilted, fx)["rebalanced"] is True

    out = ie.region_series()
    i = out["dates"].index("2027-01-04")
    for r in u.REGIONS:
        lv = out["regions"][r]["level"]
        assert lv[i] == pytest.approx(lv[i - 1]), f"{r} stepped at the rebalance"
    na_w = [out["regions"]["na"]["value"][k] / sum(out["regions"][r]["value"][k]
            for r in u.REGIONS) for k in (i - 1, i)]
    assert na_w[1] < na_w[0], "but North America's weight came back down"
    assert out["max_gap"] < 1e-9


def test_a_split_does_not_move_a_regional_line(db, fx, prices):
    import index_engine as ie
    _region_days(db, fx, prices, ["2026-09-25", "2026-09-28"])
    before = ie.region_series()["regions"]["asia"]["level"][-1]
    db.apply_split("8035.T", 5.0, "2026-09-29")
    assert ie.region_series()["regions"]["asia"]["level"][-1] == pytest.approx(before)
    assert ie.region_series()["max_gap"] < 1e-9


def test_regional_lines_move_with_the_reporting_currency_like_the_fund(db, fx, prices):
    """The reporting currency halves against the dollar and no price moves.
    North America, with nothing priced in francs, exactly doubles in francs; the
    Swiss holdings do not, so the fund rises less, and the regions weighted by
    value must reproduce the fund's move exactly."""
    import index_engine as ie
    _region_days(db, fx, prices, ["2026-06-01"])
    db.upsert_prices([{"ticker": t, "close": 10.0, "date": "2026-06-02"} for t in prices])
    weak = dict(fx, **{u.BASE_CCY: fx[u.BASE_CCY] / 2})
    db.upsert_fx([{"ccy": c, "rate": weak[c], "date": "2026-06-02"} for c in weak])
    ie.update("2026-06-02", prices, db.fx_asof("2026-06-02"))
    fund = [h["nav_per_share"] for h in db.nav_history()]
    out = ie.region_series()
    R = out["regions"]
    ratio = {r: R[r]["level"][1] / R[r]["level"][0] for r in u.REGIONS}
    assert ratio["na"] == pytest.approx(2.0)
    w0 = {r: R[r]["value"][0] for r in u.REGIONS}
    weighted = sum(w0[r] * ratio[r] for r in u.REGIONS) / sum(w0.values())
    assert weighted == pytest.approx(fund[1] / fund[0], rel=1e-9)


def test_regions_in_a_display_currency(db, fx, prices):
    """In USD, a fall in the franc moves nothing priced in dollars: North
    America's line stays flat, and the regions add up to the NAV in USD."""
    import index_engine as ie
    _region_days(db, fx, prices, ["2026-06-01"])
    db.upsert_prices([{"ticker": t, "close": 10.0, "date": "2026-06-02"} for t in prices])
    weak = dict(fx, **{u.BASE_CCY: fx[u.BASE_CCY] / 2})
    db.upsert_fx([{"ccy": c, "rate": weak[c], "date": "2026-06-02"} for c in weak])
    ie.update("2026-06-02", prices, db.fx_asof("2026-06-02"))
    out = ie.region_series("USD")
    nav = db.nav_history()
    assert out["ccy"] == "USD"
    assert out["regions"]["na"]["level"][0] == pytest.approx(nav[0]["nav_usd"] / u.SHARES_OUTSTANDING)
    assert out["regions"]["na"]["level"][1] == pytest.approx(out["regions"]["na"]["level"][0])
    total = sum(out["regions"][r]["value"][1] for r in u.REGIONS)
    assert total == pytest.approx(nav[1]["nav_usd"])
    assert ie.region_series()["ccy"] == u.BASE_CCY, "the fund's own by default"

