# -*- coding: utf-8 -*-
"""SQLite persistence. Single file DB, no external services required."""
import json
import sqlite3
import os
import datetime as _dt
from contextlib import contextmanager

import config  # loads .env before anything reads os.environ
import universe as u  # quote-unit conventions for the pence migration; imports config itself

DB_PATH = config.DB_PATH

SCHEMA = """
PRAGMA journal_mode=WAL;

-- daily closing price per ticker, in the stock's LOCAL currency
CREATE TABLE IF NOT EXISTS prices (
    date   TEXT NOT NULL,
    ticker TEXT NOT NULL,
    close  REAL NOT NULL,
    PRIMARY KEY (date, ticker)
);

-- daily FX: usd_per_unit = USD value of 1 unit of ccy
CREATE TABLE IF NOT EXISTS fx (
    date         TEXT NOT NULL,
    ccy          TEXT NOT NULL,
    usd_per_unit REAL NOT NULL,
    PRIMARY KEY (date, ccy)
);

-- the model index's integer share count (changes only on rebalance)
CREATE TABLE IF NOT EXISTS index_holdings (
    ticker TEXT PRIMARY KEY,
    shares INTEGER NOT NULL
);

-- residual cash per currency held by the model index
CREATE TABLE IF NOT EXISTS index_cash (
    ccy    TEXT PRIMARY KEY,
    amount REAL NOT NULL
);

-- The holdings and cash of each allocation period, from the seed or a
-- rebalance until the next one. index_holdings only ever describes now; this
-- is what lets a past period be valued after a rebalance has replaced it (the
-- regional NAV lines). Share counts are in the basis of `basis_seq`, the last
-- split applied when they were recorded; later splits are applied on reading.
CREATE TABLE IF NOT EXISTS index_periods (
    start     TEXT NOT NULL,
    ticker    TEXT NOT NULL,
    shares    REAL NOT NULL,
    basis_seq INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (start, ticker)
);
CREATE TABLE IF NOT EXISTS index_period_cash (
    start  TEXT NOT NULL,
    ccy    TEXT NOT NULL,
    amount REAL NOT NULL,
    PRIMARY KEY (start, ccy)
);

-- one NAV observation per day
CREATE TABLE IF NOT EXISTS nav_history (
    date          TEXT PRIMARY KEY,
    nav_usd       REAL NOT NULL,
    nav_per_share REAL NOT NULL,
    equity_usd    REAL NOT NULL,
    cash_usd      REAL NOT NULL,
    n_priced      INTEGER NOT NULL,
    rebalanced    INTEGER NOT NULL DEFAULT 0
);

-- the user's REAL positions (this is the part that is actually theirs)
CREATE TABLE IF NOT EXISTS user_positions (
    ticker        TEXT PRIMARY KEY,
    shares        REAL NOT NULL DEFAULT 0,
    avg_cost      REAL NOT NULL DEFAULT 0,   -- per share, in the stock's LOCAL currency
    note          TEXT DEFAULT '',
    updated_at    TEXT
);

-- the user's uncommitted cash, per currency. Cash rarely divides evenly into
-- whole shares, so a real portfolio almost always carries some.
CREATE TABLE IF NOT EXISTS user_cash (
    ccy        TEXT PRIMARY KEY,
    amount     REAL NOT NULL DEFAULT 0,
    updated_at TEXT
);

-- append-only log of user edits, so nothing is silently lost
CREATE TABLE IF NOT EXISTS user_position_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    ticker     TEXT NOT NULL,
    shares     REAL NOT NULL,
    avg_cost   REAL NOT NULL
);

-- quarterly fundamentals snapshot (P/E, dividend yield, beta) per ticker.
-- Unlike prices/fx this is NOT daily: it is fetched once per calendar quarter
-- (Jan/Apr/Jul/Oct 1) because these figures move slowly and the per-ticker
-- Yahoo endpoint that provides them is far heavier and less reliable than the
-- batched price download. `as_of` records the actual fetch date so the page
-- can show its own age honestly rather than implying same-day freshness.
CREATE TABLE IF NOT EXISTS fundamentals (
    quarter   TEXT NOT NULL,   -- 'YYYY-Q1' etc, the quarter this snapshot represents
    ticker    TEXT NOT NULL,
    pe        REAL,
    pe_type   TEXT,            -- 'trailing' | 'forward' | 'computed' | NULL — which P/E this is,
                                -- since trailing and forward can differ by multiples for a
                                -- richly-valued name and must never be shown unlabeled
    div_yield REAL,
    beta      REAL,
    as_of     TEXT NOT NULL,   -- actual date the data was fetched
    PRIMARY KEY (quarter, ticker)
);

-- Shares bought with dividend money, kept apart from the main book so the
-- contribution of reinvested income is visible rather than blended away. They
-- earn dividends themselves, which is what makes the reinvestment compound.
-- Emptied into the main holdings at each annual rebalance.
CREATE TABLE IF NOT EXISTS dividend_holdings (
    ticker TEXT PRIMARY KEY,
    shares INTEGER NOT NULL
);

-- Dividend money not yet converted into whole shares, per constituent, in that
-- constituent's own currency. A payment smaller than one share rolls forward to
-- the next one rather than being lost.
CREATE TABLE IF NOT EXISTS dividend_cash (
    ticker TEXT PRIMARY KEY,
    amount REAL NOT NULL
);

-- Dividend money that has gone ex but has not been paid yet. It is already real
-- value on the ex-date -- the share price gaps down that morning -- so it counts
-- towards NAV from that moment. What it cannot do is buy shares: the cash does
-- not exist until the pay date, and shares can only be bought at the price of
-- the day the money actually arrives.
--
-- A NULL pay_date means Yahoo publishes none for this listing, which is the case
-- for every London, Tokyo and continental European constituent -- 52% of the
-- fund by weight. That cash waits here indefinitely and is absorbed by the annual
-- rebalance. Deliberate: cash sitting idle is honest, whereas buying on a guessed
-- date puts a fabricated share count into the record permanently.
CREATE TABLE IF NOT EXISTS dividend_pending (
    ex_date  TEXT NOT NULL,
    ticker   TEXT NOT NULL,
    amount   REAL NOT NULL,      -- local currency
    pay_date TEXT,
    PRIMARY KEY (ex_date, ticker)
);

-- One row per dividend actually received: the record of where the reinvested
-- shares came from.
CREATE TABLE IF NOT EXISTS dividend_events (
    date          TEXT NOT NULL,      -- ex-dividend date
    ticker        TEXT NOT NULL,
    per_share     REAL NOT NULL,      -- in the listing's local currency
    ccy           TEXT NOT NULL,
    shares_held   INTEGER NOT NULL,   -- main + dividend shares at the time
    gross         REAL NOT NULL,      -- local currency
    price         REAL,               -- close used to reinvest
    shares_bought INTEGER NOT NULL,
    cash_after    REAL NOT NULL,      -- remainder carried to the next payment
    pay_date      TEXT,               -- NULL when the listing does not publish one
    settled_date  TEXT,               -- session the cash actually bought shares
    book_date     TEXT,               -- first session whose NAV carries this cash
    basis_seq     INTEGER,            -- splits.seq in force when the shares were bought
    PRIMARY KEY (date, ticker)
);

-- Stock splits the index has applied. Every share count and every archived
-- close is kept in the CURRENT share basis, the way Yahoo serves prices: on a
-- split the index multiplies its shares by `ratio` and divides that
-- constituent's archived closes by it, so the value at every past date is
-- unchanged and any session can be re-marked from the archive as it stands.
-- `seq` orders the splits; a dividend purchase records the seq in force when it
-- was made, which says which later splits its share count has to pass through.
CREATE TABLE IF NOT EXISTS splits (
    seq            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker         TEXT NOT NULL,
    ratio          REAL NOT NULL,     -- new shares per old share
    effective_date TEXT,              -- first session on the new basis, once Yahoo shows it
    detected_after TEXT,              -- newest bar in the fetch that noticed the change
    applied_at     TEXT NOT NULL,
    bars_rescaled  INTEGER NOT NULL DEFAULT 0
);

-- user's own cash contributions, to track money-weighted context
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    # sqlite3.connect creates the file but not its parent, and the packaged app
    # points DB_PATH at a per-user directory that may not exist yet.
    parent = os.path.dirname(DB_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with conn() as c:
        c.executescript(SCHEMA)
        # Added after first release; ALTER is idempotent-guarded by column check.
        cols = {r["name"] for r in c.execute("PRAGMA table_info(nav_history)")}
        if "nav_base" not in cols:
            c.execute("ALTER TABLE nav_history ADD COLUMN nav_base REAL")
        if "base_ccy" not in cols:
            c.execute("ALTER TABLE nav_history ADD COLUMN base_ccy TEXT")
        fcols = {r["name"] for r in c.execute("PRAGMA table_info(fundamentals)")}
        if fcols and "pe_type" not in fcols:
            c.execute("ALTER TABLE fundamentals ADD COLUMN pe_type TEXT")
        # Which constituents were valued at a carried-over close, per session.
        # Without this there is no way to look back and ask "which of my NAV
        # points were computed from incomplete data" — the answer used to be
        # discarded the moment the fetch response was returned.
        ncols = {r["name"] for r in c.execute("PRAGMA table_info(nav_history)")}
        if "stale_count" not in ncols:
            c.execute("ALTER TABLE nav_history ADD COLUMN stale_count INTEGER DEFAULT 0")
        if "stale_tickers" not in ncols:
            c.execute("ALTER TABLE nav_history ADD COLUMN stale_tickers TEXT")
        if "revised_at" not in ncols:
            c.execute("ALTER TABLE nav_history ADD COLUMN revised_at TEXT")
        # 1.13.0 credited and reinvested on the ex-date in one step, so its
        # dividend_events rows have no notion of when the cash arrived.
        dcols = {r["name"] for r in c.execute("PRAGMA table_info(dividend_events)")}
        if dcols and "pay_date" not in dcols:
            c.execute("ALTER TABLE dividend_events ADD COLUMN pay_date TEXT")
        if dcols and "settled_date" not in dcols:
            c.execute("ALTER TABLE dividend_events ADD COLUMN settled_date TEXT")
            # Anything 1.13.0 already paid DID buy its shares, on the ex-date,
            # under the rule of the day. Leaving settled_date NULL would show
            # those payments as still awaiting cash that arrived long ago.
            c.execute("UPDATE dividend_events SET settled_date=date "
                      "WHERE settled_date IS NULL AND shares_bought > 0")
        # book_date separates "when the money became the fund's" from the
        # ex-date. They are the same except for a dividend recorded only after
        # a rebalance it should have preceded; see index_engine.accrue_dividends.
        dcols = {r["name"] for r in c.execute("PRAGMA table_info(dividend_events)")}
        if dcols and "book_date" not in dcols:
            c.execute("ALTER TABLE dividend_events ADD COLUMN book_date TEXT")
        if dcols:
            c.execute("UPDATE dividend_events SET book_date=date WHERE book_date IS NULL")
        if dcols and "basis_seq" not in dcols:
            c.execute("ALTER TABLE dividend_events ADD COLUMN basis_seq INTEGER")
        # The seed is an allocation and is flagged as one, but a second fetch on
        # inception day used to rewrite the row with the flag cleared - every
        # same-day re-run of update() did. The flag now marks where the dividend
        # ledger restarts, so it has to be right; restore it where it was lost.
        c.execute("UPDATE nav_history SET rebalanced=1 WHERE date=(SELECT value "
                  "FROM meta WHERE key='inception_date') AND rebalanced=0")
        # When reinvestment began on this database, so a reconciliation knows
        # how far back "missed" can mean. The earliest payment on record where
        # there is one; otherwise today, since nothing earlier was ever owed.
        if c.execute("SELECT 1 FROM meta WHERE key='dividends_since'").fetchone() is None:
            first = c.execute("SELECT MIN(date) FROM dividend_events").fetchone()[0]
            _set_meta(c, "dividends_since", first or _dt.date.today().isoformat())
    _migrate_renamed_tickers()
    _migrate_pence_quotes()
    _backfill_index_periods()


PENCE_MIGRATION_KEY = "gbx_normalised"


def _migrate_pence_quotes():
    """
    London prices were stored as Yahoo sends them — in pence — while being
    labelled GBP. Convert the archive to pounds, once.

    The delicate part is that this must not move the NAV series by a single
    penny. The index bought its London shares using the pence price as though it
    were pounds, so it holds a hundredth of the shares it should, and valuing
    that hundredth at the hundred-times price gave the right answer by accident.
    Dividing the prices alone would therefore cut the UK holdings to 1% of their
    value overnight and put a cliff in a record whose entire purpose is to be
    continuous.

    So both sides move together: prices ÷ 100 and share counts × 100. Their
    product — the market value, and so the NAV — is unchanged, while each number
    on its own becomes true. Cash pools are already genuine pounds (the residual
    was computed from a pounds allocation) and are left alone.

    Guarded by a meta flag rather than by inspecting the values, because after it
    has run the prices are indistinguishable from prices that were always right.
    """
    if get_meta(PENCE_MIGRATION_KEY):
        return

    tickers = u.pence_quoted()
    if not tickers:
        set_meta(PENCE_MIGRATION_KEY, "1")
        return

    marks = ",".join("?" * len(tickers))
    with conn() as c:
        rows = c.execute(
            f"SELECT COUNT(*) n FROM prices WHERE ticker IN ({marks})", tickers).fetchone()["n"]
        held = c.execute(
            f"SELECT COUNT(*) n FROM index_holdings WHERE ticker IN ({marks})", tickers).fetchone()["n"]

    if rows or held:
        # This rewrites price history in place, and there is no undo. Take a
        # copy first: the migration is arithmetically reversible, but only if
        # the original is still around to compare against.
        try:
            stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            dest = os.path.join(os.path.dirname(DB_PATH) or ".",
                                f"portfolio-before-gbx-{stamp}.db")
            backup_to(dest)
            print(f"[migrate] backed up to {dest} before rescaling")
        except Exception as e:      # a failed backup must not block the fix
            print(f"[migrate] WARNING: could not back up before rescaling: {e}")

    with conn() as c:
        if rows or held:
            c.execute(
                f"UPDATE prices SET close = close / 100.0 WHERE ticker IN ({marks})", tickers)
            c.execute(
                f"UPDATE index_holdings SET shares = shares * 100 WHERE ticker IN ({marks})", tickers)
            # Cash pools are NOT rescaled — they were always real pounds. The
            # GBP one is left oversized, and the page detects that by measuring
            # it rather than by being told; see the cash_notice block in
            # server.api_index_holdings for why a flag was the wrong mechanism.
            print(f"[migrate] GBX->GBP: {rows} price rows scaled, {held} holdings rescaled "
                  f"({', '.join(tickers)}); NAV unchanged by construction")

    set_meta(PENCE_MIGRATION_KEY, "1")


# Internal ticker keys that were renamed after data may already have been stored.
# Old rows must be carried over, otherwise saved positions and price history are
# silently orphaned (and stale keys in index_holdings crash valuation).
TICKER_RENAMES = {
    "ROG.SW": "RO.SW",   # Roche: old Yahoo symbol retired; SIX registered share is RO
}


def _migrate_renamed_tickers():
    moved = {}
    with conn() as c:
        for old, new in TICKER_RENAMES.items():
            hit = False
            for table, col in (("prices", "ticker"), ("index_holdings", "ticker"),
                               ("index_periods", "ticker"),
                               ("user_positions", "ticker"), ("user_position_log", "ticker")):
                n = c.execute(f"SELECT COUNT(*) n FROM {table} WHERE {col}=?", (old,)).fetchone()["n"]
                if not n:
                    continue
                hit = True
                # A row for the new key may already exist (unique/PK collision):
                # keep the newer data and drop the stale duplicate.
                if table in ("prices",):
                    c.execute("DELETE FROM prices WHERE ticker=? AND date IN "
                              "(SELECT date FROM prices WHERE ticker=?)", (old, new))
                else:
                    c.execute(f"DELETE FROM {table} WHERE {col}=? AND EXISTS "
                              f"(SELECT 1 FROM {table} t2 WHERE t2.{col}=?)", (old, new))
                c.execute(f"UPDATE {table} SET {col}=? WHERE {col}=?", (new, old))
                moved[f"{table}.{old}->{new}"] = n
            if hit:
                print(f"[db] migrated ticker {old} -> {new}")
    return moved


# ---------- meta ----------
def get_meta(key, default=None):
    with conn() as c:
        r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default


def _set_meta(c, key, value):
    """Write a meta key on an EXISTING cursor.

    Callers already inside a `with conn()` block must use this: set_meta opens
    its own connection, and a second writer against a database that is already
    in a write transaction blocks until it times out.
    """
    c.execute("INSERT INTO meta(key,value) VALUES(?,?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def set_meta(key, value):
    with conn() as c:
        _set_meta(c, key, value)


# ---------- market data ----------
def upsert_prices(price_rows):
    """price_rows: [{"ticker":…, "close":…, "date":…}, …]
    Each quote is stored under the session it actually traded in."""
    with conn() as c:
        c.executemany(
            "INSERT INTO prices(date,ticker,close) VALUES(?,?,?) "
            "ON CONFLICT(date,ticker) DO UPDATE SET close=excluded.close",
            [(r["date"], r["ticker"], float(r["close"])) for r in price_rows])
    return len(price_rows)


def upsert_fx(fx_rows):
    """fx_rows: [{"ccy":…, "rate":…, "date":…}, …]"""
    with conn() as c:
        c.executemany(
            "INSERT INTO fx(date,ccy,usd_per_unit) VALUES(?,?,?) "
            "ON CONFLICT(date,ccy) DO UPDATE SET usd_per_unit=excluded.usd_per_unit",
            [(r["date"], r["ccy"], float(r["rate"])) for r in fx_rows])
    return len(fx_rows)


def price_history(ticker=None, start=None, end=None, limit=None):
    """Read back the saved archive. This is the whole point of persisting it."""
    q = "SELECT date,ticker,close FROM prices WHERE 1=1"
    args = []
    if ticker:
        q += " AND ticker=?"; args.append(ticker)
    if start:
        q += " AND date>=?"; args.append(start)
    if end:
        q += " AND date<=?"; args.append(end)
    q += " ORDER BY date DESC, ticker"
    if limit:
        q += " LIMIT ?"; args.append(int(limit))
    with conn() as c:
        return [dict(r) for r in c.execute(q, args)]


def fx_history(start=None, end=None):
    q = "SELECT date,ccy,usd_per_unit FROM fx WHERE 1=1"
    args = []
    if start:
        q += " AND date>=?"; args.append(start)
    if end:
        q += " AND date<=?"; args.append(end)
    q += " ORDER BY date DESC, ccy"
    with conn() as c:
        return [dict(r) for r in c.execute(q, args)]


def prices_asof(date):
    """Latest close per ticker on or before `date` (forward-fill).
    Needed to value a past day correctly instead of using today's prices."""
    with conn() as c:
        rows = c.execute(
            "SELECT p.ticker, p.close, p.date FROM prices p "
            "JOIN (SELECT ticker, MAX(date) md FROM prices WHERE date<=? GROUP BY ticker) x "
            "ON p.ticker=x.ticker AND p.date=x.md", (date,)).fetchall()
        return {r["ticker"]: {"close": r["close"], "date": r["date"]} for r in rows}


