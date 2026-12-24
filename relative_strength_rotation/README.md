# Relative Strength Rotation

> **Status (December 2026): being retired.** The 2-hour live version is scheduled to stop trading
> after the 2026-12-31 close. The account moves to the **[50/50 momentum blend](../momentum_blend/README.md)**,
> which keeps this strategy's ranking rule at a monthly cadence as one of its two halves.
> [Why it's being retired](#why-its-being-retired-december-2026) is explained below.

A systematic momentum/rotation strategy over a halal-screened equity universe. It ranks stocks
by trailing return, holds an equal-weighted basket of the top performers, and periodically
rotates out of laggards and into whatever is currently strongest. Two variants of it exist here:
a slower **monthly** version (research-only / dry-run) and a faster **2-hour intraday** version
that has traded real money live since 2026-10-05 (scheduled to stop after the 2026-12-31 close).

## Why it's being retired (December 2026)

In December 2026 every strategy in this repo was re-tested side by side under the same rules: a
cash account, long only, T+1 settlement, 5 bps per side, 2010–2026. The full write-up is in
[strategy_comparison/STRATEGY_REVIEW.md](../strategy_comparison/STRATEGY_REVIEW.md). The 2-hour
rotation came out last, and the reasons all point the same way:

1. **It loses money, and the loss isn't just costs.** At 5 bps per side it returns **−20.4% a
   year**. With zero costs it still returns −0.3% a year. It lost money in **every calendar year
   since 2010**.
2. **The signal points the wrong way at short horizons.** The
   [frequency experiment](relative_strength_rotation_frequency_experiment.ipynb) found a *negative*
   information coefficient at every rebalance horizon from 1 to 24 hours. The
   [minute-level backtest](relative_strength_rotation_minute_backtest.ipynb) found short-term
   reversal, not momentum, at every lookback from 5 to 120 minutes. There, every configuration lost
   money at costs of 1 bp or more (the best breakeven was 0.68 bp).
3. **Cash-account settlement starves it.** Each 2-hour sale leaves its proceeds unsettled until
   the next day, and the strategy only spends settled cash (which is what keeps it free of good-faith
   violations). So by mid-morning most of the account sits idle: **11% invested on average** in the
   re-test. The live account showed exactly this on 2026-12-03, with 19 sells and 0 buys.
4. **Changing the intraday speed doesn't fix it.** The best intraday strategy tested (8-hour
   momentum + trend filter) still trailed simply holding the whole list equal-weight by 8.8% a year
   (t = −2.6).

| 2010–2026, original 129 stocks, 5 bps/side, T+1 | CAGR | Sharpe | Worst drawdown | Turnover/yr |
|---|---|---|---|---|
| Relative strength rotation, **2-hour (was live)** | **−20.4%** | −1.65 | −98.0% | 225× |
| Relative strength rotation, **monthly** (same ranking rule) | 25.0% | 0.98 | −35.4% | 6.2× |
| **[50/50 momentum blend](../momentum_blend/README.md)** (monthly rotation + vol-adjusted momentum) | 23.3% | **1.04** | **−32.9%** | 5.3× |
| Equal-weight universe (benchmark) | 18.7% | 1.01 | −35.1% | 0.1× |

**What carried over.** The ranking idea itself was fine. Run monthly (top 10 by 3-month return),
it's one of the best strategies in the repo, and the strongest on the expanded 454-stock halal list.
Its weaknesses are concentration (10 stocks) and bad years like 2022 (−27% on the long test). The
blend pairs it 50/50 with volatility-adjusted momentum, which held up in 2022. The result is a
higher Sharpe and a smaller worst drawdown than either half alone. See the
**[momentum blend README](../momentum_blend/README.md)** for how it works, its backtest and its
projected returns.

The rest of this README documents the rotation strategy as it was built and run.

## The question

Cross-sectional momentum (buying recent relative winners) is one of the most replicated
anomalies in equity markets at monthly/quarterly horizons. The question this project actually
asks is narrower and more practical: **does that same ranking rule — rank by trailing return,
hold the top decile — still carry a tradeable edge when the lookback and rebalance cadence are
compressed from months down to hours, once real transaction costs are priced in?** Compressing
the horizon multiplies the number of decisions (and therefore cumulative cost) by orders of
magnitude for the same underlying signal, so a gross-positive backtest at any one cadence isn't
by itself evidence the strategy survives being run that fast. That's the question the frequency
experiment below was built to answer directly, rather than assume.

## Key findings

- **The 2-hour intraday cadence that is currently live does not have a validated statistical
  edge.** A dedicated backtest across 5 rebalance cadences (1-24 hourly bars) found **negative
  information coefficient at every horizon tested**, and — modeling a realistic 5bps round-trip
  cost — only the *slowest* cadence tested stayed net-profitable; faster rebalancing did not
  help, it just paid more in costs against a signal that wasn't there. See `relative_strength_rotation_frequency_experiment.ipynb`.
