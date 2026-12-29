# halal-stock-strat

A collection of systematic equity trading strategies, built and researched end-to-end over a
Shariah-screened universe: signal design, backtesting, cost/feasibility analysis, and live,
real-money execution. The folders below are the actively developed, most-documented projects; the
notebooks at the repo root are earlier single-signal explorations that came before them.

**Universe.** `equities-list.csv` lists ~131 candidate halal stocks (plus a few ETFs used as
benchmarks/hedges), and `equities-list-additions.csv` proposes ~325 more (screened against halal
funds' holdings, tradable on Webull, liquid). The live strategy trades the combined, reviewed list
of 454 in [`momentum_blend/universe.csv`](momentum_blend/universe.csv). These are *candidate*
lists, not a live compliance screen: names are added and removed over time, and every notebook
here treats Shariah compliance as something to verify independently, not something the ticker
list guarantees.

## Featured projects

### [`momentum_blend/`](momentum_blend/) — 50/50 momentum blend (the live strategy from Jan 2027)

A monthly, long-only momentum portfolio of ~31–36 stocks. Half the money holds the top 26 stocks
by **volatility-adjusted momentum** (12-month return ÷ 60-day volatility); the other half holds the
top 10 by **3-month return** (monthly relative strength rotation). It rebalances once a month with
a 25% band, buys only with settled cash (no margin, no shorting), and tracks its own positions in a
ledger, separate from anything else in the account.

- **Backtest (2017-03 to 2026-12, 454 stocks, point-in-time liquidity rule):** 34% a year, Sharpe
  1.13, worst drawdown −39%. On the longer 2010–2026 check (smaller list): 23% a year, Sharpe 1.04,
  worst drawdown −33%.
- **Expectations:** the backtest is flattered by applying today's list backwards; the README's
  base-case projection is ~14% a year, with about a 1-in-3 chance of a losing year.
- **Live:** replaces the 2-hour rotation below, first live rebalance **2027-01-04**. Runs on
  GitHub Actions against a Webull cash account (`momentum_blend/live/`), with an encrypted ledger,
  a read-only after-run check, and a public dashboard (percentages only, no amounts):
  **<https://mmiah00.github.io/halal-stock-strat/blend/>**

### [`strategy_comparison/`](strategy_comparison/) — every strategy in this repo, on equal terms

The root-level notebooks couldn't be compared as they stood: most assumed zero costs, several had
never been run, and each used its own timing. This folder re-runs every strategy through one
engine ([`engine.py`](strategy_comparison/engine.py), rules in
[`strategies.py`](strategy_comparison/strategies.py)) with the same universe, halal constraints
(long only, no leverage, cash earns 0%), T+1 settled cash, 5 bps per side, and next-open fills,
over 2010–2026. The write-up is [`STRATEGY_REVIEW.md`](strategy_comparison/STRATEGY_REVIEW.md).

| Notebook | Question |
|---|---|
| [`strategy_comparison.ipynb`](strategy_comparison/strategy_comparison.ipynb) | Which strategy should replace the live 2-hour rotation? |
| [`vix_and_universe.ipynb`](strategy_comparison/vix_and_universe.ipynb) | Does VIX help volatility-adjusted momentum? Does a bigger halal list? |
| [`expanded_universe_comparison.ipynb`](strategy_comparison/expanded_universe_comparison.ipynb) | Does the expanded ~454-stock list change the ranking, once look-ahead bias is removed? |

**Key findings:** the live 2-hour rotation, run as a cash account must run it, lost money in every
calendar year since 2010 (−20% a year at 5 bps per side; about 0% even at zero cost), because each
sale leaves the proceeds unsettled. All the intraday and short-holding strategies lose to costs,
settlement, or both. Only the monthly momentum family beats the equal-weight universe (+3 to +7% a
year after costs, suggestive rather than statistically proven). VIX-based exposure rules cut
drawdowns but cost 3–7 points of return a year. On the expanded list, much of the apparent gain was
look-ahead bias. With a point-in-time liquidity rule, monthly relative strength rotation held up
best (~40% a year, Sharpe ~1.1, but −16% in 2022), volatility-adjusted momentum was steadier in bad
years (+9% in 2022), and a 50/50 blend of the two kept most of both, which is the live strategy.

### [`relative_strength_rotation/`](relative_strength_rotation/) — cross-sectional momentum rotation (live Oct–Dec 2026, replaced)

Ranks the universe by trailing return and rotates into an equal-weighted basket of the current
top performers, at two cadences: a monthly research variant and a 2-hour intraday variant that
traded real money live from **2026-10-05** to the **2026-12-31** close, when the momentum blend
above replaced it. The central question: does a monthly-horizon momentum ranking rule still carry a tradeable edge when compressed to an intraday cadence, once
realistic transaction costs are priced in?

**Key finding:** no — a dedicated frequency experiment found **negative information coefficient
at every rebalance horizon tested** (1-24 hourly bars), and once a realistic 5bps round-trip
cost is modeled, only the *slowest* cadence tested stayed net-profitable. That result, not a
hunch, is what motivated the microstructure project below; the later strategy comparison then
showed that T+1 settlement alone makes the 2-hour cadence unworkable in a cash account.

### [`intraday_microstructure/`](intraday_microstructure/) — does order flow and price/volume microstructure predict near-term returns?

A direct response to the rotation finding above: rather than keep tuning the same cross-sectional
momentum signal at higher frequency, this asks a more basic question from scratch — does a
stock's own recent price, volume, and trade-level behavior predict its near-term return at all,
and in which direction? Answered empirically via information coefficient across three
increasingly data-rich phases (1-minute bars → feature-augmented bars → individual trade ticks),
each phase a direct response to the previous one's limiting factor.

**Key finding:** a real, short-horizon reversal effect exists and gets more tradeable as more
information is added — gross edge went from +1.76bps (cost-breakeven ~1bps) at the simplest
phase to +8.94bps (surviving ~5bps of cost) once order-flow imbalance was added — but the
largest jump in edge came on a sample concentrated in a few calendar days, flagged in that
project's own README as provisional pending a longer, re-run confirmation rather than reported
at face value.

## Repo layout

```
halal-stock-strat/
├── README.md                          — this file
├── equities-list.csv                  — the original halal-candidate universe (ticker, asset type)
├── equities-list-additions.csv        — ~325 proposed additions (halal-fund-screened, liquid, Webull-tradable)
├── data/                               — shared daily/hourly bar cache (2006/2009-2026), used by the root-level notebooks
├── momentum_blend/                     — featured project: the live 50/50 momentum blend (see above)
│   ├── momentum_blend_backtest.ipynb  — the backtest, charts and projection behind the README
│   └── live/                          — signal, order planning, ledger, Webull execution, checks, dashboard, tests
├── strategy_comparison/                — featured project: every strategy re-run on one engine (see above)
├── relative_strength_rotation/         — featured project: the retired 2-hour rotation (see above)
│   └── live/                          — its real-money execution code, Webull integration, dashboard
├── intraday_microstructure/            — featured project: order-flow/microstructure research (see above)
│   └── data/                          — separate, higher-granularity cache (1-min bars, trade ticks) — not the root data/
├── site/                               — GitHub Pages landing page (the blend dashboard is built into blend/ at deploy time)
├── .github/workflows/                  — scheduled live runs and the Pages deploy
└── *.ibkr_backtest.ipynb / other root-level notebooks — earlier single-signal explorations, below
```

## Earlier explorations (root-level notebooks)

Before the featured projects above, several single-signal strategies were backtested
independently over the same halal universe. Each notebook is self-contained and documents its
own method and caveats; most assume zero costs, so for numbers you can compare, use
[`strategy_comparison/`](strategy_comparison/), which re-runs all of them on equal terms:

- **`momentum_strategy_ibkr_backtest.ipynb`** — classic cross-sectional 12-1 momentum, monthly rebalance.
- **`momentum_trend_filter_ibkr_backtest.ipynb`** / **`momentum_trend_filter_intraday_backtest.ipynb`** — momentum narrowed to names also in a confirmed long-term uptrend, at monthly and intraday cadences.
- **`volatility_adjusted_momentum_ibkr_backtest.ipynb`** — momentum ranking scaled by realized volatility.
- **`breakout_trend_following_ibkr_backtest.ipynb`** — per-stock breakout/trend-following, evaluated independently rather than cross-sectionally.
- **`rsi_pullback_ibkr_backtest.ipynb`** / **`zscore_mean_reversion_ibkr_backtest.ipynb`** — mean-reversion entries (RSI dip, and a Z-score framing of the same idea) within a longer-term uptrend.
- **`buy_and_hold_ibkr_benchmark.ipynb`** — a single-name (AAPL) buy-and-hold benchmark for comparison.

## A note on live trading

Two scripts here place real orders against a real brokerage account on a schedule:
`momentum_blend/live/blend_webull.py` (live from 2027-01-04) and
`relative_strength_rotation/live/relative_strength_rotation_webull_intraday.py` (live
2026-10-05 to 2026-12-31). Everything else in this repo is backtest/dry-run only. If you're
adapting any of this, treat the live scripts' safety mechanisms (settled-cash-only buying,
idempotency guards, kill switches, scheduled-time checks, triple-gated live authorization, and for
the blend a position ledger that never touches holdings it doesn't own; documented in each
folder's README) as the minimum bar, not optional extras. Nothing here is investment advice.