def fx_asof(date):
    with conn() as c:
        rows = c.execute(
            "SELECT f.ccy, f.usd_per_unit FROM fx f "
            "JOIN (SELECT ccy, MAX(date) md FROM fx WHERE date<=? GROUP BY ccy) x "
            "ON f.ccy=x.ccy AND f.date=x.md", (date,)).fetchall()
        return {r["ccy"]: r["usd_per_unit"] for r in rows}


def price_dates(start=None):
    """Distinct session dates present in the price archive."""
    q = "SELECT DISTINCT date FROM prices"
    args = []
    if start:
        q += " WHERE date>=?"; args.append(start)
    q += " ORDER BY date"
    with conn() as c:
        return [r["date"] for r in c.execute(q, args)]


def nav_dates():
    with conn() as c:
        return {r["date"] for r in c.execute("SELECT date FROM nav_history")}


def backup_to(dest_path):
    """
    WAL-safe backup using SQLite's online backup API.

    A plain `cp portfolio.db` is NOT safe while the service is running: in WAL
    mode, recently committed transactions live in portfolio.db-wal and have not
    yet been checkpointed into the main file, so the copy can silently omit them.
    This routine produces a single consistent file with everything committed.
    """
    src = sqlite3.connect(DB_PATH, timeout=30)
    try:
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest_path