- This finding, not a hunch, is what motivated the pivot to microstructure-feature research in
  `../intraday_microstructure/` — see that project's README for what came out of taking the
  negative result seriously instead of re-tuning the same signal.
- The strategy has run with real money since **2026-10-05**, a period after every backtest's
  data window. The December 2026 re-test (above) confirmed the negative finding, and the
  live account showed the settlement problem directly. It is being retired in favour of the
  [50/50 momentum blend](../momentum_blend/README.md).

## How it works

**Universe.** All tickers marked `Stock` (not ETF) in `equities-list.csv` at the repo root — 131
candidates as of this writing, shared with every other strategy in this project. This is a list
of halal *candidates* only; it is not a live compliance screen, and names can be added/removed
over time (see `STRATEGY.md`-style notes in `intraday_microstructure/` for an example of a name
being removed mid-flight).

**Signal — trailing return.** For each ticker, score it by its trailing price return over a
lookback window, with no "skip" period:

```
score(ticker) = price[t] / price[t - lookback] - 1
```

- Monthly variant: lookback = `LOOKBACK_MONTHS` = 3 months, evaluated once on each month's first
  NYSE trading session.
- Intraday variant: lookback = `LOOKBACK_BARS` = 6 hourly bars (~1 trading day), evaluated every
  `REBALANCE_INTERVAL_HOURS` = 2 hours during market hours. Six bars over a two-bar rebalance
  keeps the same 3:1 lookback-to-rebalance ratio as the monthly version, just rescaled to hours.
  Ranking bars come from the **Alpaca Market Data API** (`alpaca_common.py`), not IBKR — switched
  2026-11-28 after IBKR/TWS needing a persistent, logged-in desktop session repeatedly caused
  missed cycles (TWS simply not running when cron fired, or connection timeouts mid-fetch).
  Alpaca needs only a static API key/secret pair sent as HTTP headers, no session to babysit, and
  fetches the whole 131-ticker universe in a single batched request instead of IBKR's
  one-ticker-at-a-time loop — a fetch that used to take 4-5 minutes now takes well under a
  second. Uses the SIP feed (the full consolidated tape), which the free plan serves as long as the
  requested data is more than ~15 minutes old; every request ends 16 minutes before now. Since SIP
  covers all 23 hours of the 23/5 schedule, only bars whose close falls in a regular NYSE session
  are ranked — the strategy is designed and backtested on regular-session closes. (It ran on IEX,
  ~2-3% of volume, until 2026-12-15; only the rejected `delayed_sip` value had been tried.)

**Selection.** Rank all scoreable names and take the top `TOP_N` = 10, equal-weighted. If fewer
than `MIN_UNIVERSE` = 15 names have a valid score at decision time (e.g. a data gap), the
strategy **holds the previous basket unchanged** rather than trade into a thin, unreliable
ranking — this fallback has fired many times in live operation (see the `.log` files) and is a
deliberate safety behavior, not a bug.

**Position sizing.** The strategy tracks its own net asset value — not the whole brokerage
account, only the capital it has deployed itself:

```
managed_NAV = settled_free_cash + Σ (shares_held[t] × last_price[t])   for t in universe
```

Any pre-existing or outside position in the account (another strategy's holdings, a position in
a ticker later removed from the universe, etc.) is deliberately excluded from this sum and left
completely untouched — see `managed_nav()` / `build_orders()` in `rotation_common.py`.

Target size per selected name, then an order per ticker to close the gap:

```
target_value_per_name = managed_NAV × INVESTABLE_FRACTION / TOP_N      (INVESTABLE_FRACTION = 0.98)
target_shares[t]       = target_value_per_name / price[t]   if t is selected, else 0
order_shares[t]        = target_shares[t] - current_shares[t]
```

A buy/top-up order is refused outright if its notional would exceed `MAX_ORDER_FRACTION_OF_NAV`
(15%) of NAV — a sanity cap against acting on bad price/NAV data. Sell orders are never capped
this way, since a sell only *reduces* risk; blocking one would strand an unwanted position.
Orders below `MIN_TRADE_NOTIONAL` ($1) are skipped as not worth the trade.

**Execution (intraday/live only).** Orders are limit orders priced off the ranking-fetch price,
offset by `LIMIT_OFFSET_BPS` (100bps as of 2026-10-15 — buy up to 1% above last, sell down to 1%
below) to make them reasonably likely to fill without chasing the market. Webull's fractional-
share order rules impose their own quirks on top of this — see `webull_common.py`'s module
docstring for everything that was reverse-engineered by trial against the real API (field names,
the 5-decimal share-quantity limit, the "must be marketable" rule for sub-1-share orders, etc.).

