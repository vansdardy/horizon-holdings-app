# Changelog

Versions follow [semantic versioning](https://semver.org): `MAJOR.MINOR.PATCH`.
MAJOR means something that used to work now behaves differently, MINOR means new
capability with nothing existing changed, PATCH means a fix only.

Installers are on the [Releases page](https://github.com/vansdardy/horizon-holdings-app/releases).
They are unsigned — see the README for what Windows will show you.

---

## v1.17.0

**Added**

- **Show the NAV in another currency.** A "Show in" switch above the region
  toggle shows the NAV chart in CHF (the fund's own), USD, EUR, GBP, JPY or
  CAD, converted at each day's exchange rate. It applies to the whole fund,
  each region and the comparison view, KPIs included. It is a display lens
  only: the fund stays denominated in its own currency, nothing stored changes,
  and the fund's own currency is shown from the stored figures, untouched. The
  choice is remembered. Not available during a hypothetical-start simulation.

---

## v1.16.0

**Added**

- **The NAV by region.** A toggle under the NAV chart's timeframe buttons
  shows the fund's NAV split into North America (US, Canada), Europe (EU, UK,
  Switzerland) and Asia (Japan), one at a time or all against the fund. The
  whole fund stays the default view. Companies are grouped by where they are
  based, not where they trade: ARM counts as UK and CRH as Ireland, though both
  trade in New York. Each region's line is its own part of the fund — its
  companies' holdings, the cash left in its currencies, and what its dividends
  bought — started like the fund at 50.00, in the reporting currency. Lines are
  chain-linked through rebalances, so money the annual rebalance moves between
  regions shows as a change in weight, not a jump in a line. The three regions
  add up to the published NAV.
- **Each year's allocation is kept.** The app only remembered the current
  holdings; the holdings of every seed and rebalance are now recorded too, so
  past periods can still be valued once a rebalance has replaced them. An
  existing database records its current holdings as the first period on start.

---

## v1.15.5

**Changed**

- **The dividend history is grouped by year and month.** It used to be one
  list that grew forever. Payments are now grouped by ex-date into years and
  months, each header showing its number of payments, income in the reporting
  currency, and shares bought. The newest year and month are open, everything
  older is folded, and what you open or close is remembered.
- **Past years' reinvestment books are kept.** The table of shares bought with
  income is the current year's book, and the January rebalance empties it into
  the index — which would have wiped a year of reinvestment off the page. Each
  completed year now stays below the current one as a folded section, showing
  that year's book as it stood when its rebalance absorbed it, rebuilt from the
  payment history. Payments carried across the rebalance because their pay date
  fell after it appear in the new year's book instead.

---

## v1.15.4

**Fixed**

- **Weekday NAV points used exchange rates that were still moving.** The
  daily fetch runs at 18:00, and on every weekday except Friday the currency
  market is still trading then. The next day's fetch stores the final rate, but
  the published point kept the provisional one. Measured on a real series:
  Monday-to-Thursday points off by up to about 0.5% in the reporting currency,
  every Friday point exact. The FX market closes at 17:00 ET on Friday, so
  every Friday evening the week's points are now re-valued with final rates,
  each changed point marked as revised. A missed Friday is caught up on the
  next scheduled run; the days before a January rebalance are finalised just
  before it, since nothing can re-value across one. Points before dividend
  reinvestment began are left as first published.
- **A restatement could miss a change in the reporting-currency rate.** Points
  were compared in USD only, and a USD-to-CHF rate change moves the CHF NAV
  while leaving the USD value almost where it was. Both are compared now.

---

## v1.15.3

**Changed**

- **The Value Map no longer lets one name set the scale.** ARM's trailing P/E
  of about 300× stretched the horizontal axis so far that the other 77
  constituents were squeezed into its left quarter. A constituent far outside
  the rest on either axis — beyond Tukey's "far out" fence, three interquartile
  ranges past the quartiles, measured on log P/E — is now listed beneath the
  map with its figures instead of plotted. On current data that is ARM alone;
  ASML and Constellation are rich but are part of the picture and stay on it.
  The log scale is what lets the same rule catch an implausibly low P/E too.

**Fixed**

- **Japanese interim dividends confirmed weeks late were missed.** Japanese
  companies often set the amount of an interim dividend only with their
  half-year results, and Yahoo adds the payment once the amount is known —
  long after the ten-day window has passed it. Topcon and Nintendo, both ex on
  2026-09-29, were missed this way: about 1.7M CHF of income. A weekly sweep
  now looks back 120 days in one batched request, never before the day
  reinvestment began on the database. On first run it books those two and
  restates the NAV series from Sep 29; points before then are not touched.
- **Fundamentals fetched mid-split were stuck for a quarter.** The quarterly
  fetch on 2026-10-01 ran two days after the Tokyo splits, while Yahoo still
  reported earnings and dividends per old share against the new price: Tokio
  Marine showed a P/E of 1.9 and Tokyo Electron 9.4× with a 3.6% yield, against
  about 50× and 1.9% once Yahoo caught up. Fundamentals fetched within 21 days
  after a split are now refetched for that company once the window has passed;
  those two are refreshed on the first run.

---

## v1.15.2

**Changed**

- **A dividend paid after the rebalance is no longer swept into it.** The
  annual rebalance used to absorb every payment still waiting, including one
  that went ex in December with a known pay date in January. That money is not
  in hand on the day of the rebalance, so — by the same rule that stops shares
  being bought before the pay date — it cannot be redistributed either. It now
  carries over: still counted in NAV as cash waiting, and on its pay date it
  buys shares of the company that paid it, in the new year's dividend book.
  The rebalance still absorbs the shares, the leftover cash, every payment with
  no published pay date, and any payment whose pay date had already come. No
  rebalance has happened yet on any existing database, so nothing needs
  repairing.

---

## v1.15.1

**Changed**

- **Every session on the NAV chart is a visible dot, and hovering needs no
  aim.** Dots were switched off once the series passed 40 sessions, which it
  did in October, and the tooltip only appeared with the cursor exactly on a
  point. Each session is now a ring on the line; anywhere above a date snaps to
  that session, marked by a dashed crosshair. On very long histories the dots
  thin out and the crosshair carries the job. The tooltip also says what a
  point is made of when it is not a plain set of that day's closes: holdings on
  a market closed for a holiday, closes still to arrive, and when the point was
  revised.
- **A dividend absorbed by the annual rebalance says so** in the history,
  instead of showing as awaiting its pay date forever. Its cash went into the
  rebalance with the rest of the dividend book; nothing was lost.

**Fixed**

- **A second backup on the same day overwrote the first.** Backups were named
  by date alone. They are now named to the second, and never replace an
  existing file.

---

## v1.15.0

**Fixed**

- **Stock splits were not handled, and NAV was understated by 2.2% for three
  weeks.** On 2026-09-29 Tokyo Electron (8035.T) split 5-for-1 and Tokio Marine
  (8766.T) 15-for-1. The index kept its old share counts and valued them at the
  new, smaller prices, so the chart showed a −2.4% drop on Sep 28 that never
  happened, and every return, volatility and drawdown figure since inherited
  it. A split is now detected from Yahoo's own history — every fetch re-sends
  the last ten days, and an archived close only moves wholesale when a split
  divides it — and the index's share counts are multiplied while the archived
  closes are divided by the same ratio, so the value at every past date is
  unchanged. That also catches Tokyo, where Yahoo adjusts the history the
  evening before the split's first session, before any split record exists.
- **Dividends Yahoo publishes late were lost.** Accrual only happened while a
  session's NAV was being computed, so a payment missing from the feed on the
  evening it went ex was never booked. Four were lost in September — UNH, KO,
  NTR.TO and AMT, about a fifth of the dividend income the fund earned
  between Sep 11 and Oct 16. Any unrecorded
  payment in the ten-day window is now booked on the shares held going into its
  ex-date, and the NAV points since are restated.
- **A revised or backfilled session could carry income from after it.** Past
  sessions were valued against the dividend book as it stood on the day the
  job ran. The Sep 7 point, revised on Sep 18, picked up a week of later
  payments that way. The book is now rebuilt as of each session's own date from
  the payment history.
- **Dividend purchases buy at the pay-date close, whenever the job runs.** The
  price comes from the archive's first session on or after the pay date; if
  that close is not in yet, the purchase waits rather than using a carried-over
  price.
- **A same-day re-run cleared the rebalance flag.** Running the daily update
  twice on a rebalance day — or on inception day, which is why no point in an
  existing database carried the flag — rewrote the row with it cleared. The
  flag now marks where the dividend ledger restarts after a rebalance, so it is
  preserved once set, and the seed's is restored.

**Changed**

- **Holidays are no longer called pending.** The note under the NAV chart
  counted every session valued with a carried-over close, including markets
  shut for a holiday, and promised those points would update "once the data
  arrives" — which for a closed market never happens. It now counts only closes
  still on their way. A closed market is recognised from the data: no company
  on that exchange traded while others did. For the three single-company
  exchanges, the feed must also have moved past the day.

**One-time repair on first run**

The first fetch after installing repairs the record: the two splits are
applied (and the archive's closes for those names put back into one basis —
some had already been overwritten with Yahoo's adjusted values, and those are
left alone), the four missing dividends are booked and paid at their pay-date
closes, and the NAV series from 2026-09-14 is re-marked against the corrected
data. Points before Sep 11 are not touched. Re-marking uses the archive's final
FX rates and closes, which also corrects points published with rates that were
not yet final at 18:00 — by up to ±38 bp on some days. Every point that moves
is stamped `revised_at`. Measured on a copy of a real database: NAV per share
on 2026-10-16 goes from 49.33 to 50.45.

---

## v1.14.1

**Fixed**

- **Rebuilt to clear a Smart App Control block.** The v1.14.0 installer was
  refused by Smart App Control on Windows 11 (Code Integrity event 3077,
  "Smart App Control Block"), while every release from v1.6.0 to v1.13.0
  installed without complaint. Nothing in the build changed to cause it: the
  build configuration differs from v1.12.1 only by the version string,
  `requirements.txt` is identical, no dependency was added, the packaged file
  list matches the freeze exactly, and Microsoft Defender scans the installer
  clean. The verdict comes from Microsoft's reputation service, which rates the
  specific bytes of an unsigned binary; a PyInstaller bundle that unpacks a
  Python interpreter sits close to the boundary those classifiers draw, and
  this build landed on the wrong side of it.

  This release is the same code rebuilt, which changes timestamps and resource
  ordering and so produces a different binary to be rated. That is a workaround,
  not a fix. The durable answer is code signing, which lets reputation accrue to
  a certificate instead of resetting with every release.

  No functional change. If v1.14.0 installed for you, there is nothing here you
  need.

---

## v1.14.0

**Changed**

- **Dividends now buy their shares on the pay date, not the ex-date.** The cash
  is still credited on the ex-dividend date — that is the morning the share
  price gaps down, so the value is real from then, and crediting it later would
  put a dip in the value series that never happened. What changed is that the
  money now waits as cash until the pay date and buys shares at the price of the
  session it actually arrived in. v1.13.0 did both at once, which meant it
  bought at a price that predated the cash by two to five weeks.

**Added**

- **A ledger of income that has been earned but not yet paid.** The dividend
  section now separates three things that used to be one number: shares bought
  with income, cash waiting on a pay date, and the remainder too small to buy a
  whole share. The history shows each payment's ex-date and pay date side by
  side, and says whether it has been reinvested yet.
- **Pay dates are read from Yahoo and checked before use.** Yahoo updates a
  listing's ex-date and its pay date on different schedules, so the two can
  describe different payments — every Swiss constituent currently reports a pay
  date a full year before its own ex-date, because those pay annually and the
  field lags by exactly one cycle. A pay date is accepted only if it falls on or
  after its ex-date and within 60 days of it.
- **Income with no published pay date waits as cash.** Yahoo publishes pay dates
  for North American listings only — 31 of the 78, about half the index by
  weight. For a London, Tokyo or continental European constituent the dividend
  is still credited on the ex-date and still counted in the fund's value, but it
  is not reinvested on an inferred date. It waits, and the annual rebalance
  absorbs it along with everything else. Idle cash understates compounding
  slightly and says so on screen; a guessed purchase date would write a share
  count that was never real into a permanent record.

**Fixed**

- A log line about a rejected pay date contained an em dash, which is the one
  character class that has already crashed this backend on a Windows console
  running the system codepage rather than UTF-8.

---

## v1.13.0

**Added**

- **Dividends are reinvested, into their own book.** The index now receives the
  dividends its constituents pay and buys more shares with them. Those shares
  are kept in a separate dividend book rather than mixed into the main
  holdings, so how much of the fund came from income stays visible instead of
  being blended away. A new section under the index holdings shows the
  income-bought positions, the cash still waiting to be invested, and the full
  payment history.

  Four rules, each with a defensible alternative that was rejected:

  - **Credited on the ex-dividend date**, not the pay date. The share price gaps
    down by roughly the payment that morning; waiting weeks for the cash to
    arrive would show a real drop in NAV followed by an unexplained jump, for
    something that cost the fund nothing. Total-return indices accrue on the
    ex-date, and it is the date the data is keyed by.
  - **Back into the company that paid it.** This is a reinvestment plan, so
    Coca-Cola's dividend buys Coca-Cola. Pooling everything and buying at target
    weights would be a rebalance, and this index rebalances once a year on
    purpose.
  - **Whole shares, remainder carried forward** — the same rule the index
    itself follows. A payment too small to buy a share waits for the next one,
    which is exactly what makes the reinvestment compound.
  - **The dividend shares earn dividends themselves**, which is the compounding
    the separate book exists to make visible.

  At the **annual rebalance the whole book is absorbed**: its shares and cash go
  into the pot and are redistributed at target weights with everything else,
  then the book starts again from empty. Verified by test that this moves the
  shares without moving NAV — a year of reinvested income must not be dropped on
  the floor.

  Your own positions are untouched. This applies to the model index only.

  Dividends ride along in the same batched download as the prices, so this costs
  no extra requests.

**Fixed**

- **A NAV point could be a day late when most of the world was on holiday.** On
  2026-09-07 only London and Tokyo traded — 19 of 78 — and the majority rule
  added in v1.12.1 rejected the session outright, so nothing appeared that
  evening and the point was backfilled the next day.

  That rule exists to stop a late-night fetch valuing a session Tokyo has barely
  started, and a headcount alone cannot tell that apart from a thin but genuine
  holiday session. A clear majority is now accepted immediately as obviously
  real; anything thinner is checked against the quote service, and if the
  markets that did trade have closed for the day, the session is valued. So a
  holiday is valued on the day, and an in-progress session still is not.

---

## v1.12.1

**Fixed**

- **A fetch run late at night could create a NAV point for a session that had
  barely started.** The valuation date was the newest date in the fetched data,
  and a market that is open *right now* already has a bar for today holding its
  live price. Run "Fetch now" at 23:00 in New York and Tokyo is mid-morning: the
  eight Japanese constituents return a bar dated tomorrow with an intraday
  number in it, while the other seventy have not reached that session at all.

  The result was a NAV dot for a day that had barely happened — eight live
  prices and seventy closes carried over from the day before — plus those
  intraday numbers stored in the archive as though they were closes.

  The valuation date is now the newest session a **majority of the index** has a
  bar for, and bars after it are discarded rather than stored. A genuinely
  global session has most of the world in it; a session only Tokyo has reached
  does not, whatever the calendar says. A session merely missing Europe's
  not-yet-published closes still qualifies, which is the common case and must
  keep working.

  This is not caught for a fetch during New York's own trading hours, which is a
  milder version of the same thing — the scheduled run happens after that close,
  which is what the 18:00 default is for.

---

## v1.12.0

Closes the European price lag reported in v1.11.1, from both ends.

**Added**

- **The quote service fills gaps the chart service has not published yet.**
  Yahoo runs two services that disagree: the batched chart download every price
  here comes from returns the newest session's row with a **null close** for a
  while after a market shuts, backfilling per symbol at its own pace — while the
  quote endpoint, which is what the Yahoo website shows, already has the number.
  On the day this was investigated, 28 of 78 constituents had no chart close for
  the current session, and every one of them was a continental European listing.

  After the batched download, any constituent still missing the valuation
  session is now looked up individually against the quote service. Two guards
  are both required before a quote is accepted as a close: `marketState` must
  say the regular session has ended, and `regularMarketTime` — converted to the
  **exchange's own** timezone — must fall on the session being valued. Without
  the second, there is no way to tell today's close from yesterday's; without
  the first, a mid-session price could be written into the archive as a close,
  which would be worse than the staleness being fixed.

  Only the gaps are looked up. Sweeping all 78 daily would be ~78x the traffic
  to re-fetch closes the chart already had.

  The quote reports London in GBp exactly as the chart does, so the unit is read
  from the response's own `currency` field — this does not re-introduce the
  pence bug through a second door.

- **A NAV point computed from incomplete data now says so, and corrects itself.**
  `nav_history` records which constituents were carried over (`stale_count`,
  `stale_tickers`) and when a point was recomputed (`revised_at`). At the end of
  every fetch, any partial day whose gaps the archive has since filled is
  recomputed automatically — the price history was already self-healing, and now
  the published NAV follows it. The chart names how many sessions are still
  pending, and stops saying so when none are.

- **`POST /api/revise`** does the same on demand, for when you know the archive
  has caught up and would rather not wait for the next scheduled fetch.

**Notes on correctness**

- Revision uses a new mark-only `index_engine.revalue()`, deliberately not
  `update()`. That function seeds and rebalances against whatever holdings are
  stored *now*, so replaying a past session through it would value that day with
  share counts the index only acquired later.
- Revision never reaches back past the last rebalance, for the same reason.
- A point is only rewritten when strictly fewer of its constituents are carried
  over than when it was written. Rewriting a published number for no gain is
  what makes a series untrustworthy.

---

## v1.11.2

**Fixed**

- **A crash on Windows machines with a non-UTF-8 system locale.** A user hit
  `UnicodeEncodeError: 'charmap' codec can't encode characters ... character
  maps to <undefined>` on first launch, followed by "Backend stopped."
  `desktop/main.js` correctly sets `PYTHONIOENCODING=utf-8` when it spawns the
  backend, but that only protects code that writes through `sys.stdout` —
  something else in the process, most likely a bundled dependency reading the
  OS locale codepage directly, did not. `server.py` now reconfigures its own
  stdout and stderr to UTF-8 as the first thing it does, which fixes every
  later write through those streams regardless of what set the process up. It
  also closes a gap this project's own instructions left open: running
  `python server.py` directly, as the README's "build from source" path tells
  developers to do, never went through Electron's `spawn()` at all and had no
  protection whatsoever on such a machine.

**Documentation**

- Added a conda troubleshooting note to both READMEs. If Anaconda or Miniconda
  auto-activates its `base` environment in every terminal — the default after
  `conda init` — `python3 -m venv .venv` silently builds this project's virtual
  environment on conda's Python instead of Homebrew's or the system's. The
  venv itself is usually created without complaint; `pip install` afterwards
  can then fail two ways that both look like the project is broken: a
  Rust/`cargo` compile error building `curl_cffi` from source (common when the
  conda install is an old x86_64 build running under Rosetta on Apple
  Silicon, which has no matching prebuilt wheel), or an SSL certificate
  failure from conda's `SSL_CERT_FILE` still being set in the same terminal.
  The fix is naming a non-conda interpreter explicitly for this one step.

---

## v1.11.1

**Fixed**

- **A carried-over price looked like today's price.** Valuation forward-fills:
  if a market has no bar for the session being valued, the last close before it
  is used. That part is correct and deliberate — exchanges keep different
  holidays, and re-dating a stale quote would fabricate price history. What was
  wrong is that the table showed the number with no indication of its age, so a
  Zurich close from three sessions ago sat in "My Positions" reading as current.

  Prices from an earlier session now carry that session's date beneath them, in
  both the positions table and the index's own book, with a tooltip explaining
  why.

  The usual cause is not a holiday. **Yahoo publishes continental European daily
  bars hours after the close** — long enough that a fetch running in the New York
  evening frequently predates them. On the day this was found, 28 of the 78
  constituents had no bar for the current session: every SIX, XETRA, Euronext,
  Borsa Italiana and Copenhagen name. US, UK, Japanese and Canadian listings all
  had it.

**Known, not yet fixed**

- Because of the above, a NAV point can be computed from European closes one
  session old, and `run_daily_update` never recomputes a session that already
  has a NAV row — so it stays that way even once the real closes arrive. The
  `n_priced` count does not reveal this, since forward-filled prices count as
  priced. Deciding what to do about it means deciding whether this application
  may revise a NAV point after publishing it, which is a change to what the
  series means.

---

## v1.11.0

**Fixed**

- **The window never showed the daily fetch.** The scheduler runs at 18:00, gets
  the closes, recomputes NAV and writes it all to the database — and the open
  window went on showing whatever session was current when it was opened. The
  page loaded its data once at boot and never looked again. Clicking "Fetch now"
  appeared to fix it, but only because that reloads the page's data; the fetch
  itself had already happened hours earlier.

  This is the sharpest possible case of a bug that only exists in a running
  application. Every test passed, every endpoint was correct, the scheduler was
  correct, and the database was correct. The defect lived in the gap between a
  backend designed to run for weeks and a page written as though someone had
  just opened it.

  The page now polls `/api/status` once a minute and re-renders when the
  backend reports a fetch it has not seen — NAV, holdings, positions, the ticker
  and fundamentals together. It also checks the moment the window becomes
  visible again, so returning to it after a day shows today's numbers rather
  than a minute of yesterday's. Polling rather than reloading keeps the scroll
  position and any expanded row.

  Edits in progress are never overwritten: if there are unsaved position
  changes, the refresh is deferred until they are saved.

---

## v1.10.3

**Fixed**

- **The cash-pool note added in v1.10.2 never appeared for anyone it was written
  for.** It was drawn from a flag the pence migration set — and the migration
  only runs on a database that has not already been migrated. Anyone who took
  v1.10.1 promptly therefore had the fix, no flag, and no explanation; the only
  way to see the note was to skip v1.10.1 entirely. It shipped tested, because
  every test constructed an unmigrated database and then migrated it, which is
  the one path where the flag is raised.

  The note is now **measured rather than flagged**. Buying whole shares leaves a
  remainder between zero and one share's price, so half the sum of the prices is
  the pool to expect; every currency here sits between 0.5× and 1.7× of that,
  and the pence bug leaves about 90×. Anything past 10× is explained.

  Deriving the condition removes the clearing logic as well: after a rebalance
  the pool is rebuilt and the ratio falls back to about one, so the note goes
  because the condition ended, not because something reset a key. The flag, and
  the hook in `index_engine` that cleared it, are gone.

  Four tests cover the property that made the failure possible, including one
  that puts a database in exactly the state of an already-migrated install and
  asserts the note still shows.

---

## v1.10.2

**Added**

- **A note above the cash table explaining the oversized pound pool**, on any
  database that was migrated out of pence. The pool is real money and the NAV
  counts it correctly — but it is roughly ninety times what buying whole shares
  should leave, because until v1.10.1 the index rounded down in steps a hundred
  times too coarse, and that remainder is still sitting in cash rather than in
  shares. On the real database: 14,143 GBP against the ~156 a correct allocation
  would have left, a drag of 0.00015% of the fund.

  **It takes itself down.** The notice is not a date or a hardcoded string: the
  migration raises a flag, and `index_engine` lowers it the moment a rebalance
  happens — which is exactly when the pool is reinvested, since a rebalance
  reallocates the entire NAV, cash included. Verified end to end against a copy
  of the real database: after simulating the January rebalance the GBP pool
  falls from 14,143 to 126.80, the notice disappears, and NAV moves by
  0.000000 USD.

  A clean database never shows it, so nobody who was not affected sees a warning
  about a bug that never touched them.

**Fixed**

- `db.set_meta` opened its own connection, which deadlocks if called from inside
  an open write transaction. Callers already holding a cursor now use
  `_set_meta(c, …)`; the public function is unchanged.

---

## v1.10.1

**Fixed**

- **London prices were being stored in pence and labelled as pounds.** The LSE
  quotes ordinary shares in GBX — 100 pence to the pound — and Yahoo passes that
  straight through, so AstraZeneca arrived as `11708` and was recorded as
  £11,708 rather than £117.08. Nothing in the response says which unit it is in:
  the batched download returns bare numbers, and the currency genuinely *is*
  GBP. Eight constituents were affected.

  **The NAV was not wrong.** That is worth stating plainly, because it is the
  first thing anyone assumes. The same inflated price decided how many shares to
  buy *and* valued them afterwards, so the error cancelled exactly — measured on
  the real database, UK holdings came to 8.6641% of the fund against a target of
  8.6643%. That is also precisely why the bug could sit there looking healthy.

  What it did corrupt is every figure that depends on the price alone:

  - **Share counts a hundred times too small** — the index held 11,192 shares of
    AstraZeneca where it should have held 1,119,200. Those counts became visible
    for the first time in v1.10.0's holdings table.
  - **The market value of any UK position you entered yourself would have come
    out a hundred times too large**, since your real share count would have been
    multiplied by a pence price treated as pounds. Nothing had been entered yet,
    so no position data was affected.
  - Shares-to-target for UK names, and a GBP cash pool inflated by rounding a
    hundred times more coarsely than the others.

  Prices are now converted at the moment they arrive, and existing databases are
  migrated once at startup: prices ÷ 100 and share counts × 100 together, so the
  market value — and therefore every NAV point ever recorded — does not move by
  a penny. Verified against the real database: the difference is exactly
  0.000000000. A copy is written to `portfolio-before-gbx-<timestamp>.db` first,
  because the rewrite has no undo.

  If you keep UK positions in the app, note that prices are now in **pounds**,
  so a cost basis entered in pence should be divided by 100.

---

## v1.10.0

**Added**

- **The index's actual book, under the NAV chart.** Every constituent with the
  number of shares the index holds, its price, market value and weight against
  target — plus the cash left over in each of the seven currencies. The index
  buys whole shares only, so every position leaves a remainder that stays as
  cash in the currency it was left in, and holdings plus that cash, marked at
  the latest close, *is* the NAV.

  The point is that the number can now be checked rather than trusted. A new
  `/api/index_holdings` endpoint publishes the ledger, valued through the same
  code path as the NAV series itself — the same forward-filled prices, the same
  FX, the same USD numeraire — because a second, subtly different valuation
  would produce figures that almost agree, which is worse than showing nothing.

  Four tests hold it to that: securities plus cash equals the published NAV to
  within floating-point noise, the ledger is marked on the NAV's own date, every
  holding is a whole number of shares with a non-negative cash remainder, and
  the weights plus cash account for the whole fund. Measured against the real
  series, the two agree to about 1 part in 10^16.

- **The ticker tape stops while you read it.** Hovering pauses it; so does
  focusing it, since the tape is now reachable by keyboard and someone who
  cannot use a mouse could not stop it at all before.

---

## v1.9.2

**Fixed**

- **The build guide wasted most of a maximised window, and had been shrinking
  its own diagrams.** The stylesheet said figures, tables and code blocks should
  break out of the prose column to the full width. They never did. The selectors
  were written `.flow > figure`, but a figure lives inside
  `<section class="part">`, not directly in `.flow` — and the rule above capped
  `.flow > *`, the sections themselves, at the reading measure, so nothing
  inside one could have been wider even had the selector matched.

  Nothing about that fails visibly; the page just looks deliberate and the
  diagrams look small. Every diagram in the guide is drawn at 900px and was
  being displayed at 578 — a third of the detail thrown away — and the wide
  comparison tables were folded into a column meant for prose.

  Diagrams, tables and code now use the full column: 1140px on a wide screen,
  835px in the app's own guide window, up from 578 everywhere.

**Changed**

- **On screens wider than 1500px the asides move into the margin** beside the
  text they annotate, rather than interrupting the argument to sit in the middle
  of it. They were already the "did you know" boxes — *The thing that will
  confuse you first*, *What you do not need yet* — so the empty space is filled
  with the writing that most wants to be there, not with filler.

  Body text stays at 66 characters per line at every width. That is the measure
  a reader can actually follow, and widening it to fill a monitor would make the
  page worse, not more balanced.

---

## v1.9.1

**Fixed**

- **"Start at login" never showed a tick, whether it was on or off.** It is a
  checkbox menu item and always was; what was broken is the state it read back.

  Windows stores autostart as a command line in the registry, and Electron wrote
  this app's entry *unquoted*:

  ```
  T:\Software\Horizon\Horizon Holdings\Horizon Holdings.exe --hidden
  ```

  The installation path contains spaces, so when Electron read the key back it
  could not tell where the executable name ended. `getLoginItemSettings()`
  returned `launchItems: []` — it did not see the entry at all — and so reported
  the setting as off for an entry sitting in the registry working. Clicking the
  item toggled the real setting correctly every time; only the tick was wrong,
  which is the one part a user can see.

  Autostart is now read and written directly on Windows, with the path properly
  quoted. Writing it also repairs the unquoted entry left behind, since an
  unquoted path with spaces leaves Windows guessing where the program name ends.
  macOS and Linux keep Electron's API, which works correctly there.

  Any application whose install path contains a space hits this, which on
  Windows is most of them.

---

## v1.9.0

**Added**

- **The installer asks before putting an icon on your desktop.** A checkbox on
  a new page after the install location, ticked by default because that is what
  Windows installers do, but yours to untick.

  The awkward part is not the checkbox. An *update* runs the same installer
  silently, with no user and no dialogs, so a naive version would read an
  unticked box on every update and delete the desktop icon of someone who wanted
  one — or put one back, every release, on the desktop of someone who did not.
  The answer is recorded when a human gives it and replayed on silent installs.
  Uninstalling deliberately leaves that one registry value behind, because an
  update runs the old uninstaller before the new install, and erasing the answer
  there would lose it moments before it is needed.

**Fixed**

- **The repository could not build its own installer.** `.gitignore` said
  `build/`, which matches a directory of that name at *any* depth, so it had
  been silently excluding `desktop/build/` — electron-builder's build resources
  directory, holding the application icon and now the installer script. Those
  are source, not output. Everything existed on the author's machine, so nothing
  ever looked wrong; a fresh clone of this public repository simply could not
  produce an installer, and had no app icon. The rule is now anchored to the
  repository root (`/build/`), the resources are committed, and a test asserts
  they are tracked. Exactly the same failure as `preload.js` missing from the
  packaged files list in v1.3.0: works here, absent for everyone else, silent
  either way.
- **Company names in "My Positions" stayed in Chinese in the English
  interface.** The API had been returning both names since v1.6.0; the table
  simply rendered the Chinese one. Searching now matches either name whatever
  the interface language, since someone reading the English page may still know
  a company by its Chinese name.

---

## v1.8.0

The first release that existing installs can take automatically — v1.7.0 added
the updater, and this is the version it will offer.

**Added**

- **A menu bar: File, View and Help.** Everything the app could do lived in the
  tray icon, which is the same mistake as putting "Import database" only there:
  nobody right-clicks a tray icon to answer "what version is this?". The menu
  carries the same commands, plus **Help → About**, which is where that question
  has been answered by convention for forty years. Check for updates is in Help,
  and reports its own progress in both places at once.
- **The version is in the window**, in the masthead beside the guide link. It
  was technically there before — 10.5px, grey, in a row of controls far down the
  page — which the person looking for it correctly reported as not being there.

**Changed**

- **The page uses the window.** The content was capped at 1240px, chosen when
  this was a web page, where a narrow measure is a virtue. In a 1500px
  application window it left 130px of empty background down each side while the
  positions table crushed thirteen columns into what was left.
- **The positions table gives its space to the things that need it.** Table
  headings are nowrap throughout the page, which is right for short ones but
  meant "Shares to target" and "Actual weight" each reserved a full line of
  width — 133px and 113px — for columns showing six characters. That width came
  out of Company (101px) and Region (96px), which wrapped to several lines and
  pushed every row to 114px tall. Numeric headings now wrap onto two lines, the
  numeric columns are held to a fixed width, and Region no longer breaks across
  lines. Company went from 101px to 344px and rows from 114px to 58px.

**Fixed**

- **The positions table still showed Chinese exchange names in English.** The
  same bug fixed in v1.7.0 for the constituents table, in a second place that
  was missed — and the test written for it only checked the first table, so it
  passed. Both tables now go through the language helper, and the test checks
  both.
- The guide shipped inside v1.7.0 still announced "v1.6.0" in its masthead and
  colophon. Now checked by a test against `desktop/package.json`, along with the
  changelog having an entry for the version being released.

---

## v1.7.0

**Added**

- **The app updates itself.** It checks for a new version fifteen seconds after
  launch and every six hours after that, and offers the update rather than
  taking it: nothing is downloaded until you say yes, and nothing is installed
  until you say yes again. A check that finds nothing is silent unless you
  asked for it from the tray. Until now the only way to get a fix was to
  uninstall, find the Releases page, and download 116 MB by hand — four steps
  and a decision, for a fix you had not heard about.

  The backend is stopped and *waited for* before the installer runs. It lives
  inside the directory the installer replaces, and on Windows a running process
  holds its own executable open, so "asked it to stop" is not "it has stopped".

  Your database, settings and NAV history are untouched by an update — they
  live in the per-user data directory, never in the install directory. That
  separation is why replacing the install directory wholesale is safe.

- The tray's update entry reports its own state — checking, downloading with a
  percentage, or ready to install — instead of being a menu item that gives no
  sign anything happened.

**Fixed**

- **Sector and country names stayed in English after switching to Chinese.**
  Both charts were built once, at the top level of the script, so there was no
  function to call to relabel them. They are now built inside functions the
  language switch calls, like every other render on the page. The sector drift
  chart at the bottom had the same symptom for a different reason — it lived in
  a function, but the switch never called it.
- **Exchange names ignored the language entirely.** The table printed the
  Chinese name whatever the language, and the filter dropdown fell back to the
  raw key — which is a code like `SIX`, not a name. Every exchange now has a
  real name in both languages, and the notes beside them too.
- **The same names rendered in two different fonts.** The sector chart asked for
  Inter at 11px, the country chart for Inter at 12px, and the drift chart asked
  for nothing at all, so it inherited the monospace default — the same eleven
  sector names in two typefaces on one page, in English as much as in Chinese.
  There is now one font for every category name in a chart, with Chinese
  fallbacks named explicitly rather than left to the browser.

**Documentation**

- Part 13, updating what you shipped: why almost every small project stops at
  the first release, the five steps every self-updater performs in every
  language, the metadata file people forget to upload and the silent "you are
  up to date" that follows, the defaults worth refusing, the fact that the first
  version with an updater cannot deliver itself, an honest section on updaters
  as a remote code execution channel and what going unsigned costs, how to test
  a feature that needs two versions and a network, and where to start in Java,
  .NET, Go, macOS and Linux. Parts 13–17 renumbered to 14–18.

**Note for existing users**

Copies at v1.6.1 and earlier were built before the updater existed and cannot
update themselves. Install this version by hand once; from then on it will
offer updates on its own.

---

## v1.6.1

Three bugs found by running the installed app, none of which the test suite
could have seen. All three shipped in v1.6.0.

**Fixed**

- **The NAV chart never appeared.** A careless rename turned `st.base_ccy` into
  `stot.base_ccy` inside `renderNav()`. That function is wrapped in a try/catch
  which hides the panel on failure — a deliberate choice, so one bad section
  cannot take the page down with it — so the entire chart and its six KPIs
  vanished silently, with nothing logged and no error on screen. A guard that
  degrades quietly also hides the bug it degrades around.
- **Switching language reset the status bar to "Connecting…" for good.** The
  element carried `data-i18n="status.connecting"` so its first paint would read
  correctly before any request finished. Once live status replaced it the
  attribute stayed, and `applyI18n()` re-applies every `data-i18n` on the page
  at each language switch — so a working status bar reverted to "Connecting…"
  and nothing ever put it back. The app looked like it had lost its backend.
  Status is now written through `setStatusLine()`, which drops the attribute,
  and `setLang()` re-runs `loadStatus()` so the text still follows the language.
- **Switching language added a tray icon each time.** `Tray` is a live shell
  icon, not a value: constructing another adds a second icon and the first stays
  put, because the shell owns it and dropping the JavaScript reference changes
  nothing. The language handler called `buildTray()` to pick up the translated
  menu, so English → Chinese → English left three icons, two stale and labelled
  in the wrong language. The handler now re-labels the existing tray.
- The window's language is announced to the shell at startup, not only when the
  switch is clicked. Relaunching after choosing Chinese came back as a Chinese
  window with an English tray menu.

**Added**

- Eight tests over the two files that had none, because neither is reachable
  from a unit test: the page is one inline script with no build step, and the
  Electron main process cannot be imported outside Electron.
  - A miniature no-undef check that scans the page's script for identifiers it
    never declares. This is the one that would have caught `stot` — and it does:
    reintroducing the typo fails it by name.
  - A rule that no element is both `data-i18n` translated and written by script,
    which is the general form of the status-bar bug.
  - Structural checks that a `Tray` is constructed in exactly one place and that
    the language handler re-labels rather than rebuilds. These read source text
    rather than run it; weak evidence of correctness, strong evidence of intent,
    and they carry the reason with them.
- `desktop.log` records when a tray icon is created. Duplicate icons are only
  visible by eye, so the log is the one place the invariant can be checked.

---

## v1.6.0

**Changed**

- **The application interface is now English by default**, with a switch in
  the header for Chinese. It was Chinese-only, which sat oddly beside a build
  guide written in English.

**Added**

- All 78 companies now carry English names, industries and moat notes
  (`universe_en.py`), served by the API alongside the Chinese originals. The
  page's copy of that data is regenerated from `universe.py` by script rather
  than by hand, so the two cannot drift apart.
- `static/lib/i18n.js`: 177 interface strings in both languages, with a
  fallback that shows the key rather than a blank when one is missing.
- The tray menu and notifications follow the same setting. The first-run
  database prompts stay bilingual on purpose — they appear before anyone has
  expressed a preference, and getting that dialog wrong loses data.
- Ten tests for the dictionary: identical keys in both languages, no English
  string left containing Chinese, matching placeholders, and locale resolution.
  A translation fails as one label in a panel nobody looked at, in a language
  the author does not read; those checks are mechanical for that reason.

**Documentation**

- Part 15, reading the source: how to approach an unfamiliar codebase, a
  reading order for this one, and nine experiments that each make one idea
  from the guide concrete — including deliberately breaking the missing-price
  rule to see the plausible wrong number it exists to prevent.

---

## v1.5.1

No functional change. Part 14 of the guide was written with one specific
future project in mind and had over-fitted to it — two of its sections were
effectively a tutorial for that one app rather than a method anyone could
apply. Corrected:

- The "what does your app need" table now compares four sketch application
  types (tracker, editor, instrument, batch tool) instead of one, and asks the
  reader to write their own column. Only one row is true for all four, which
  makes the point better than any single example could.
- The section on domain invariants is now general — what a property is, why it
  catches cases examples never will, a table across seven domains, and the
  name (property-based testing) plus libraries to look up. The worked example
  is this project's own conservation-of-money test rather than borrowed from
  elsewhere.
- The packaged-resource trap keeps its Java illustration but now names the
  .NET, Go and Node equivalents, plus the search terms to find your own.

---

## v1.5.0

**Added**

- **Closing the window now says so.** Closing hides the app to the tray so the
  daily 18:00 fetch keeps running — which is deliberate, but an app that
  ignores the close button without explaining looks either broken or closed.
  A notification now appears the first time, and the tray tooltip carries the
  standing reminder. First time only: a message that always appears is a
  message nobody reads.
- Settings persist in `settings.json`, written via a temporary file and an
  atomic rename so a crash mid-write cannot leave an unparseable file.
- `AppUserModelId` is set explicitly, without which Windows may attribute
  notifications to "electron.app" or not show them at all.

**Documentation**

- Part 14, building something else: which parts of this architecture are
  specific to one library constraint and should not be copied, a toolchain
  translation table for Java and Node, JSON-versus-database trade-offs with
  the atomic-write pattern, and a worked comparison against an Enigma machine
  — including the two properties that make it unusually testable.
- Part 15, when you get stuck: diagnosing which kind of stuck you are in,
  reading a stack trace from the correct end, halving the problem, searching
  effectively, and asking a good question.

---

## v1.4.0

A review-and-consolidate release. No new user-facing capability; the point was
to make the next change safe rather than to add another one.

**Added**

- **A test suite.** 52 backend tests (pytest) and 22 frontend tests (Node's
  built-in runner, no dependencies). The most valuable one deliberately
  reproduces a broken situation: seed the index, remove the price of a held
  position, and assert the day is *refused* rather than written.
- `static/lib/portfolio-lib.js` — the page's currency, formatting and timeframe
  logic, extracted so it can run outside a browser.

**Fixed**

- **First-run import accepted any file.** The tray import validated that the
  chosen file was really a SQLite database; the first-run path never did, so
  selecting a PDF copied it over `portfolio.db` and the app then failed to
  start, with an error several steps from the mistake. Both paths now share one
  `pickDatabaseFile()`.

**Changed**

- Frontend logic that read hidden page variables now takes its inputs as
  parameters. The page keeps one-line adapters, so no call site changed — the
  functions became testable and easier to read at the same time.

**Documentation**

- Part 09, knowing it works: what a test is for, three layers with this
  project's real proportions, and a section on frontend testing specifically —
  including why "hard to test" is a fact about the code, not about testing.
- Part 10, keeping it changeable: why refactoring has to be continuous, the
  habits that make it cheap, and an argument that design principles are
  diagnostics to reach for when something hurts, not a syllabus to master
  before writing anything.

---

## v1.3.0

**Added**

- **"Import database…" button in the window itself**, next to Save / Export /
  Backup. It already existed in the tray menu, which turned out to be the same
  as not existing: the person who asked for the feature went looking for it in
  the app, did not find it, and assumed it had never been built.

  A page cannot open a native file dialog or restart a process, so this needed
  a preload bridge (`desktop/preload.js`) exposing exactly two named functions
  over `contextBridge` — never `ipcRenderer` itself. The button is hidden when
  `window.desktop` is undefined, which is also how the page detects it is
  running in the desktop app rather than a browser.
- The app version now appears in the window, not only the tray.

**Fixed**

- `preload.js` was missing from electron-builder's `files` list. It would have
  worked in development and silently vanished from the installed app, taking
  the new button with it and reporting nothing.

---

## v1.2.1

No functional change. The build guide ships inside the application, so
improving it changes the product and earns a release.

**Documentation**

- How `.gitignore` actually works: pattern rules, and the rule that catches
  everyone — ignoring a file that is already tracked does nothing, because
  `.gitignore` only applies to files git is not already following.
- Committed secrets: why "nobody reads my repository" is not protection, and
  the recovery order that most people get backwards. Rotate the credential
  first; rewriting history is tidying up afterwards, not the fix.
- Installing the GitHub CLI on Windows, macOS, and Linux, plus the `PATH`
  staleness that makes a freshly installed tool appear missing.
- HTTPS versus SSH: what each proves, what each costs, and when to switch.
- Licensing: what "no licence" actually means, the three families, and the
  one question that picks between them.

**Legal**

- Added `LICENSE` (MIT).
- Added `THIRD-PARTY-NOTICES.md`. The bundled fonts are under the SIL Open
  Font Licence, which requires the licence text to be distributed with them —
  an obligation this project had not been meeting.

---

## v1.2.0

**Added**

- **Import a database at any time**, from the tray menu. Previously the only
  chance to bring existing data in was the first-run prompt, so anyone who chose
  "start fresh", changed machines, or wanted to restore a backup had to quit,
  delete a file inside an AppData folder by hand, and relaunch.

  The flow is deliberately conservative, because it replaces live data: it
  rejects any file whose header is not `SQLite format 3` *before* touching the
  original, backs the current database up to `portfolio-replaced-<timestamp>.db`,
  stops the backend and waits for the process to actually exit (Windows keeps the
  file handle open past the kill), clears `-wal`/`-shm` sidecars belonging to the
  replaced database, then restarts and reloads the window.

**Documentation**

- The build guide gained three parts: keeping track of changes (how the need for
  version control emerges from a project that lacks it), getting software to
  other people (the developer/user split, tags, releases), and an honest account
  of building this with an AI assistant — including the three bugs it wrote that
  reached a built artifact.
- README now splits its first screen by audience: users go to Releases and need
  nothing installed; developers get clone-and-build instructions.
- This project is now under version control, which it was not for its first two
  releases.

---

## v1.1.0

**Added**

- The build guide ships inside the application, served at `/guide` and opening in
  its own window from the tray or the page header. Works with no network.
- Overlay-style scrollbar: invisible at rest, fading in only while scrolling, so
  the window stops reading as a web page in a frame.
- Version number shown in the tray.

**Changed**

- The tray's single ambiguous "Fetch now" became two named actions, because the
  app has two independent pipelines on different schedules: daily prices and NAV,
  and quarterly fundamentals. Both now report what they did rather than
  succeeding or failing silently.

**Fixed**

- First-run database import silently did nothing in the packaged app, because the
  path it searched resolved inside the installation directory rather than the
  project folder. Combined with a launch after the daily fetch hour, this seeded
  a second, discontinuous NAV series that looked entirely legitimate.
- Dismissing the first-run prompt with Escape or the window close button selected
  "start fresh" — the destructive option. Cancelling now quits and changes
  nothing.

---

## v1.0.0

First packaged release. Electron shell supervising a PyInstaller-frozen FastAPI
backend: runtime port selection, readiness polling, tray with minimize-to-tray so
the daily scheduler survives closing the window, single-instance lock, and
process teardown that does not orphan the backend.