def archive_summary():
    """Proof-of-storage: how much market data is actually on disk."""
    with conn() as c:
        p = c.execute("SELECT COUNT(*) n, COUNT(DISTINCT date) d, COUNT(DISTINCT ticker) t, "
                      "MIN(date) mn, MAX(date) mx FROM prices").fetchone()
        f = c.execute("SELECT COUNT(*) n, COUNT(DISTINCT date) d FROM fx").fetchone()
        return {
            "price_rows": p["n"], "price_dates": p["d"], "tickers_covered": p["t"],
            "first_date": p["mn"], "last_date": p["mx"],
            "fx_rows": f["n"], "fx_dates": f["d"],
            "db_path": DB_PATH,
            "db_size_bytes": os.path.getsize(DB_PATH) if os.path.exists(DB_PATH) else 0,
        }


def get_prices(date):
    with conn() as c:
        return {r["ticker"]: r["close"]
                for r in c.execute("SELECT ticker,close FROM prices WHERE date=?", (date,))}


def get_fx(date):
    with conn() as c:
        return {r["ccy"]: r["usd_per_unit"]
                for r in c.execute("SELECT ccy,usd_per_unit FROM fx WHERE date=?", (date,))}


def latest_price_date():
    with conn() as c:
        r = c.execute("SELECT MAX(date) d FROM prices").fetchone()
        return r["d"]