**Realized P&L.** Computed once per cycle, only from that cycle's sells, against Webull's own
reported cost basis (the source of truth for what was actually paid, fetched fresh *before* any
sell executes that cycle):

```
realized_PnL = Σ (sell_price[t] - cost_basis[t]) × shares_sold[t]      over sells this cycle
```

**Safety mechanisms**, all in `webull_common.py` / the live scripts, briefly:
- *Settled-cash-only NAV* — the strategy only ever counts settled cash as spendable, never
  unsettled proceeds from a recent sale, which makes a Good-Faith Violation structurally
  impossible rather than merely unlikely (at the cost of some capital sitting idle in
  post-sale settlement limbo — see the dashboard's data notes for a worked example).
- *Idempotency* — time-based for the intraday script (won't re-rebalance until
  `REBALANCE_INTERVAL_HOURS` have passed), month-based for the monthly script.
- *Kill switch* — touch `KILL_SWITCH_WEBULL_INTRADAY` (or the monthly equivalent) to pause a
  script without touching its code.
- *Scheduled-time sanity check* — the intraday script refuses to trade if the wall-clock time
  it's running at isn't within 10 minutes of one of its four intended slots (8:30/10:30/12:30/
  14:30 CT), added after a WSL virtual-clock drift issue caused cron to fire it off-schedule
  (see the comment above `SCHEDULED_TIMES_CT` in the script).
- *Triple-gate live authorization* — placing a real order requires `DRY_RUN = False` in the
  script **and** `--confirm-live` on the command line **and** `CONFIRM_LIVE=YES` in the
  environment, all three at once, deliberately redundant against an accidental live run.

## What's been learned (see linked notebooks for full detail)

The 2-hour intraday cadence was chosen by analogy to the monthly version's 3:1 lookback:rebalance
ratio, not validated against data before going live — the frequency experiment above was run
*after* the live script, as a post-hoc check. That ordering (ship first on a reasonable-looking
analogy, validate second) is itself worth being explicit about: it's why the negative-IC finding
reads as a real correction rather than a design choice that was already known to be weak.

## File structure

```
relative_strength_rotation/
├── README.md                                        — this file
├── relative_strength_rotation_ibkr_backtest.ipynb    — monthly strategy backtest (2009-2026 hourly bars)
├── relative_strength_rotation_intraday_backtest.ipynb— single-cadence (2h) intraday backtest (1 month of minute bars)
├── relative_strength_rotation_frequency_experiment.ipynb — tests 5 rebalance cadences + signal-decay (IC) analysis; the negative-IC finding above
├── relative_strength_rotation_minute_backtest.ipynb  — 1-minute cadence test with costs and T+1 settlement; no edge at any configuration
└── live/
    ├── rotation_common.py                — shared signal/ranking/order-sizing logic (both monthly & intraday)
    ├── webull_common.py                  — Webull API integration: auth, balances/positions, order placement, Windows toast notifications
    ├── alpaca_common.py                  — Alpaca Market Data integration: ranking-bar fetch for the live intraday script (see below)
    ├── relative_strength_rotation_live.py        — monthly strategy, IBKR execution (DRY_RUN only, never gone live)
    ├── relative_strength_rotation_email.py       — monthly strategy, emails suggested trades for a hypothetical $150 portfolio (no real orders, ever)
    ├── relative_strength_rotation_webull.py      — monthly strategy, Webull execution (DRY_RUN only, not currently scheduled)
    ├── relative_strength_rotation_webull_intraday.py — the real-money script (2-hour cadence, Webull execution, Alpaca ranking data); scheduled to stop after 2026-12-31
    ├── rotation_dashboard_snapshot.py    — builds a JSON snapshot for the (separate, hypothetical-portfolio) website dashboard
    ├── build_dashboard.py / dashboard_template.html / dashboard.html — real-money performance dashboard for the live strategy (see below)
    ├── *_credentials.env(.example)       — Webull/email/Alpaca API credentials (the non-`.example` files are gitignored)
    ├── conf/token.txt                    — cached Webull auth token (gitignored)
    ├── *.log, *_cron.log, *_state.*, *trade_log.*  — runtime logs/state (all gitignored; the trade logs are the closest thing to a ledger)
    └── trade_popups/                     — one HTML detail page per live trade cycle, opened by clicking the Windows toast notification
```

**The live dashboard** (`live/dashboard.html`) shows the strategy's own managed capital only —
portfolio value, free cash, total P&L since inception, a buy/sell log, and key stats (max
drawdown, a small-sample Sharpe) — explicitly excluding every other holding in the brokerage
account. It regenerates every 30 minutes via cron (`build_dashboard.py`) and auto-refreshes in
the browser every 5 minutes. Open it directly in a browser; no server required.
