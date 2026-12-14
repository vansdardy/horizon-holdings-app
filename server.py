# -*- coding: utf-8 -*-
"""
Local backend for the Buffett-style 78-stock portfolio dashboard.

Run:  python server.py           -> http://127.0.0.1:8000
Env:  MARKETDATA_MOCK=1          -> use deterministic fake prices (testing only)
      PORTFOLIO_DB=/path/to.db   -> override DB location
      FETCH_HOUR=18              -> local hour for the daily fetch (default 18)
"""
import os
import re
import sys
import math
from contextlib import asynccontextmanager
import datetime as dt
import threading
import time
import traceback

# Force UTF-8 for our own output before anything else runs, rather than trust
# PYTHONIOENCODING alone. desktop/main.js sets that env var when it spawns this
# process, and that is necessary — but it is not sufficient. A user reported a
# crash on Windows with a non-UTF-8 system locale: "UnicodeEncodeError:
# 'charmap' codec can't encode characters ... character maps to <undefined>",
# raised from inside a bundled dependency's own text handling, which reads the
# OS locale codepage directly rather than going through sys.stdout. No print()
# in this codebase contains a character cp1252 cannot represent, so the trigger
# was not ours to fix at the source — but reconfiguring the streams here means
# every later write through them, including a library's, inherits utf-8 too.
#
# This also covers a gap PYTHONIOENCODING alone leaves open: running
# `python server.py` directly, as this project's own README tells developers
# to do, never goes through Electron's spawn() at all, so on a non-UTF-8-locale
# Windows machine it previously had no protection whatsoever.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

import config  # loads .env before anything reads os.environ
import db
import universe as u
import index_engine
import marketdata

# PyInstaller unpacks bundled data files (static/) under sys._MEIPASS, which in
# a --onedir build is the _internal directory — NOT where __file__ resolves for
# a frozen module. Read-only assets come from the bundle; anything written at
# runtime goes next to the database instead (see api_backup).
if config.FROZEN:
    HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
FETCH_HOUR = config.FETCH_HOUR

def _start_scheduler():
    t = threading.Thread(target=_scheduler, daemon=True)
    t.start()
    config.print_summary()
    print(f"[startup] scheduler running (daily fetch at {FETCH_HOUR}:00 local)")
    print(f"[startup] data source: {'MOCK — NOT REAL PRICES' if marketdata.USE_MOCK else 'Yahoo Finance'}")
    print(f"[startup] database: {db.DB_PATH}")
    _idx = _find_index()
    if _idx:
        print(f"[startup] frontend: {_idx}")
    else:
        print(f"[startup] WARNING: index.html not found in "
              f"{os.path.join(STATIC, 'index.html')} or {os.path.join(HERE, 'index.html')} "
              f"— the API works, but the web page will show setup instructions instead")


@asynccontextmanager
async def _lifespan(app):
    _start_scheduler()
    yield


app = FastAPI(title="Portfolio NAV Service", version="1.0", lifespan=_lifespan)

# Allows opening static/index.html directly from disk (file:// sends Origin: null)
# while still refusing arbitrary remote sites. The server binds to 127.0.0.1 only.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^(null|file://.*|https?://(localhost|127\.0\.0\.1)(:\d+)?)$",
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

db.init()