def latest_prices():
    """Most recent close per ticker, even if some tickers lag a day."""
    with conn() as c:
        rows = c.execute(
            "SELECT p.ticker, p.close, p.date FROM prices p "
            "JOIN (SELECT ticker, MAX(date) md FROM prices GROUP BY ticker) x "
            "ON p.ticker=x.ticker AND p.date=x.md").fetchall()
        return {r["ticker"]: {"close": r["close"], "date": r["date"]} for r in rows}


def latest_prices_with_change():
    """
    Latest close per ticker plus the prior available close, so a day-over-day
    change % can be shown (e.g. on the ticker tape) without any extra fetch —
    it's derived entirely from the price archive that's already being written
    daily. Tickers with only one day on file get prev_close=None.
    """
    with conn() as c:
        rows = c.execute(
            "WITH ranked AS ("
            "  SELECT ticker, close, date, "
            "         ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY date DESC) rn "
            "  FROM prices"
            ") "
            "SELECT ticker, "
            "  MAX(CASE WHEN rn=1 THEN close END) close, "
            "  MAX(CASE WHEN rn=1 THEN date  END) date, "
            "  MAX(CASE WHEN rn=2 THEN close END) prev_close, "
            "  MAX(CASE WHEN rn=2 THEN date  END) prev_date "
            "FROM ranked WHERE rn<=2 GROUP BY ticker").fetchall()
        out = {}
        for r in rows:
            chg = None
            if r["prev_close"]:
                chg = r["close"] / r["prev_close"] - 1
            out[r["ticker"]] = {"close": r["close"], "date": r["date"],
                                "prev_close": r["prev_close"], "prev_date": r["prev_date"],
                                "chg_pct": chg}
        return out


def latest_fx():
    with conn() as c:
        rows = c.execute(
            "SELECT f.ccy, f.usd_per_unit, f.date FROM fx f "
            "JOIN (SELECT ccy, MAX(date) md FROM fx GROUP BY ccy) x "
            "ON f.ccy=x.ccy AND f.date=x.md").fetchall()
        return {r["ccy"]: r["usd_per_unit"] for r in rows}


# ---------- index state ----------
def save_index_state(holdings, cash):
    with conn() as c:
        c.execute("DELETE FROM index_holdings")
        c.execute("DELETE FROM index_cash")
        c.executemany("INSERT INTO index_holdings(ticker,shares) VALUES(?,?)",
                      [(t, shares_value(n)) for t, n in holdings.items()])
        c.executemany("INSERT INTO index_cash(ccy,amount) VALUES(?,?)",
                      [(k, float(v)) for k, v in cash.items()])


def load_index_state():
    with conn() as c:
        h = {r["ticker"]: r["shares"] for r in c.execute("SELECT ticker,shares FROM index_holdings")}
        k = {r["ccy"]: r["amount"] for r in c.execute("SELECT ccy,amount FROM index_cash")}
        return h, k


def upsert_nav(date, nav_usd, nav_per_share, equity_usd, cash_usd, n_priced,
               rebalanced, nav_base=None, base_ccy=None,
               stale_count=0, stale_tickers=None, revised_at=None):
    """
    Write one session's NAV.

    `stale_count`/`stale_tickers` record which constituents were valued at a
    close carried over from an earlier session, which is what makes a point
    revisable later: a revision pass can find the affected days and ask whether
    the archive has since filled those gaps in. `revised_at` is set only when a
    point is recomputed after it was first published, so a corrected number is
    never silently substituted for the original.
    """
    tickers = ",".join(stale_tickers) if stale_tickers else None
    with conn() as c:
        c.execute(
            "INSERT INTO nav_history(date,nav_usd,nav_per_share,equity_usd,cash_usd,"
            "n_priced,rebalanced,nav_base,base_ccy,stale_count,stale_tickers,revised_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET "
            "nav_usd=excluded.nav_usd, nav_per_share=excluded.nav_per_share, "
            "equity_usd=excluded.equity_usd, cash_usd=excluded.cash_usd, "
            "n_priced=excluded.n_priced, "
            "rebalanced=MAX(nav_history.rebalanced, excluded.rebalanced), "
            "nav_base=excluded.nav_base, base_ccy=excluded.base_ccy, "
            "stale_count=excluded.stale_count, stale_tickers=excluded.stale_tickers, "
            "revised_at=excluded.revised_at",
            (date, nav_usd, nav_per_share, equity_usd, cash_usd, n_priced,
             int(rebalanced), nav_base, base_ccy,
             int(stale_count or 0), tickers, revised_at))


# ---------- dividends ----------
def load_dividend_state():
    """(shares_by_ticker, cash_by_ticker). Cash is in each listing's currency."""
    with conn() as c:
        h = {r["ticker"]: r["shares"] for r in c.execute(
            "SELECT ticker, shares FROM dividend_holdings")}
        k = {r["ticker"]: r["amount"] for r in c.execute(
            "SELECT ticker, amount FROM dividend_cash")}
        return h, k


def save_dividend_state(holdings, cash):
    with conn() as c:
        c.execute("DELETE FROM dividend_holdings")
        c.execute("DELETE FROM dividend_cash")
        c.executemany("INSERT INTO dividend_holdings(ticker,shares) VALUES(?,?)",
                      [(t, shares_value(n)) for t, n in holdings.items() if n])
        c.executemany("INSERT INTO dividend_cash(ticker,amount) VALUES(?,?)",
                      [(t, float(a)) for t, a in cash.items() if a])


def record_dividend(row):
    """Idempotent by (date, ticker): a re-fetch of the same window must not pay twice."""
    with conn() as c:
        c.execute(
            "INSERT INTO dividend_events(date,ticker,per_share,ccy,shares_held,gross,"
            "price,shares_bought,cash_after,pay_date,settled_date,book_date) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(date,ticker) DO NOTHING",
            (row["date"], row["ticker"], row["per_share"], row["ccy"],
             row["shares_held"], row["gross"], row.get("price"),
             row["shares_bought"], row["cash_after"],
             row.get("pay_date"), row.get("settled_date"),
             row.get("book_date") or row["date"]))


def settle_dividend_event(ex_date, ticker, settled_date, price, shares_bought,
                          cash_after, basis_seq=0):
    """Fill in what the accrual eventually bought, once the cash has arrived."""
    with conn() as c:
        c.execute(
            "UPDATE dividend_events SET settled_date=?, price=?, "
            "shares_bought=shares_bought+?, cash_after=?, basis_seq=? "
            "WHERE date=? AND ticker=?",
            (settled_date, price, int(shares_bought), float(cash_after),
             int(basis_seq), ex_date, ticker))


# ---------- dividends awaiting their pay date ----------
def add_dividend_pending(ex_date, ticker, amount, pay_date):
    """Idempotent by (ex_date, ticker), matching record_dividend."""
    with conn() as c:
        c.execute(
            "INSERT INTO dividend_pending(ex_date,ticker,amount,pay_date) "
            "VALUES(?,?,?,?) ON CONFLICT(ex_date,ticker) DO NOTHING",
            (ex_date, ticker, float(amount), pay_date))


def dividend_pending(matured_on=None):
    """
    Accruals still waiting. With `matured_on`, only those whose cash has arrived
    by that session -- which by construction excludes every NULL pay_date, so a
    listing without a published pay date never settles.
    """
    q = "SELECT * FROM dividend_pending"
    args = ()
    if matured_on is not None:
        q += " WHERE pay_date IS NOT NULL AND pay_date <= ?"
        args = (matured_on,)
    q += " ORDER BY ex_date, ticker"
    with conn() as c:
        return [dict(r) for r in c.execute(q, args)]