@app.exception_handler(RequestValidationError)
def _validation_handler(request, exc):
    """
    FastAPI echoes the offending input back in its 422 body. If that input is
    inf/NaN the response itself fails to serialize and turns into a confusing 500,
    even though validation worked correctly. Scrub non-finite values so the client
    gets a proper 422.
    """
    def clean(o):
        if isinstance(o, float) and not math.isfinite(o):
            return str(o)
        if isinstance(o, dict):
            return {k: clean(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [clean(v) for v in o]
        return o

    return JSONResponse(status_code=422, content={"detail": clean(exc.errors())})

_fetch_lock = threading.Lock()


# ----------------------------------------------------------------- core job
def run_daily_update(day_offset=0, window=1):
    """
    Fetch -> PERSIST TO DISK -> recompute NAV. Safe to call repeatedly.

    Persistence happens before valuation, so even if the NAV math fails the raw
    market data is already banked. Valuation uses the latest stored close per
    constituent as of each session (standard index practice), which keeps NAV
    correct when an exchange is on holiday instead of pretending a stale quote
    is today's.

    Any sessions inside the fetched window that have no NAV row yet are computed
    in chronological order, so a few days of downtime self-heal rather than
    leaving permanent holes in the track record.
    """
    with _fetch_lock:
        valuation_date, price_rows, fx_rows, div_rows, split_rows = marketdata.fetch(
            day_offset=day_offset, window=window)

        # --- a split changes the basis of the prices about to be stored ---
        # Must run before they are persisted: once Yahoo's adjusted closes have
        # overwritten the archive, nothing remains to compare them against.
        splits_applied = _apply_splits(price_rows, split_rows)

        # --- persist raw market data FIRST ---
        n_p = db.upsert_prices(price_rows)
        n_f = db.upsert_fx(fx_rows)
        db.set_meta("last_fetch_ok", dt.datetime.now().isoformat(timespec="seconds"))
        db.set_meta("data_source", "MOCK" if marketdata.USE_MOCK else "yahoo")
        db.set_meta("last_fetch_error", "")

        # --- which sessions still need a NAV point? ---
        have = db.nav_dates()
        sessions = sorted({r["date"] for r in price_rows})
        inception = db.get_meta("inception_date")

        if not inception:
            # First ever run: seed at the NEWEST session only.
            # Seeding at the oldest bar in the lookback window would try to value
            # a date whose FX bars may not exist yet (FX and equity series do not
            # start on the same day), and backfilling before inception is
            # meaningless anyway — the curve is defined to start at deployment.
            todo = [valuation_date]
        else:
            todo = [d for d in sessions if d not in have and d >= inception]
            if not todo:
                todo = [valuation_date]

        # A pay date costs one request per constituent (Yahoo exposes no series
        # for them), so ask only about dividends this fetch is recording for the
        # first time — a handful on the days there are any, none on most days.
        fresh = sorted({(r["ticker"], r["date"]) for r in div_rows
                        if not db.dividend_paid_on(r["date"], r["ticker"])})
        try:
            pay_dates = marketdata.fetch_pay_dates(fresh)
        except Exception as e:
            # Without a pay date the money waits as cash, which is the same
            # outcome as for the 47 constituents that never publish one.
            print(f"[dividends] pay dates unavailable ({type(e).__name__}: {e})")
            pay_dates = {}

        # Dividends whose ex-date session already has a NAV point. Yahoo
        # publishes some of them days late, and accrual used to happen only
        # while computing a session's NAV — so a payment absent from the feed
        # on the evening it went ex was never booked at all. KO, UNH, AMT and
        # NTR.TO were lost that way in September 2026, about a fifth of the
        # fund's income for the month. Anything still inside the window is
        # booked now, in date order alongside the sessions below so that a
        # rebalance among them sees exactly the income that preceded it.
        late_rows, late_ex = [], []
        if inception:
            in_todo = set(todo)
            late_rows = [r for r in div_rows
                         if r["date"] not in in_todo and r["date"] >= inception]
            late_ex = sorted({r["date"] for r in late_rows})
        restate_from = None

        def book_late(before):
            nonlocal restate_from
            while late_ex and (before is None or late_ex[0] < before):
                ex = late_ex.pop(0)
                try:
                    booked = index_engine.accrue_dividends(ex, late_rows, pay_dates)
                except Exception as e:
                    print(f"[dividends] late {ex}: skipped ({type(e).__name__}: {e})")
                    continue
                for ev in booked:
                    restate_from = _earliest(restate_from, ev["book_date"])

        # A rebalance is a wall the weekly FX revision cannot see past (holdings
        # change there), so the days since the last revision are finalised now,
        # just before it: their rates are final, since this fetch has already
        # re-stored the window.
        year = db.get_meta("last_rebalance_year")
        if inception and year and any(d[:4] != year for d in todo):
            first_new = min(d for d in todo if d[:4] != year)
            before = [d for d in db.nav_dates() if d < first_new]    # a set: no order
            if before:
                _revise_fx(max(before))

        results, backfilled, skipped = [], [], []
        # Every currency except the internal numeraire needs a USD rate; the
        # base/reporting currency needs one too (unless it IS the numeraire).
        need_ccy = [c for c in u.CURRENCIES if c != u.NUMERAIRE]
        if u.BASE_CCY != u.NUMERAIRE and u.BASE_CCY not in need_ccy:
            need_ccy.append(u.BASE_CCY)

        for d in todo:
            book_late(d)
            fx = db.fx_asof(d)
            missing_fx = [c for c in need_ccy if not fx.get(c)]
            if missing_fx:
                # Cannot translate every currency into USD on this date, so any
                # NAV computed here would be wrong. Skip it rather than crash or
                # silently mis-value.
                skipped.append({"date": d, "reason": f"missing FX: {','.join(missing_fx)}"})
                continue

            asof = db.prices_asof(d)
            if not asof:
                skipped.append({"date": d, "reason": "no prices on or before this date"})
                continue

            prices = {t: v["close"] for t, v in asof.items()}
            stale = [t for t, v in asof.items() if v["date"] < d]
            # Accrue anything going ex on this session, and buy shares for
            # anything whose pay date has arrived, BEFORE valuing it — so both
            # the cash and the shares it buys are in this session's NAV rather
            # than appearing a day late.
            try:
                paid = index_engine.apply_dividends(d, prices, fx, div_rows,
                                                    pay_dates)
            except Exception as e:
                # Income must never cost the day its NAV point.
                print(f"[dividends] {d}: skipped ({type(e).__name__}: {e})")
                paid = {"accrued": [], "settled": []}
            # A purchase made at an earlier session's close changes every NAV
            # already published from that session on.
            for st in paid["settled"]:
                if st["settled_date"] < d:
                    restate_from = _earliest(restate_from, st["settled_date"])
            try:
                r = index_engine.update(d, prices, fx)
            except index_engine.StaleValuationError as e:
                skipped.append({"date": d, "reason": str(e)})
                continue
            r["dividends"] = {
                "accrued": [{"ticker": e["ticker"], "gross": e["gross"],
                             "ccy": e["ccy"], "pay_date": e["pay_date"]}
                            for e in paid["accrued"]],
                "settled": [{"ticker": e["ticker"], "ccy": e["ccy"],
                             "price": e["price"],
                             "shares_bought": e["shares_bought"]}
                            for e in paid["settled"]],
            }
            r["stale_constituents"] = len(stale)
            r["stale_tickers"] = sorted(stale)[:10]
            # Persist which constituents were carried over, so a later fetch can
            # find this day again once the archive has filled those gaps in.
            # index_engine.update wrote the row a moment ago without them.
            db.set_nav_staleness(d, sorted(stale))
            results.append(r)
            if d != valuation_date:
                backfilled.append(d)

        book_late(None)
        restated = []
        if restate_from:
            try:
                restated = index_engine.restate_series(restate_from)
            except Exception as e:
                print(f"[dividends] restatement from {restate_from} failed "
                      f"({type(e).__name__}: {e})")

        revised = _revise_partial_navs(need_ccy)

        # Once per database: look back past the window for anything the daily
        # path missed before the fix above existed, and restate the series
        # against the ledger. Retried on the next run if the network fails.
        reconcile = None
        if db.get_meta("history_repair") != "1":
            try:
                reconcile = _repair_history()
                db.set_meta("history_repair", "1")
            except Exception as e:
                print(f"[repair] deferred to the next run ({type(e).__name__}: {e})")

        # Once a week, look back DIVIDEND_SWEEP_DAYS for dividends the 10-day
        # window could not have seen. Japanese companies often set the amount
        # of an interim dividend only with their half-year results, weeks after
        # the record date, and Yahoo adds the payment when the amount is known:
        # Topcon (7741.T) and Nintendo (7974.T) went ex on 2026-09-29 and first
        # appeared in the feed in November, about 1.7M CHF between them. One
        # batched request a week.
        sweep = None
        today = dt.date.today()
        last_sweep = db.get_meta("dividend_sweep_date")
        if inception and (not last_sweep or
                          (today - dt.date.fromisoformat(last_sweep)).days >= 7):
            try:
                since = (today - dt.timedelta(days=DIVIDEND_SWEEP_DAYS)).isoformat()
                sweep = _reconcile_dividends(since)
                db.set_meta("dividend_sweep_date", today.isoformat())
            except Exception as e:
                print(f"[dividends] weekly sweep deferred ({type(e).__name__}: {e})")

        if not results:
            reasons = "; ".join(f"{s['date']}: {s['reason']}" for s in skipped[:4]) or "no sessions returned"
            raise index_engine.StaleValuationError(
                f"no NAV point could be computed. {reasons}")

        out = dict(results[-1])
        out["revised_dates"] = revised
        if splits_applied:
            out["splits_applied"] = splits_applied
        out["restated_dates"] = [c["date"] for c in restated]
        if reconcile is not None:
            out["history_repair"] = reconcile
        if sweep and (sweep.get("booked") or sweep.get("settled")):
            out["dividend_sweep"] = sweep
        out["rows_persisted"] = n_p + n_f
        out["sessions_computed"] = len(results)
        out["backfilled_dates"] = backfilled
        out["skipped_sessions"] = skipped
        out["symbols_missing"] = sorted(set(u.UNIVERSE) - {r["ticker"] for r in price_rows})
        return out


def _earliest(a, b):
    return b if a is None else (a if b is None else min(a, b))


def _reconcile_dividends(since=None, restate=True):
    """
    Find dividends the daily window never booked, book them, settle any whose
    pay date has passed at that session's close, and restate the NAV series.

    Reaches back to `since` (default: when reinvestment began on this database).
    Caller must hold `_fetch_lock`.

    The restatement covers the whole current rebalance period, not just the
    dates touched here: until this release a revision or backfill valued past
    sessions against the dividend book as it stood *on the day it ran*, so a
    past point could carry income that went ex after it. Re-marking every point
    against the ledger as of its own date removes that too. Only points whose
    value moves are rewritten, each stamped `revised_at`.
    """
    inception = db.get_meta("inception_date")
    if not inception:
        return {"skipped": "index not seeded"}
    began = db.get_meta("dividends_since") or db.earliest_dividend_date()
    since = since or began
    upto = db.latest_price_date()
    if not since or not upto:
        return {"skipped": "nothing to reconcile"}
    # Never before reinvestment began on this database. The series before that
    # point was published price-only and kept that way by choice; booking older
    # income would quietly turn it into total return. The weekly sweep's
    # lookback reached 17 pre-feature payments this way in a dry run.
    since = max(since, inception, began or since)

    rows = [r for r in marketdata.fetch_dividends(since) if since <= r["date"] <= upto]
    fresh = sorted({(r["ticker"], r["date"]) for r in rows
                    if not db.dividend_paid_on(r["date"], r["ticker"])})
    pay_dates = marketdata.fetch_pay_dates(fresh) if fresh else {}

    booked = []
    for ex in sorted({d for _, d in fresh}):
        booked += index_engine.accrue_dividends(ex, rows, pay_dates)
    settled = index_engine.settle_dividends(upto)
    # Restate only from the first date this run actually changed. Restating
    # the whole lookback every time would re-mark weeks of points weekly for
    # nothing; the one-time repair restates its full range explicitly.
    touched = [e["book_date"] for e in booked] + [e["settled_date"] for e in settled]
    restated = index_engine.restate_series(min(touched)) if (restate and touched) else []

    return {
        "since": since, "through": upto,
        "booked": [{"ticker": e["ticker"], "ex_date": e["date"], "gross": e["gross"],
                    "ccy": e["ccy"], "pay_date": e["pay_date"]} for e in booked],
        "settled": [{"ticker": e["ticker"], "ex_date": e["date"],
                     "settled_date": e["settled_date"], "price": e["price"],
                     "shares_bought": e["shares_bought"]} for e in settled],
        "restated": restated,
    }


_SPLIT_MIN_SHIFT = 1.2      # a whole history moving by less than this is a revision, not a split


def _snap_ratio(f):
    """The simple fraction p/q nearest `f`, or None if none is close enough."""
    for q in range(1, 21):
        p = round(f * q)
        if p >= 1 and abs(f / (p / q) - 1) < 0.004:
            return p / q
    return None


def _apply_splits(price_rows, split_rows):
    """
    Notice a stock split in this fetch and apply it before anything is stored.

    The signal is Yahoo's own history. Every fetch re-sends the last ten days,
    and a close that has already been archived does not move — except when a
    split makes Yahoo divide the whole series. So for each constituent, the
    re-sent closes are compared with the archived ones; if all of them differ by
    the same factor, and it is a large, simple fraction, the stock has split.

    This catches what Yahoo's split record alone would miss. For Tokyo listings
    Yahoo adjusts the history on the evening BEFORE the first post-split
    session, when the split record is not in the feed yet — that is how the
    8035.T and 8766.T splits of 2026-09-29 reached the archive on Sep 28
    unnoticed. When the record does appear, it confirms the ratio and supplies
    the effective date.
    """
    applied = []
    known = db.splits()
    rows_by_t = {}
    for r in split_rows:
        rows_by_t.setdefault(r["ticker"], []).append(r)

    bars = {}
    for r in price_rows:
        bars.setdefault(r["ticker"], {})[r["date"]] = r["close"]

    for t, series in bars.items():
        newest = max(series)
        past = [d for d in series if d < newest]
        archived = db.closes_on(t, past)
        ks = sorted(archived[d] / series[d] for d in past
                    if d in archived and series[d] > 0)
        if len(ks) < 2:
            continue
        f = ks[len(ks) // 2]
        if not (f >= _SPLIT_MIN_SHIFT or f <= 1 / _SPLIT_MIN_SHIFT):
            continue
        if any(abs(k / f - 1) > 0.005 for k in ks):
            print(f"[splits] {t}: re-sent history moved inconsistently "
                  f"({ks[0]:.4f}..{ks[-1]:.4f}); not treated as a split")
            continue
        ratio = _snap_ratio(f)
        row = next((r for r in rows_by_t.get(t, ())
                    if abs(r["ratio"] / f - 1) < 0.02), None)
        if row:
            ratio = row["ratio"]
        if ratio is None:
            print(f"[splits] {t}: history moved by {f:.4f}, which is not a split "
                  f"ratio; left alone")
            continue
        seq, n, _ = db.apply_split(t, ratio, row["date"] if row else None, newest)
        print(f"[splits] {t}: {ratio:g}-for-1 applied, {n} archived closes rescaled")
        applied.append({"ticker": t, "ratio": ratio,
                        "effective_date": row["date"] if row else None})

    # A split noticed before its record appeared gets its date when it does.
    # A record for a split never noticed at all (an archive already mixed by
    # an older version, or a long gap in fetching) needs the careful repair.
    unexplained = False
    for r in split_rows:
        if any(a["ticker"] == r["ticker"] for a in applied):
            continue
        match = next((k for k in known if k["ticker"] == r["ticker"]
                      and abs(k["ratio"] / r["ratio"] - 1) < 0.02
                      and k["effective_date"] in (None, r["date"])), None)
        if match is None:
            unexplained = True
        elif match["effective_date"] is None:
            db.set_split_effective(match["seq"], r["date"])
    if unexplained:
        inception = db.get_meta("inception_date")
        if inception:
            applied += _repair_splits(inception)
    return applied


def _repair_splits(since):
    """
    Bring every split since `since` into the archive and the holdings, checking
    each archived close against Yahoo's adjusted history so that a bar already
    in the new basis is never divided twice. Returns the splits applied.
    """
    history, split_rows = marketdata.fetch_history(since)
    known = db.splits()
    applied = []
    for r in sorted(split_rows, key=lambda r: r["date"]):
        t = r["ticker"]
        if any(k["ticker"] == t and abs(k["ratio"] / r["ratio"] - 1) < 0.02
               and k["effective_date"] in (None, r["date"]) for k in known):
            continue
        seq, n, left = db.apply_split(t, r["ratio"], r["date"], None,
                                      verify=history.get(t, {}))
        print(f"[splits] {t}: {r['ratio']:g}-for-1 on {r['date']} repaired, "
              f"{n} archived closes rescaled, {left} already in the new basis")
        applied.append({"ticker": t, "ratio": r["ratio"], "effective_date": r["date"],
                        "bars_rescaled": n, "bars_already_adjusted": left})
    return applied


def _repair_history():
    """
    The one-time repair shipped in 1.15.0: splits first, so the archive is in
    one share basis; then dividends the daily window missed; then one
    restatement of the NAV series from the earliest date either touched. Points
    that do not move are not rewritten.
    """
    inception = db.get_meta("inception_date")
    if not inception:
        return {"skipped": "index not seeded"}
    splits = _repair_splits(inception)
    rec = _reconcile_dividends(restate=False)
    starts = [s["effective_date"] for s in splits if s.get("effective_date")]
    if rec.get("since"):
        starts.append(rec["since"])
    rec["splits"] = splits
    rec["restated"] = index_engine.restate_series(min(starts)) if starts else []
    return rec


def _classify_carried(history):
    """
    Split each NAV point's carried-over constituents into those whose market was
    shut that session — the carried close is the final answer — and those still
    waiting on a close that will arrive.

    No holiday calendar: the archive itself says which markets traded. A
    constituent's market was shut when none of the constituents priced on the
    same venue has a bar that day while other venues do. Across 78 names in 12
    venues that is unambiguous wherever a venue has several members. Brussels,
    Copenhagen and Dublin have one each, where "every member missing" is also
    what a single late quote looks like, so for those the constituent must also
    have a later bar: the feed has moved past the day, and that close will never
    arrive.

    Holidays never stopped a NAV being computed — a closed market is valued at
    its last close, which is correct. This only changes what the page claims
    about those points: that they are final, not pending.
    """
    dated = [h for h in history if h.get("stale_tickers")]
    traded = db.tickers_with_bar_on([h["date"] for h in dated])
    latest = db.latest_bar_date_per_ticker() if dated else {}
    venues = u.venues()
    for h in history:
        stale = [t for t in (h.get("stale_tickers") or "").split(",") if t]
        on_day = traded.get(h["date"], set())
        closed, pending = [], []
        for t in stale:
            members = venues.get(u.venue(t), [t]) if t in u.UNIVERSE else [t]
            shut = (not any(m in on_day for m in members)
                    and any(x not in members for x in on_day))
            final = latest.get(t, "") > h["date"]
            (closed if shut and (len(members) >= 2 or final) else pending).append(t)
        h["closed_tickers"] = closed
        h["pending_tickers"] = pending
        h["pending_count"] = len(pending)
    return history


def _revise_partial_navs(need_ccy):
    """
    Recompute NAV points that were written from incomplete data, now that the
    archive has caught up. Returns the dates actually revised.

    The daily fetch pulls a ~10-day window and stores every bar in it, so a
    close Yahoo published late lands in the archive on a subsequent day all by
    itself. Until now nothing noticed: the NAV row for that session had already
    been written, and `todo` skips any date that already has one, so the price
    history quietly corrected itself while the published NAV kept the carried-
    over number forever.

    Two boundaries keep this honest:

      * Never reach back past the last rebalance. Share counts change there, and
        `revalue` marks against the holdings stored *now* — so correcting a day
        on the far side would value it with shares the index did not yet own.
      * Only revise when the day is genuinely better off, i.e. strictly fewer
        carried-over constituents than when it was written. A revision that
        improves nothing is churn, and rewriting a published number for no gain
        is exactly what makes a series untrustworthy.
    """
    rows = db.nav_rows_with_stale()
    if not rows:
        return []

    # The rebalance boundary: the first session of the current rebalance year.
    last_year = db.get_meta("last_rebalance_year")
    floor = f"{last_year}-01-01" if last_year else None

    revised = []
    for row in rows:
        d = row["date"]
        if floor and d < floor:
            continue
        fx = db.fx_asof(d)
        if [c for c in need_ccy if not fx.get(c)]:
            continue
        asof = db.prices_asof(d)
        if not asof:
            continue
        stale_now = sorted(t for t, v in asof.items() if v["date"] < d)
        if len(stale_now) >= (row["stale_count"] or 0):
            continue

        prices = {t: v["close"] for t, v in asof.items()}
        try:
            index_engine.revalue(d, prices, fx, bool(row["rebalanced"]), stale_now)
        except index_engine.StaleValuationError:
            continue
        print(f"[revise] {d}: recomputed with {row['stale_count']} -> "
              f"{len(stale_now)} carried-over prices")
        revised.append(d)
    return revised


def run_fundamentals_update(force=False):
    """
    Refreshes P/E, dividend yield, and beta — but only once per calendar
    quarter (Jan/Apr/Jul/Oct 1), since these move slowly and the per-ticker
    endpoint that provides them is far heavier than the batched price fetch.
    `force=True` bypasses the quarter gate (used by the manual endpoint).
    """
    quarter = marketdata.current_quarter()
    if not force and db.get_meta("last_fundamentals_quarter") == quarter:
        today = dt.date.today().isoformat()
        redo = _fundamentals_fetched_mid_split(today)
        if not redo:
            return {"skipped": True, "quarter": quarter,
                    "reason": "already fetched this quarter"}
        with _fetch_lock:
            rows, failed, flagged = marketdata.fetch_fundamentals(redo)
            n = db.upsert_fundamentals(quarter, today, rows)
        print(f"[fundamentals] refreshed {', '.join(redo)}: last fetched mid-split")
        return {"skipped": False, "quarter": quarter, "as_of": today, "fetched": n,
                "failed": failed, "flagged": flagged, "refreshed_after_split": redo}
    with _fetch_lock:
        rows, failed, flagged = marketdata.fetch_fundamentals(list(u.UNIVERSE.keys()))
        as_of = dt.date.today().isoformat()
        n = db.upsert_fundamentals(quarter, as_of, rows)
        db.set_meta("last_fundamentals_quarter", quarter)
        db.set_meta("last_fundamentals_fetch", as_of)
        db.set_meta("last_fundamentals_failed", ",".join(failed))
        db.set_meta("last_fundamentals_flagged", " | ".join(flagged))
        return {"skipped": False, "quarter": quarter, "as_of": as_of,
                "fetched": n, "failed": failed, "flagged": flagged}


def _revise_fx(through):
    """
    Re-mark every NAV point after the last FX revision, up to `through` and
    beyond, against the archive. Caller holds `_fetch_lock`.

    The first revision on a database starts where dividend reinvestment began:
    the points before it were left as first published, by choice, on 2026-10-17.
    """
    done = db.get_meta("fx_revised_through")
    if done:
        start = (dt.date.fromisoformat(done) + dt.timedelta(days=1)).isoformat()
    else:
        start = db.get_meta("dividends_since") or db.get_meta("inception_date")
    if not start or start > through:
        return []
    changed = index_engine.restate_series(start)
    db.set_meta("fx_revised_through", through)
    return changed


def run_fx_revision(today=None):
    """
    Once a week, correct the week's NAV points with final exchange rates.

    The daily fetch runs at FETCH_HOUR, when the currency market is still
    trading on every weekday but Friday — so a Monday-to-Thursday point is
    valued with a rate that has not finished moving, and the next day's fetch
    overwrites the archive with the final one while the published point keeps
    the provisional figure. Measured on the real series in November 2026: weekday
    points off by up to about 0.5% in CHF, every Friday point exact. The FX
    market closes at 17:00 ET on Friday, so by the Friday evening run every rate
    for the week is final, and one pass fixes the week.

    Runs from the scheduler after the daily update, never from a manual fetch.
    Catches up on the first scheduled run after a missed Friday. Only points
    whose value actually moves are rewritten, each stamped `revised_at`.
    """
    today = today or dt.date.today()
    friday = today - dt.timedelta(days=(today.weekday() - 4) % 7)
    through = friday.isoformat()
    done = db.get_meta("fx_revised_through")
    if done and done >= through:
        return {"skipped": True, "revised_through": done}
    with _fetch_lock:
        changed = _revise_fx(through)
    if changed:
        print(f"[fx] week to {through}: {len(changed)} point(s) corrected with final rates")
    return {"skipped": False, "revised_through": through, "changed": changed}


# How far back the weekly dividend sweep looks; see run_daily_update.
DIVIDEND_SWEEP_DAYS = 120

# Fundamentals fetched this soon after a split are distrusted until refreshed.
SPLIT_SETTLE_DAYS = 21


def _fundamentals_fetched_mid_split(today):
    """
    Constituents whose current fundamentals were fetched within
    SPLIT_SETTLE_DAYS after a split, now that the window has passed.

    Yahoo does not adjust a split's per-share figures all at once. The
    quarterly fetch of 2026-10-01 ran two days after Tokyo Electron's 5-for-1
    and Tokio Marine's 15-for-1 splits, and caught trailing EPS and the
    dividend rate still per OLD share against the new price: 8766.T came out at
    a P/E of 1.9 and 8035.T at 9.4 with a 3.6% yield, against about 50x and
    1.9% once Yahoo caught up. Those numbers would otherwise sit there until the
    next quarter. A split AFTER a fetch is harmless — P/E and yield are ratios
    of figures that were in the same basis when read.
    """
    rows = db.latest_fundamentals()
    out = []
    for s in db.splits():
        start = s["effective_date"] or s["applied_at"][:10]
        r = rows.get(s["ticker"])
        if not r or not r["as_of"]:
            continue
        settled = (dt.date.fromisoformat(start)
                   + dt.timedelta(days=SPLIT_SETTLE_DAYS)).isoformat()
        if start <= r["as_of"] < settled <= today and s["ticker"] not in out:
            out.append(s["ticker"])
    return out


def _scheduler():
    """
    Fires once per day at/after FETCH_HOUR, and catches up if the app was offline.

    Deliberately tracked under its OWN key (`last_scheduled_date`) rather than the
    shared `last_fetch_date`: a manual refresh in the morning must not cancel that
    evening's scheduled run, or the day would be permanently recorded at
    mid-session prices instead of the close.
    """
    consecutive_failures = 0
    while True:
        sleep_for = 600
        try:
            today = dt.date.today().isoformat()
            last = db.get_meta("last_scheduled_date")
            now = dt.datetime.now()
            if last != today and now.hour >= FETCH_HOUR:
                run_daily_update()
                db.set_meta("last_scheduled_date", today)
                db.set_meta("last_fetch_date", today)
                db.set_meta("last_fetch_error", "")
                consecutive_failures = 0
                print(f"[scheduler] daily update done for {today}")

                # Cheap to check every day; the function itself only actually
                # fetches once per calendar quarter (see run_fundamentals_update).
                try:
                    fr = run_fundamentals_update()
                    if not fr["skipped"]:
                        print(f"[scheduler] fundamentals updated for {fr['quarter']}: "
                              f"{fr['fetched']} ok, {len(fr['failed'])} failed, "
                              f"{len(fr.get('flagged', []))} flagged as implausible"
                              + (f" ({', '.join(fr['failed'][:10])})" if fr['failed'] else "")
                              + (f" [flagged: {'; '.join(fr['flagged'][:5])}]" if fr.get('flagged') else ""))
                except Exception as e:
                    # Non-fatal: fundamentals are a slow-moving nice-to-have,
                    # a failure here must never block the daily price/NAV update.
                    print(f"[scheduler] fundamentals update FAILED (non-fatal): {e}")

                # Weekly; returns at once on any day it has nothing to do.
                try:
                    run_fx_revision()
                except Exception as e:
                    print(f"[scheduler] FX revision FAILED (non-fatal): {e}")
        except Exception as e:
            # A failure must not silently retire the scheduler for the rest of
            # the day: back off and retry, and surface the reason in /api/status.
            consecutive_failures += 1
            msg = f"{type(e).__name__}: {e}"
            db.set_meta("last_fetch_error", msg[:500])
            db.set_meta("consecutive_failures", consecutive_failures)
            print(f"[scheduler] attempt {consecutive_failures} FAILED: {msg}")
            if consecutive_failures <= 5:
                sleep_for = min(600, 60 * consecutive_failures)
            else:
                print("[scheduler] repeated failures; check /api/status and "
                      "/api/check_symbols, then POST /api/refresh manually")
        time.sleep(sleep_for)




# ----------------------------------------------------------------- models
class PositionIn(BaseModel):
    ticker: str
    shares: float = Field(ge=0, le=1e12)
    avg_cost: float = Field(ge=0, le=1e12)
    note: str = Field(default="", max_length=500)

    @field_validator("shares", "avg_cost")
    @classmethod
    def _finite(cls, v):
        if not math.isfinite(v):
            raise ValueError("value must be a finite number (NaN/Infinity rejected)")
        return v


class PositionsIn(BaseModel):
    positions: list[PositionIn] = Field(max_length=500)


class CashIn(BaseModel):
    ccy: str
    amount: float = Field(ge=0, le=1e12)

    @field_validator("amount")
    @classmethod
    def _finite_amt(cls, v):
        if not math.isfinite(v):
            raise ValueError("value must be a finite number (NaN/Infinity rejected)")
        return v


class CashListIn(BaseModel):
    cash: list[CashIn] = Field(max_length=20)


# ----------------------------------------------------------------- endpoints
@app.get("/api/fundamentals")
def api_fundamentals():
    """
    P/E, dividend yield, and beta as of the most recent quarterly fetch —
    NOT live. Every row carries its own `quarter` and `as_of` date so the
    frontend can show its actual age rather than implying same-day freshness.
    """
    latest = db.latest_fundamentals()
    last_q = db.get_meta("last_fundamentals_quarter")
    return {
        "rows": latest,
        "quarters_on_file": db.fundamentals_quarters(),
        "current_quarter": marketdata.current_quarter(),
        "last_fetch_quarter": last_q,
        "last_fetch_date": db.get_meta("last_fundamentals_fetch"),
        "last_fetch_failed": [t for t in (db.get_meta("last_fundamentals_failed") or "").split(",") if t],
        "last_fetch_flagged": [t for t in (db.get_meta("last_fundamentals_flagged") or "").split(" | ") if t],
        "up_to_date": last_q == marketdata.current_quarter(),
        "tickers_covered": len(latest),
        "tickers_total": len(u.UNIVERSE),
    }


@app.post("/api/refresh_fundamentals")
def api_refresh_fundamentals(force: bool = False):
    """
    Manual trigger for the quarterly fundamentals fetch. Without `force=true`
    this is a no-op outside the first day of a new quarter — matching the
    scheduler's own gate, so clicking it doesn't cause an off-schedule pull.
    """
    try:
        return {"ok": True, **run_fundamentals_update(force=force)}
    except Exception as e:
        raise HTTPException(500, f"fundamentals fetch failed: {e}")


@app.get("/api/universe")
def api_universe():
    w = u.target_weights()
    return {
        "base_ccy": u.BASE_CCY,
        "shares_outstanding": u.SHARES_OUTSTANDING,
        "initial_nav_base": u.INITIAL_NAV_BASE,
        "holdings": [
            {"ticker": t, "target_weight": w[t], **{k: v[k] for k in
             ("name", "yahoo", "country", "exchange", "ccy", "sector", "industry", "moat", "score",
              "name_en", "industry_en", "moat_en", "country_en", "exchange_en")}}
            for t, v in u.UNIVERSE.items()
        ],
    }


@app.get("/api/status")
def api_status():
    return {
        "data_source": db.get_meta("data_source", "none"),
        "is_mock": marketdata.USE_MOCK,
        "inception_date": db.get_meta("inception_date"),
        "last_fetch_ok": db.get_meta("last_fetch_ok"),
        "last_fetch_date": db.get_meta("last_fetch_date"),
        "last_scheduled_date": db.get_meta("last_scheduled_date"),
        "scheduled_today_done": db.get_meta("last_scheduled_date") == dt.date.today().isoformat(),
        "last_fetch_error": db.get_meta("last_fetch_error") or None,
        "latest_price_date": db.latest_price_date(),
        "nav_points": len(db.nav_history()),
        "fetch_hour": FETCH_HOUR,
        "config": config.effective(),
        "index_base_ccy": db.get_meta("index_base_ccy"),
        "base_ccy_mismatch": (db.get_meta("inception_date") is not None
                              and (db.get_meta("index_base_ccy") or u.NUMERAIRE) != u.BASE_CCY),
        "archive": db.archive_summary(),
        "fundamentals": {
            "current_quarter": marketdata.current_quarter(),
            "last_fetch_quarter": db.get_meta("last_fundamentals_quarter"),
            "last_fetch_date": db.get_meta("last_fundamentals_fetch"),
            "up_to_date": db.get_meta("last_fundamentals_quarter") == marketdata.current_quarter(),
            "tickers_covered": len(db.latest_fundamentals()),
        },
    }


def _past_dividend_books():
    """
    Each completed year's dividend book as it stood when its rebalance absorbed
    it, newest first, rebuilt from the payment ledger — the running totals are
    cleared by every rebalance, so without this a year of reinvestment would
    disappear from the page the morning after.

    A period runs from one rebalance (or the seed) to the next; it is labelled
    with the year it began. Payments carried across the rebalance because their
    pay date fell after it were not absorbed, so they are left out here and
    appear in the new year's book instead.
    """
    reb = db.rebalance_dates()
    dates = sorted(db.nav_dates())
    out = []
    for start, nxt in zip(reb, reb[1:]):
        close = max((d for d in dates if d < nxt), default=None)
        if close is None:
            continue
        shares, cash = index_engine.dividend_book_asof(close)
        _, carried = index_engine.dividend_book_asof(nxt, rebalance_on=nxt)
        prices, fx = db.prices_asof(close), db.fx_asof(close)
        rows, eq_usd, cash_usd = [], 0.0, 0.0
        for t in sorted(set(shares) | set(cash)):
            meta = u.UNIVERSE.get(t)
            if not meta:
                continue
            n = shares.get(t, 0)
            left = cash.get(t, 0.0) - carried.get(t, 0.0)
            if not n and abs(left) < 1e-9:
                continue
            q = prices.get(t)
            try:
                v_usd = index_engine.to_usd(q["close"] * n, meta["ccy"], fx) if (q and n) else 0.0
                c_usd = index_engine.to_usd(left, meta["ccy"], fx) if left else 0.0
            except ValueError:
                v_usd = c_usd = 0.0
            eq_usd += v_usd
            cash_usd += c_usd
            rows.append({"ticker": t, "name": meta["name"], "name_en": meta["name_en"],
                         "ccy": meta["ccy"], "shares": n, "cash": left,
                         "value_base": index_engine.to_base(v_usd, fx) if n else None})
        if not rows:
            continue
        rows.sort(key=lambda r: -(r["value_base"] or 0))
        out.append({"period": start[:4], "from": start, "closed": close,
                    "absorbed_on": nxt, "rows": rows,
                    "equity_base": index_engine.to_base(eq_usd, fx),
                    "cash_base": index_engine.to_base(cash_usd, fx)})
    return out[::-1]


@app.get("/api/dividends")
def api_dividends():
    """
    The dividend book: shares bought with reinvested income, the cash not yet
    converted into whole shares, and the payment history behind both.

    Separate from /api/index_holdings on purpose. The main book answers "what
    does the index own"; this one answers "how much of that came from income
    rather than from the original ten billion", which is invisible once the two
    are added together.
    """
    shares, cash = db.load_dividend_state()
    # Two different kinds of cash, and conflating them would hide the thing the
    # user most needs to see: money that is waiting on a pay date (or on a pay
    # date that will never be published) versus money merely too small to buy a
    # whole share.
    awaiting = db.pending_dividend_cash()
    pending_rows = db.dividend_pending()
    asof = db.latest_price_date()
    prices = db.prices_asof(asof) if asof else {}
    fx = db.fx_asof(asof) if asof else {}

    def to_base(amount_usd):
        if amount_usd is None:
            return None
        try:
            return index_engine.to_base(amount_usd, fx)
        except ValueError:
            return None

    rows, equity_usd = [], 0.0
    for t in sorted(set(shares) | set(cash) | set(awaiting)):
        meta = u.UNIVERSE.get(t)
        if meta is None:
            continue
        n = int(shares.get(t, 0))
        quote = prices.get(t)
        close = quote["close"] if quote else None
        value_local = close * n if (close is not None and n) else None
        value_usd = None
        if value_local is not None:
            try:
                value_usd = index_engine.to_usd(value_local, meta["ccy"], fx)
            except ValueError:
                value_usd = None
        if value_usd:
            equity_usd += value_usd
        rows.append({
            "ticker": t, "name": meta["name"], "name_en": meta["name_en"],
            "ccy": meta["ccy"], "shares": n, "price": close,
            "price_date": quote["date"] if quote else None,
            "value_local": value_local, "value_usd": value_usd,
            "value_base": to_base(value_usd),
            "cash_remainder": cash.get(t, 0.0),
            "cash_awaiting": awaiting.get(t, 0.0),
        })

    def in_usd(by_ticker):
        total = 0.0
        for t, amount in by_ticker.items():
            meta = u.UNIVERSE.get(t)
            if not meta or not amount:
                continue
            try:
                total += index_engine.to_usd(amount, meta["ccy"], fx)
            except ValueError:
                pass
        return total

    remainder_usd = in_usd(cash)
    awaiting_usd = in_usd(awaiting)
    cash_usd = remainder_usd + awaiting_usd

    events = db.dividend_events()
    rebalances = db.rebalance_dates()
    for e in events:
        # A payment never paid by the time of the next rebalance is not lost:
        # its cash went into that rebalance with the rest of the book. Saying so
        # keeps the history from showing it as "awaiting" forever.
        if not e["settled_date"]:
            booked = e.get("book_date") or e["date"]
            e["absorbed_on"] = next(
                (r for r in rebalances
                 if r >= booked and (not e["pay_date"] or e["pay_date"] <= r)), None)
        meta = u.UNIVERSE.get(e["ticker"]) or {}
        e["name"] = meta.get("name")
        e["name_en"] = meta.get("name_en")
        try:
            e["gross_base"] = to_base(index_engine.to_usd(e["gross"], e["ccy"], fx))
        except ValueError:
            e["gross_base"] = None

    nav = db.nav_history()
    nav_usd = nav[-1]["nav_usd"] if nav else 0.0
    return {
        "as_of": asof,
        "base_ccy": u.BASE_CCY,
        "holdings": rows,
        "events": events,
        "current_period": (db.last_rebalance_on_or_before("9999-12-31") or "")[:4] or None,
        "past_books": _past_dividend_books(),
        "totals": {
            "equity_usd": equity_usd, "cash_usd": cash_usd,
            "equity_base": to_base(equity_usd), "cash_base": to_base(cash_usd),
            "total_base": to_base(equity_usd + cash_usd),
            "share_of_nav": ((equity_usd + cash_usd) / nav_usd) if nav_usd else 0.0,
            # Shares actually bought, as opposed to the whole book. Since cash
            # now includes income accrued but not yet paid, reporting the total
            # under a "bought with income" label would credit the reinvestment
            # with money that has not bought anything.
            "equity_share_of_nav": (equity_usd / nav_usd) if nav_usd else 0.0,
            "n_positions": sum(1 for r in rows if r["shares"]),
            "n_payments": len(events),
            "gross_base_total": sum(e["gross_base"] or 0 for e in events),
            "remainder_base": to_base(remainder_usd),
            "awaiting_base": to_base(awaiting_usd),
            "n_awaiting": len(pending_rows),
            # Accruals that will never settle on their own, because the listing
            # publishes no pay date. They are released by the annual rebalance.
            "n_no_pay_date": sum(1 for r in pending_rows if not r["pay_date"]),
            "next_pay_date": min((r["pay_date"] for r in pending_rows
                                  if r["pay_date"]), default=None),
        },
    }


@app.post("/api/dividends/reconcile")
def api_dividends_reconcile(since: str = None):
    """
    Book dividends the daily window missed, reaching back to `since`
    (YYYY-MM-DD; default: when reinvestment began on this database), settle any
    whose pay date has passed, and restate the NAV series against the ledger.
    Safe to repeat: nothing already booked is booked again.
    """
    if since is not None:
        try:
            dt.date.fromisoformat(since)
        except ValueError:
            raise HTTPException(400, "since must be YYYY-MM-DD")
    with _fetch_lock:
        return _reconcile_dividends(since)


@app.post("/api/revise")
def api_revise():
    """
    Recompute every NAV point that was written from incomplete data, using
    whatever the price archive holds now.

    Normally this happens by itself at the end of each daily fetch, so this
    exists for the case where you know the archive has caught up and would
    rather not wait for the next scheduled run. It is safe to call repeatedly:
    a point is only rewritten when strictly fewer of its constituents are
    carried over than when it was last written, so calling it twice does
    nothing the second time.

    It will not reach back past the last rebalance — see index_engine.revalue.
    """
    need_ccy = [c for c in u.CURRENCIES if c != u.NUMERAIRE]
    if u.BASE_CCY != u.NUMERAIRE and u.BASE_CCY not in need_ccy:
        need_ccy.append(u.BASE_CCY)
    try:
        with _fetch_lock:
            revised = _revise_partial_navs(need_ccy)
    except Exception as e:
        raise HTTPException(500, f"revision failed: {e}")
    remaining = db.nav_rows_with_stale()
    return {"ok": True, "revised": revised,
            "still_partial": [{"date": r["date"], "stale_count": r["stale_count"],
                               "tickers": (r["stale_tickers"] or "").split(",")}
                              for r in remaining]}


@app.post("/api/refresh")
def api_refresh(day_offset: int = 0, window: int = 1):
    """Manual trigger. Useful on first run so you don't wait for the scheduler."""
    if day_offset != 0 and not marketdata.USE_MOCK:
        raise HTTPException(400, "day_offset is only available in MARKETDATA_MOCK=1 mode; "
                                 "real market history cannot be time-shifted")
    if not (1 <= window <= 30):
        raise HTTPException(400, "window must be between 1 and 30")
    try:
        r = run_daily_update(day_offset=day_offset, window=window)
        db.set_meta("last_fetch_date", dt.date.today().isoformat())
        return {"ok": True, **r}
    except index_engine.StaleValuationError as e:
        db.set_meta("last_fetch_error", str(e))
        raise HTTPException(409, str(e))
    except Exception as e:
        db.set_meta("last_fetch_error", str(e))
        raise HTTPException(500, f"fetch failed: {e}")


@app.get("/api/index_holdings")
def api_index_holdings():
    """
    The index's actual book: how many shares of each constituent it holds, and
    the cash left over in each currency.

    This exists to make NAV checkable rather than merely reported. The index buys
    whole shares only, so every position leaves a residual that stays as cash in
    the currency it was left in — and those two things together, marked at the
    latest close, are the whole of NAV. Publishing the ledger means a reader can
    add it up themselves instead of trusting the total.

    Valuation deliberately mirrors index_engine._mark rather than reimplementing
    it: same forward-filled prices (`prices_asof`), same FX, same USD numeraire.
    A second, subtly different valuation here would produce numbers that almost
    agree with the NAV series, which is worse than none.
    """
    holdings, cash = db.load_index_state()
    asof = db.latest_price_date()

    if not holdings or not asof:
        return {"seeded": False, "as_of": asof, "base_ccy": u.BASE_CCY,
                "holdings": [], "cash": [], "unpriced": [], "totals": {}}

    prices = db.prices_asof(asof)
    fx = db.fx_asof(asof)
    weights = u.target_weights()

    def to_base(amount_usd):
        """None rather than an exception: a missing base rate must not 500 the
        whole ledger, it just means the base-currency column cannot be filled."""
        if amount_usd is None:
            return None
        try:
            return index_engine.to_base(amount_usd, fx)
        except ValueError:
            return None

    rows, equity_usd, unpriced = [], 0.0, []
    for t, n in sorted(holdings.items()):
        meta = u.UNIVERSE.get(t)
        if meta is None:
            # A ticker the universe no longer carries. _mark ignores these too;
            # the next rebalance rebuilds holdings from the current universe.
            continue
        quote = prices.get(t)
        close = quote["close"] if quote else None
        value_local = close * n if close is not None else None
        value_usd = None
        if value_local is not None:
            try:
                value_usd = index_engine.to_usd(value_local, meta["ccy"], fx)
            except ValueError:
                value_usd = None
        if n and value_usd is None:
            unpriced.append(t)
        if value_usd:
            equity_usd += value_usd
        rows.append({
            "ticker": t,
            "name": meta["name"], "name_en": meta["name_en"],
            "country": meta["country"], "country_en": meta["country_en"],
            "ccy": meta["ccy"],
            "shares": n,
            "price": close,
            "price_date": quote["date"] if quote else None,
            "value_local": value_local,
            "value_usd": value_usd,
            "value_base": to_base(value_usd),
            "target_weight": weights.get(t, 0.0),
        })

    cash_rows, cash_usd = [], 0.0
    for ccy, amount in sorted(cash.items()):
        try:
            amount_usd = index_engine.to_usd(amount, ccy, fx)
        except ValueError:
            amount_usd = None
        if amount_usd:
            cash_usd += amount_usd
        cash_rows.append({"ccy": ccy, "amount": amount, "amount_usd": amount_usd,
                          "amount_base": to_base(amount_usd)})

    nav_usd = equity_usd + cash_usd
    for r in rows:
        r["actual_weight"] = (r["value_usd"] / nav_usd) if (r["value_usd"] and nav_usd) else 0.0

    nav_base = to_base(nav_usd)
    shares_out = u.SHARES_OUTSTANDING

    # A database migrated out of pence carries one visible scar: its GBP cash
    # pool is far bigger than buying whole shares should leave, because it was
    # filled by rounding down in hundred-times steps. Nothing is wrong with the
    # number — those are real pounds and the NAV counts them — but it is not the
    # number a correct allocation would have produced, so the page says so until
    # the next rebalance reinvests it.
    #
    # Measured, not flagged. The first version of this asked a meta key that the
    # migration set — which meant it could only ever be raised on a database that
    # had not already been migrated, so every user who took the previous release
    # promptly got the fix and never got the explanation. The condition is
    # directly observable, so observe it: buying whole shares leaves a residual
    # between zero and one share's price, making half the sum of the prices the
    # expected pool. Real pools land within a factor of two of that (every other
    # currency here sits between 0.5x and 1.7x); the pence bug leaves about 90x.
    # Ten times is far outside honest variation and far below the symptom.
    #
    # Deriving it also removes the need to clear anything: after a rebalance the
    # pool is rebuilt from scratch and the ratio falls back to about one, so the
    # notice disappears because the condition did, not because a flag was reset.
    cash_notice = None
    pence_names = [t for t in u.pence_quoted() if prices.get(t)]
    if pence_names:
        typical = sum(prices[t]["close"] for t in pence_names) / 2.0
        actual = cash.get("GBP", 0.0)
        if typical > 0 and actual > 10.0 * typical:
            excess_usd = None
            try:
                excess_usd = index_engine.to_usd(actual - typical, "GBP", fx)
            except ValueError:
                pass
            cash_notice = {
                "reason": "gbx_migration",
                "ccy": "GBP",
                "amount": actual,
                "typical": typical,
                "excess": actual - typical,
                "ratio": actual / typical,
                "excess_pct_of_nav": (excess_usd / nav_usd) if (excess_usd and nav_usd) else 0.0,
                "clears_on": "next annual rebalance",
            }

    return {
        "seeded": True,
        "cash_notice": cash_notice,
        "as_of": asof,
        "base_ccy": u.BASE_CCY,
        "numeraire": u.NUMERAIRE,
        "shares_outstanding": shares_out,
        "holdings": rows,
        "cash": cash_rows,
        "unpriced": unpriced,
        "totals": {
            "equity_usd": equity_usd, "cash_usd": cash_usd, "nav_usd": nav_usd,
            "equity_base": to_base(equity_usd), "cash_base": to_base(cash_usd),
            "nav_base": nav_base,
            "cash_pct": (cash_usd / nav_usd) if nav_usd else 0.0,
            "nav_per_share": (nav_usd / shares_out) if shares_out else None,
            "nav_per_share_base": (nav_base / shares_out) if (nav_base and shares_out) else None,
            "n_holdings": sum(1 for r in rows if r["shares"]),
        },
    }


# Currencies the NAV chart can be shown in, besides the fund's own. A display
# lens only: the fund's denomination and everything stored stay as they are.
DISPLAY_CCYS = ("USD", "EUR", "GBP", "JPY", "CAD")


def _display_ccys():
    return [u.BASE_CCY] + [c for c in DISPLAY_CCYS if c != u.BASE_CCY]


@app.get("/api/nav")
def api_nav():
    pd = db.price_dates()
    hist = _classify_carried(db.nav_history())
    # Each day's rate for every display currency, aligned with `history`, so
    # the page converts nav_usd itself. Archive rates, i.e. final after Friday.
    rates = index_engine._ffill(db.all_fx(), [h["date"] for h in hist])
    ccys = _display_ccys()
    return {
        "history": hist,
        "display": {"ccys": ccys,
                    "fx": {c: [r.get(c) for r in rates] for c in ccys if c != u.NUMERAIRE}},
        "stats": index_engine.stats(),
        "archive_range": {"first": pd[0], "last": pd[-1]} if pd else None,
    }


@app.get("/api/nav/regions")
def api_nav_regions(ccy: str = None):
    """The NAV split into North America, Europe and Asia; see index_engine.region_series."""
    if ccy is not None and ccy not in _display_ccys():
        raise HTTPException(400, f"ccy must be one of {', '.join(_display_ccys())}")
    return index_engine.region_series(ccy)


@app.get("/api/prices")
def api_prices():
    return {"latest": db.latest_prices_with_change(), "fx": db.latest_fx()}


@app.get("/api/positions")
def api_positions():
    """User positions joined with live prices, target weights, and drift."""
    prices = db.latest_prices()
    fx = db.latest_fx()
    pos = db.get_user_positions()
    cash = db.get_user_cash()
    weights = u.target_weights()

    rows, total_mv, total_cost = [], 0.0, 0.0
    for t, meta in u.UNIVERSE.items():
        p = pos.get(t, {})
        # defensive: never trust stored numbers blindly (hand-edited DB, older rows)
        shares = float(p.get("shares") or 0)
        avg_cost = float(p.get("avg_cost") or 0)
        if not math.isfinite(shares) or shares < 0:
            shares = 0.0
        if not math.isfinite(avg_cost) or avg_cost < 0:
            avg_cost = 0.0
        px_rec = prices.get(t)
        px = px_rec["close"] if px_rec else None
        ccy = meta["ccy"]

        mv_local = (px * shares) if (px is not None) else None
        cost_local = avg_cost * shares
        mv_usd = index_engine.to_usd(mv_local, ccy, fx) if mv_local is not None else None
        cost_usd = index_engine.to_usd(cost_local, ccy, fx) if cost_local else 0.0

        if mv_usd:
            total_mv += mv_usd
        total_cost += cost_usd or 0.0

        rows.append({
            "ticker": t, "name": meta["name"], "ccy": ccy, "country": meta["country"],
            "name_en": meta["name_en"], "country_en": meta["country_en"],
            "sector": meta["sector"], "target_weight": weights[t],
            "shares": shares, "avg_cost": avg_cost, "price": px,
            "price_date": px_rec["date"] if px_rec else None,
            "mv_local": mv_local, "cost_local": cost_local,
            "mv_usd": mv_usd, "cost_usd": cost_usd,
            "pnl_local": (mv_local - cost_local) if (mv_local is not None and shares) else None,
            "pnl_usd": (mv_usd - cost_usd) if (mv_usd is not None and shares) else None,
            "note": p.get("note", ""),
        })

    # ---- cash ----
    cash_rows, total_cash = [], 0.0
    for ccy, amt in sorted(cash.items()):
        if not amt:
            continue
        usd = index_engine.to_usd(float(amt), ccy, fx) if ccy != u.NUMERAIRE else float(amt)
        total_cash += usd
        cash_rows.append({"ccy": ccy, "amount": float(amt), "amount_usd": usd})

    # Two different denominators, because they answer different questions:
    #   invested_mv  -> "how do my holdings compare with the target weights"
    #   deployable   -> "if I also put my cash to work, what would I buy"
    invested_mv = total_mv
    deployable = total_mv + total_cash

    for r in rows:
        r["actual_weight"] = (r["mv_usd"] / invested_mv) if (invested_mv and r["mv_usd"]) else 0.0
        r["drift"] = r["actual_weight"] - r["target_weight"]
        r["target_mv_usd"] = invested_mv * r["target_weight"]
        gap_usd = r["target_mv_usd"] - (r["mv_usd"] or 0.0)
        r["gap_usd"] = gap_usd
        # same calculation, but sized against the portfolio including cash
        gap_usd_cash = deployable * r["target_weight"] - (r["mv_usd"] or 0.0)
        r["gap_usd_with_cash"] = gap_usd_cash
        if r["price"]:
            r["gap_shares"] = index_engine.from_usd(gap_usd, r["ccy"], fx) / r["price"]
            r["gap_shares_with_cash"] = index_engine.from_usd(gap_usd_cash, r["ccy"], fx) / r["price"]
        else:
            r["gap_shares"] = None
            r["gap_shares_with_cash"] = None
        r["pnl_pct"] = (r["pnl_usd"] / r["cost_usd"]) if (r.get("cost_usd") and r.get("pnl_usd") is not None) else None

    # usd_per_unit for EVERY supported currency, so the page can report in any
    # of them rather than only the two that were hardcoded before.
    rates = {u.NUMERAIRE: 1.0}
    rates.update({c: v for c, v in fx.items() if v})

    return {
        "rows": rows,
        "totals": {
            "market_value_usd": total_mv,
            "cash_usd": total_cash,
            "total_value_usd": total_mv + total_cash,
            "cash_pct": (total_cash / (total_mv + total_cash)) if (total_mv + total_cash) else 0.0,
            "cost_usd": total_cost,
            "pnl_usd": total_mv - total_cost,
            "pnl_pct": ((total_mv - total_cost) / total_cost) if total_cost else None,
            "positions_held": sum(1 for r in rows if r["shares"] > 0),
            "fx": rates,
            "base_ccy": u.BASE_CCY,
            "currencies": [c for c in config.SUPPORTED_CCY if c in rates],
        },
        "cash": cash_rows,
    }


@app.post("/api/positions")
def api_save_positions(payload: PositionsIn):
    known = set(u.UNIVERSE)
    for p in payload.positions:
        if p.ticker not in known:
            raise HTTPException(400, f"unknown ticker: {p.ticker}")
    for p in payload.positions:
        if p.shares == 0 and p.avg_cost == 0:
            db.delete_user_position(p.ticker)
        else:
            db.set_user_position(p.ticker, p.shares, p.avg_cost, p.note)
    return {"ok": True, "saved": len(payload.positions)}


@app.get("/api/check_symbols")
def api_check_symbols():
    """
    Probe every constituent (and FX pair) against the data source and report
    which symbols resolve. Run this first on a new install — a retired symbol
    like Roche's retired ROG.SW is otherwise only found when a fetch fails.
    """
    if marketdata.USE_MOCK:
        return {"mock": True, "note": "MARKETDATA_MOCK=1 — nothing is being checked against Yahoo"}
    try:
        import yfinance as yf
    except ImportError:
        raise HTTPException(500, "yfinance not installed")

    syms, _ = u.yahoo_symbols_with_alts()
    fx_syms = list(u.FX_PAIRS.values())
    data = yf.download(syms + fx_syms, period="5d", interval="1d",
                       auto_adjust=False, progress=False, group_by="ticker", threads=True)

    def ok(sym):
        try:
            return not data[sym]["Close"].dropna().empty
        except Exception:
            return False

    resolved, unresolved = {}, []
    for t in u.UNIVERSE:
        hit = next((s for s in u.all_symbols_for(t) if ok(s)), None)
        if hit:
            resolved[t] = {"symbol": hit,
                           "used_fallback": hit != u.UNIVERSE[t]["yahoo"]}
        else:
            unresolved.append({"ticker": t, "tried": u.all_symbols_for(t),
                               "name": u.UNIVERSE[t]["name"]})

    fx_ok = {c: ok(s) for c, s in u.FX_PAIRS.items()}
    return {
        "constituents_total": len(u.UNIVERSE),
        "constituents_ok": len(resolved),
        "using_fallback": {t: v["symbol"] for t, v in resolved.items() if v["used_fallback"]},
        "unresolved": unresolved,
        "fx_ok": fx_ok,
        "fx_missing": [c for c, v in fx_ok.items() if not v],
        "healthy": not unresolved and all(fx_ok.values()),
    }


@app.post("/api/reset_index")
def api_reset_index(confirm: bool = False):
    """
    Re-seed the model index from scratch (needed after changing BASE_CCY).
    Market data and user positions are preserved.
    """
    if not confirm:
        raise HTTPException(400, "pass ?confirm=true — this deletes the NAV series "
                                 "(market data and positions are kept)")
    db.reset_index()
    return {"ok": True, "note": f"index cleared; next refresh re-seeds at "
                                f"50.00 {u.BASE_CCY} per share"}


@app.get("/api/nav/simulate")
def api_nav_simulate(inception: str, end: str = None):
    """
    Re-run the index from a different inception date using the archived prices.

    This is a real re-run (whole-share allocation at that date's prices, annual
    rebalances on that schedule), not a rescaling of the live curve — so it
    answers "what if I had started then" honestly. It writes nothing.
    """
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", inception or ""):
        raise HTTPException(400, "inception must be YYYY-MM-DD")
    if end and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
        raise HTTPException(400, "end must be YYYY-MM-DD")

    dates = db.price_dates(start=inception)
    if end:
        dates = [d for d in dates if d <= end]
    if not dates:
        avail = db.price_dates()
        raise HTTPException(400,
            "no archived prices on or after that date"
            + (f"; archive covers {avail[0]} → {avail[-1]}" if avail else " (archive is empty)"))

    series = index_engine.simulate(dates, db.prices_asof, db.fx_asof)
    if not series:
        raise HTTPException(400, "could not value any session from that date "
                                 "(missing FX or prices in the archive)")
    start, last = series[0]["nav_per_share"], series[-1]["nav_per_share"]
    days = len(series)
    stats = {
        "points": days,
        "inception": series[0]["date"],
        "as_of": series[-1]["date"],
        "base_ccy": u.BASE_CCY,
        "start_nav_per_share": start,
        "nav_per_share": last,
        "total_return": (last / start - 1) if start else 0.0,
    }
    if days > 2:
        nps = [p["nav_per_share"] for p in series]
        rets = [nps[i] / nps[i - 1] - 1 for i in range(1, len(nps))]
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1) if len(rets) > 1 else 0.0
        stats["vol_ann"] = math.sqrt(var) * math.sqrt(252)
        peak, mdd = nps[0], 0.0
        for v in nps:
            peak = max(peak, v)
            mdd = min(mdd, v / peak - 1)
        stats["max_drawdown"] = mdd
        if days > 20 and start > 0:
            stats["annualized"] = (last / start) ** (252 / days) - 1
    return {"history": series, "stats": stats, "simulated": True}


@app.get("/api/archive")
def api_archive():
    """Proof that the daily fetches are actually on disk, and how much."""
    return db.archive_summary()


@app.post("/api/backup")
def api_backup(dest: str = None):
    """
    Consistent snapshot via SQLite's online backup API.

    Use this instead of `cp portfolio.db` while the service is running: in WAL
    mode a plain copy can omit committed transactions still sitting in the -wal
    file.
    """
    # Deliberately not HERE: when frozen that is the read-only bundle. Backups
    # land next to the database, which is writable by definition.
    #
    # Named to the second, never just the date. A date-only name meant a second
    # backup on the same day silently replaced the first — which on 2026-10-17
    # destroyed the only snapshot taken before a repair, an hour after it was
    # made. A backup that can be overwritten by the next backup is not one.
    if not dest:
        folder = os.path.dirname(db.DB_PATH) or "."
        stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        dest = os.path.join(folder, f"portfolio_backup_{stamp}.db")
        n = 2
        while os.path.exists(dest):
            dest = os.path.join(folder, f"portfolio_backup_{stamp}_{n}.db")
            n += 1
    try:
        db.backup_to(dest)
        return {"ok": True, "path": dest, "bytes": os.path.getsize(dest)}
    except Exception as e:
        raise HTTPException(500, f"backup failed: {e}")


@app.get("/api/backup.db")
def api_backup_download():
    """Download a consistent snapshot straight from the browser."""
    import tempfile
    tmp = os.path.join(tempfile.gettempdir(),
                       f"portfolio_snapshot_{dt.date.today().isoformat()}.db")
    db.backup_to(tmp)
    return FileResponse(tmp, media_type="application/octet-stream",
                        filename=os.path.basename(tmp))


@app.get("/api/price_history")
def api_price_history(ticker: str = None, start: str = None, end: str = None, limit: int = 2000):
    if ticker and ticker not in u.UNIVERSE:
        raise HTTPException(400, f"unknown ticker: {ticker}")
    return {
        "summary": db.archive_summary(),
        "prices": db.price_history(ticker=ticker, start=start, end=end, limit=limit),
    }


@app.get("/api/price_history.csv")
def api_price_history_csv(start: str = None, end: str = None):
    """Long-format CSV of the entire stored archive."""
    import io, csv
    rows = db.price_history(start=start, end=end)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "ticker", "close", "ccy"])
    for r in rows:
        w.writerow([r["date"], r["ticker"], r["close"],
                    u.UNIVERSE.get(r["ticker"], {}).get("ccy", "")])
    return Response(buf.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="price_archive_{dt.date.today()}.csv"'})


@app.post("/api/cash")
def api_save_cash(payload: CashListIn):
    known = set(config.SUPPORTED_CCY)
    for c in payload.cash:
        if c.ccy.upper() not in known:
            raise HTTPException(400, f"unsupported currency: {c.ccy}")
    for c in payload.cash:
        db.set_user_cash(c.ccy.upper(), c.amount)
    return {"ok": True, "saved": len(payload.cash)}


@app.get("/api/export")
def api_export():
    """Everything on disk, as plain JSON, so there is never any lock-in."""
    return {
        "exported_at": dt.datetime.now().isoformat(timespec="seconds"),
        "archive": db.archive_summary(),
        "positions": db.get_user_positions(),
        "nav_history": db.nav_history(),
        "price_history": db.price_history(),
        "fx_history": db.fx_history(),
    }


# ----------------------------------------------------------------- static
def _find_index():
    """
    Locate the frontend page.

    Paths are resolved from this file's own location (never the working
    directory) so the service behaves the same when launched by Task Scheduler,
    systemd, or a shortcut, where the cwd is somewhere unrelated.

    Both layouts are accepted because files are often downloaded flat:
        <app>/static/index.html   (intended)
        <app>/index.html          (flat download)
    """
    for p in (os.path.join(STATIC, "index.html"), os.path.join(HERE, "index.html")):
        if os.path.isfile(p):
            return p
    return None


_MISSING_PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>index.html 未找到</title>
<style>body{{font-family:system-ui,sans-serif;background:#0B0F14;color:#E9E5D8;
padding:48px;line-height:1.7;max-width:820px;margin:0 auto}}
h1{{color:#C9A24B;font-size:22px}}code{{font-family:ui-monospace,monospace;
background:#151C26;border:1px solid #262E3A;padding:2px 6px;color:#4FA89B}}
pre{{background:#151C26;border:1px solid #262E3A;padding:16px;overflow:auto}}
.ok{{color:#4FA89B}}</style></head><body>
<h1>找不到前端页面 index.html</h1>
<p>后端本身<span class="ok">运行正常</span> —— 所有 API 都可用,比如
<a href="/api/status" style="color:#C9A24B">/api/status</a>、
<a href="/docs" style="color:#C9A24B">/docs</a>。缺的只是这个页面文件。</p>
<p>已在这两个位置查找过,都不存在:</p>
<pre>{p1}
{p2}</pre>
<p>把 <code>index.html</code> 放到上面任一位置即可(推荐放进 <code>static</code> 子文件夹),
然后刷新本页 —— <b>不需要重启服务</b>。</p>
<p>Windows PowerShell 建立子文件夹并移动:</p>
<pre>New-Item -ItemType Directory -Force -Path "{here}\\static"
Move-Item "{here}\\index.html" "{here}\\static\\index.html"</pre>
</body></html>"""


# The build guide ships with the app so it can be read offline, from inside the
# window, rather than living only on someone's website.
#
# NOT mounted at /docs — FastAPI already serves its interactive API reference
# there, and silently shadowing it would cost a genuinely useful debugging tool.
#
# The file is authored without <!doctype>/<html>/<body> because it is also
# published as a standalone artifact that supplies its own wrapper. Serving the
# fragment raw would drop the browser into quirks mode, so the shell is added
# here. Concatenated rather than %-formatted: the document is full of CSS
# braces, which any format-string approach would try to interpret.
_GUIDE_FILE = os.path.join(HERE, "docs", "building-this-app.html")

_GUIDE_HEAD = ('<!DOCTYPE html>\n<html lang="en" data-theme="dark">\n<head>'
               '<meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width, initial-scale=1">'
               '</head>\n<body>\n')
_GUIDE_TAIL = "\n</body>\n</html>"


@app.get("/guide", include_in_schema=False)
def guide():
    """The 'how this was built' document, rendered inside the app."""
    if not os.path.isfile(_GUIDE_FILE):
        return HTMLResponse(
            "<h1>构建文档未随本版本一起打包</h1>"
            "<p>The build guide was not bundled with this build. "
            f"Expected it at:<br><code>{_GUIDE_FILE}</code></p>",
            status_code=404)
    with open(_GUIDE_FILE, encoding="utf-8") as f:
        return HTMLResponse(_GUIDE_HEAD + f.read() + _GUIDE_TAIL)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


@app.get("/")
def root():
    p = _find_index()
    if p is None:
        return HTMLResponse(_MISSING_PAGE.format(
            p1=os.path.join(STATIC, "index.html"),
            p2=os.path.join(HERE, "index.html"),
            here=HERE), status_code=200)
    return FileResponse(p)


# index.html references its vendored assets relatively, as `vendor/...`, so that
# the same tag resolves both when the page is served at / and when it is opened
# directly from disk. Serving them at /vendor is what makes the former work.
_VENDOR = os.path.join(STATIC, "vendor")
if os.path.isdir(_VENDOR):
    app.mount("/vendor", StaticFiles(directory=_VENDOR), name="vendor")

# Same relative-path trick as /vendor, for the page's own extracted logic.
_LIB = os.path.join(STATIC, "lib")
if os.path.isdir(_LIB):
    app.mount("/lib", StaticFiles(directory=_LIB), name="lib")

if os.path.isdir(STATIC):
    app.mount("/static", StaticFiles(directory=STATIC), name="static")


if __name__ == "__main__":
    # A frozen bundle has no fork: anything that spawns a process re-executes the
    # whole executable, which without this guard becomes recursive self-launching.
    # Nothing here spawns processes today; the guard is one line and the failure
    # mode is a fork bomb, so it is not worth leaving to chance.
    import multiprocessing
    multiprocessing.freeze_support()

    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=config.PORT)