def drop_dividend_pending(ex_date, ticker):
    with conn() as c:
        c.execute("DELETE FROM dividend_pending WHERE ex_date=? AND ticker=?",
                  (ex_date, ticker))


def dividend_event(ex_date, ticker):
    with conn() as c:
        r = c.execute("SELECT * FROM dividend_events WHERE date=? AND ticker=?",
                      (ex_date, ticker)).fetchone()
        return dict(r) if r else None


def dividend_events_booked(after, upto):
    """
    Events belonging to the dividend book of the period that began with the
    rebalance on `after` (None: no rebalance yet), as of `upto`.

    That is every payment booked in (after, upto], plus any payment booked
    before the rebalance whose pay date fell after it: its cash had not arrived,
    so the rebalance could not use it, and it carried over into the new book
    until it is paid.
    """
    if not after:
        q, args = "SELECT * FROM dividend_events WHERE COALESCE(book_date, date) <= ?", [upto]
    else:
        q = ("SELECT * FROM dividend_events WHERE "
             "(COALESCE(book_date, date) > ? AND COALESCE(book_date, date) <= ?) OR "
             "(COALESCE(book_date, date) <= ? AND pay_date IS NOT NULL AND pay_date > ? "
             " AND (settled_date IS NULL OR settled_date > ?))")
        args = [after, upto, after, after, after]
    with conn() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY date, ticker", args)]


def earliest_dividend_date():
    with conn() as c:
        return c.execute("SELECT MIN(date) FROM dividend_events").fetchone()[0]


# ---------- what the archive says about individual sessions ----------
def record_index_period(start, holdings, cash):
    """Remember the allocation made on `start` (seed or rebalance)."""
    seq = max_split_seq()
    with conn() as c:
        c.execute("DELETE FROM index_periods WHERE start=?", (start,))
        c.execute("DELETE FROM index_period_cash WHERE start=?", (start,))
        c.executemany("INSERT INTO index_periods(start,ticker,shares,basis_seq) VALUES(?,?,?,?)",
                      [(start, t, float(n), seq) for t, n in holdings.items()])
        c.executemany("INSERT INTO index_period_cash(start,ccy,amount) VALUES(?,?,?)",
                      [(start, k, float(v)) for k, v in cash.items()])


def index_periods():
    """[{start, basis_seq, holdings, cash}], oldest first."""
    with conn() as c:
        out = {}
        for r in c.execute("SELECT start, ticker, shares, basis_seq FROM index_periods "
                           "ORDER BY start"):
            p = out.setdefault(r["start"], {"start": r["start"], "basis_seq": r["basis_seq"],
                                            "holdings": {}, "cash": {}})
            p["holdings"][r["ticker"]] = r["shares"]
        for r in c.execute("SELECT start, ccy, amount FROM index_period_cash"):
            if r["start"] in out:
                out[r["start"]]["cash"][r["ccy"]] = r["amount"]
        return [out[k] for k in sorted(out)]


def _backfill_index_periods():
    """
    Databases from before 1.16 have no period history. Until the first
    rebalance, the holdings in force are the ones stored now, so record them as
    the current period. Earlier periods, had any rebalance already happened, are
    not recoverable; the regional lines then start at the last rebalance.
    """
    with conn() as c:
        if c.execute("SELECT 1 FROM index_periods LIMIT 1").fetchone():
            return
        held = {r["ticker"]: r["shares"] for r in c.execute(
            "SELECT ticker, shares FROM index_holdings")}
        if not held:
            return
        start = c.execute("SELECT MAX(date) FROM nav_history WHERE rebalanced=1").fetchone()[0]
        if not start:
            row = c.execute("SELECT value FROM meta WHERE key='inception_date'").fetchone()
            start = row["value"] if row else None
        if not start:
            return
        cash = {r["ccy"]: r["amount"] for r in c.execute("SELECT ccy, amount FROM index_cash")}
    record_index_period(start, held, cash)


def all_closes():
    """{ticker: [(date, close)]}, each in date order."""
    out = {}
    with conn() as c:
        for r in c.execute("SELECT ticker, date, close FROM prices ORDER BY ticker, date"):
            out.setdefault(r["ticker"], []).append((r["date"], r["close"]))
    return out


def all_fx():
    """{ccy: [(date, rate)]}, each in date order."""
    out = {}
    with conn() as c:
        for r in c.execute("SELECT ccy, date, usd_per_unit FROM fx ORDER BY ccy, date"):
            out.setdefault(r["ccy"], []).append((r["date"], r["usd_per_unit"]))
    return out


def rebalance_dates():
    with conn() as c:
        return [r[0] for r in c.execute(
            "SELECT date FROM nav_history WHERE rebalanced=1 ORDER BY date")]


def last_rebalance_on_or_before(date):
    """The latest session at or before `date` that rebalanced (or seeded) the index."""
    with conn() as c:
        return c.execute("SELECT MAX(date) FROM nav_history WHERE rebalanced=1 "
                         "AND date<=?", (date,)).fetchone()[0]


def first_close_on_or_after(ticker, start, until):
    """(date, close) of the first stored bar for `ticker` in [start, until], else None."""
    with conn() as c:
        r = c.execute("SELECT date, close FROM prices WHERE ticker=? AND date>=? "
                      "AND date<=? ORDER BY date LIMIT 1",
                      (ticker, start, until)).fetchone()
        return (r["date"], r["close"]) if r else None


def tickers_with_bar_on(dates):
    """{date: {tickers that have a stored bar dated exactly that day}}."""
    dates = list(dates)
    if not dates:
        return {}
    out = {d: set() for d in dates}
    with conn() as c:
        q = "SELECT date, ticker FROM prices WHERE date IN (%s)" % ",".join("?" * len(dates))
        for r in c.execute(q, dates):
            out[r["date"]].add(r["ticker"])
    return out


def latest_bar_date_per_ticker():
    with conn() as c:
        return {r["ticker"]: r["d"] for r in c.execute(
            "SELECT ticker, MAX(date) AS d FROM prices GROUP BY ticker")}


def closes_on(ticker, dates):
    """{date: close} for the archived bars of `ticker` on those dates."""
    dates = list(dates)
    if not dates:
        return {}
    with conn() as c:
        q = ("SELECT date, close FROM prices WHERE ticker=? AND date IN (%s)"
             % ",".join("?" * len(dates)))
        return {r["date"]: r["close"] for r in c.execute(q, [ticker] + dates)}


# ---------- stock splits ----------
def shares_value(n):
    """A share count as stored: an int when whole, the exact count otherwise.

    The index buys whole shares, but a split by a ratio that is not a whole
    number (3-for-2, or a reverse split) turns whole shares into a fraction.
    Keeping the exact count keeps the value at every past date unchanged; an
    int() here would quietly drop part of a holding.
    """
    n = float(n)
    return int(round(n)) if abs(n - round(n)) < 1e-9 else n


def max_split_seq():
    with conn() as c:
        return c.execute("SELECT COALESCE(MAX(seq), 0) FROM splits").fetchone()[0]


def splits(ticker=None):
    q = "SELECT * FROM splits"
    args = ()
    if ticker:
        q += " WHERE ticker=?"
        args = (ticker,)
    with conn() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY seq", args)]


def set_split_effective(seq, date):
    with conn() as c:
        c.execute("UPDATE splits SET effective_date=? WHERE seq=?", (date, seq))


def apply_split(ticker, ratio, effective_date=None, detected_after=None, verify=None,
                tolerance=0.02):
    """
    Move one constituent to its post-split share basis, in a single transaction.

    Archived closes before `effective_date` (all of them if it is not known yet)
    are divided by `ratio`. With `verify` — Yahoo's split-adjusted closes by date —
    each bar is checked first and only those still in the old basis are changed:
    the daily window can already have overwritten recent bars with adjusted
    values, and dividing those again would be just as wrong as not dividing the
    rest.

    Share counts follow, but only those that were in the old basis: the main
    book if it was last allocated before the split, and dividend-book purchases
    settled before it (later ones were bought at post-split prices).

    Returns (seq, bars_rescaled, bars_left).
    """
    with conn() as c:
        q, args = "SELECT date, close FROM prices WHERE ticker=?", [ticker]
        if effective_date:
            q += " AND date<?"
            args.append(effective_date)
        rescaled = left = 0
        for r in c.execute(q, args).fetchall():
            if verify is not None:
                y = verify.get(r["date"])
                k = (r["close"] / y) if y else None
                if k is None or abs(k / ratio - 1) >= tolerance:
                    if k is not None and abs(k - 1) >= tolerance:
                        print(f"[splits] {ticker} {r['date']}: archived {r['close']} is "
                              f"neither basis of Yahoo's {y}; left as it is")
                    left += 1
                    continue
            c.execute("UPDATE prices SET close=? WHERE ticker=? AND date=?",
                      (r["close"] / ratio, ticker, r["date"]))
            rescaled += 1

        seq = c.execute(
            "INSERT INTO splits(ticker,ratio,effective_date,detected_after,applied_at,"
            "bars_rescaled) VALUES(?,?,?,?,?,?)",
            (ticker, float(ratio), effective_date, detected_after,
             _dt.datetime.now().isoformat(timespec="seconds"), rescaled)).lastrowid

        last_alloc = c.execute("SELECT MAX(date) FROM nav_history WHERE rebalanced=1"
                               ).fetchone()[0]
        if not effective_date or not last_alloc or last_alloc < effective_date:
            row = c.execute("SELECT shares FROM index_holdings WHERE ticker=?",
                            (ticker,)).fetchone()
            if row:
                c.execute("UPDATE index_holdings SET shares=? WHERE ticker=?",
                          (shares_value(row["shares"] * ratio), ticker))
            snap = c.execute("SELECT value FROM meta WHERE key='rebalance_snapshot'"
                             ).fetchone()
            if snap and snap["value"]:
                s = json.loads(snap["value"])
                if ticker in s.get("main", {}) and (
                        not effective_date or s.get("date", "") < effective_date):
                    s["main"][ticker] = shares_value(s["main"][ticker] * ratio)
                    _set_meta(c, "rebalance_snapshot", json.dumps(s))

        # Purchases made on or after the split were already in the new basis.
        if effective_date:
            c.execute("UPDATE dividend_events SET basis_seq=? WHERE ticker=? AND "
                      "settled_date IS NOT NULL AND settled_date>=?",
                      (seq, ticker, effective_date))
        # The dividend book is recounted from its purchases rather than
        # multiplied, so that purchases already in the new basis stay as they are.
        n = 0.0
        q = ("SELECT shares_bought, basis_seq FROM dividend_events WHERE ticker=? "
             "AND settled_date IS NOT NULL")
        args = [ticker]
        if last_alloc:
            # Same membership as the ledger: booked since the last rebalance, or
            # carried across it because its pay date fell after it.
            q += (" AND (COALESCE(book_date, date) > ? OR "
                  "(pay_date IS NOT NULL AND pay_date > ? AND settled_date > ?))")
            args += [last_alloc] * 3
        for e in c.execute(q, args).fetchall():
            m = 1.0
            for sp in c.execute("SELECT ratio FROM splits WHERE ticker=? AND seq>?",
                                (ticker, int(e["basis_seq"] or 0))).fetchall():
                m *= sp["ratio"]
            n += int(e["shares_bought"] or 0) * m
        c.execute("DELETE FROM dividend_holdings WHERE ticker=?", (ticker,))
        if n:
            c.execute("INSERT INTO dividend_holdings(ticker,shares) VALUES(?,?)",
                      (ticker, shares_value(n)))
        return seq, rescaled, left


def pending_dividend_cash():
    """{ticker: amount} of accrued-but-unpaid money, in the listing's currency."""
    with conn() as c:
        return {r["ticker"]: r["total"] for r in c.execute(
            "SELECT ticker, SUM(amount) AS total FROM dividend_pending "
            "GROUP BY ticker")}


def dividend_paid_on(date, ticker):
    with conn() as c:
        return c.execute("SELECT 1 FROM dividend_events WHERE date=? AND ticker=?",
                         (date, ticker)).fetchone() is not None


def dividend_events(limit=None):
    q = "SELECT * FROM dividend_events ORDER BY date DESC, ticker"
    if limit:
        q += f" LIMIT {int(limit)}"
    with conn() as c:
        return [dict(r) for r in c.execute(q)]


def clear_dividend_state(rebalance_date):
    """
    Fold the dividend book away — called when a rebalance absorbs it.

    Absorbed: the shares, the leftover cash, and every waiting payment whose
    cash has arrived or will never be dated — no pay date published, or a pay
    date on or before the rebalance. Kept: payments whose pay date is still to
    come. Their money is not in hand on the day of the rebalance, so it cannot
    be redistributed; it stays waiting and buys shares of the payer on its pay
    date, in the new book. (Before 1.15.2 those were absorbed as well.)
    """
    with conn() as c:
        c.execute("DELETE FROM dividend_holdings")
        c.execute("DELETE FROM dividend_cash")
        c.execute("DELETE FROM dividend_pending WHERE pay_date IS NULL OR pay_date <= ?",
                  (rebalance_date,))


def set_nav_staleness(date, stale_tickers):
    """Record which constituents were carried over for an already-written row."""
    with conn() as c:
        c.execute("UPDATE nav_history SET stale_count=?, stale_tickers=? WHERE date=?",
                  (len(stale_tickers), ",".join(stale_tickers) or None, date))


def nav_rows_with_stale():
    """NAV points written from incomplete data, oldest first."""
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT date, rebalanced, stale_count, stale_tickers FROM nav_history "
            "WHERE COALESCE(stale_count,0) > 0 ORDER BY date")]


def nav_history():
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM nav_history ORDER BY date")]


# ---------- user positions ----------
def get_user_positions():
    with conn() as c:
        return {r["ticker"]: dict(r) for r in c.execute("SELECT * FROM user_positions")}


def set_user_position(ticker, shares, avg_cost, note=""):
    from datetime import datetime, timezone
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn() as c:
        c.execute(
            "INSERT INTO user_positions(ticker,shares,avg_cost,note,updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(ticker) DO UPDATE SET shares=excluded.shares, avg_cost=excluded.avg_cost, "
            "note=excluded.note, updated_at=excluded.updated_at",
            (ticker, float(shares), float(avg_cost), note, ts))
        c.execute("INSERT INTO user_position_log(ts,ticker,shares,avg_cost) VALUES(?,?,?,?)",
                  (ts, ticker, float(shares), float(avg_cost)))


def get_user_cash():
    with conn() as c:
        return {r["ccy"]: r["amount"]
                for r in c.execute("SELECT ccy, amount FROM user_cash")}


def set_user_cash(ccy, amount):
    from datetime import datetime, timezone
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn() as c:
        if not amount:
            c.execute("DELETE FROM user_cash WHERE ccy=?", (ccy,))
        else:
            c.execute("INSERT INTO user_cash(ccy,amount,updated_at) VALUES(?,?,?) "
                      "ON CONFLICT(ccy) DO UPDATE SET amount=excluded.amount, "
                      "updated_at=excluded.updated_at", (ccy, float(amount), ts))


def delete_user_position(ticker):
    with conn() as c:
        c.execute("DELETE FROM user_positions WHERE ticker=?", (ticker,))


def upsert_fundamentals(quarter, as_of, rows):
    """rows: [{"ticker":…, "pe":…, "pe_type":…, "div_yield":…, "beta":…}, …]"""
    with conn() as c:
        c.executemany(
            "INSERT INTO fundamentals(quarter,ticker,pe,pe_type,div_yield,beta,as_of) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(quarter,ticker) DO UPDATE SET "
            "pe=excluded.pe, pe_type=excluded.pe_type, div_yield=excluded.div_yield, "
            "beta=excluded.beta, as_of=excluded.as_of",
            [(quarter, r["ticker"], r.get("pe"), r.get("pe_type"), r.get("div_yield"),
              r.get("beta"), as_of) for r in rows])
    return len(rows)


def latest_fundamentals():
    """Most recent snapshot per ticker, even if some tickers lag a quarter
    (e.g. a name added to the universe after the last fetch)."""
    with conn() as c:
        rows = c.execute(
            "SELECT f.ticker, f.pe, f.pe_type, f.div_yield, f.beta, f.quarter, f.as_of "
            "FROM fundamentals f "
            "JOIN (SELECT ticker, MAX(quarter) mq FROM fundamentals GROUP BY ticker) x "
            "ON f.ticker=x.ticker AND f.quarter=x.mq").fetchall()
        return {r["ticker"]: dict(r) for r in rows}


def fundamentals_quarters():
    with conn() as c:
        return sorted({r["quarter"] for r in c.execute("SELECT DISTINCT quarter FROM fundamentals")})


def reset_index():
    """
    Wipe the model index (holdings, cash, NAV series) so it re-seeds from
    scratch. Market data and user positions are NOT touched.

    Needed when the reporting currency changes: a NAV series that switches
    denomination halfway through is not a series, it is two incompatible ones
    glued together.
    """
    with conn() as c:
        c.execute("DELETE FROM nav_history")
        c.execute("DELETE FROM index_holdings")
        c.execute("DELETE FROM index_cash")
        c.execute("DELETE FROM index_periods")
        c.execute("DELETE FROM index_period_cash")
        c.execute("DELETE FROM meta WHERE key IN "
                  "('inception_date','last_rebalance_year','index_base_ccy')")
