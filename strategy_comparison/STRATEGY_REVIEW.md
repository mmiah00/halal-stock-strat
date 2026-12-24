# Strategy review: which strategy should replace the live 2-hour rotation?

*Run on 2026-12-24 with data through the 2026-12-23 close. Numbers come from
[strategy_comparison.ipynb](strategy_comparison.ipynb), which reproduces all of them.*

## Bottom line

1. **Stop the live 2-hour relative strength rotation.** Run as a cash account has to run it (T+1
   settlement), it has lost money in **every calendar year since 2010**: −20% a year at a realistic
   5 bps per side, and about 0% even with zero costs.
2. **Replace it with a monthly momentum strategy.** In order of preference:
   1. **Volatility-adjusted momentum (top 20%)**: best risk-adjusted return, most robust to its
      parameters, and the best-behaved of the momentum family in today's market.
   2. **12-1 momentum with a hold band (buy top 20%, hold while in top 30%)**: the smoothest and
      cheapest to run, with the smallest worst drawdown of the momentum family.
   3. **Relative strength rotation, monthly (top 10 by 3-month return)**: the highest long-run
      return and the strongest statistical edge, but the most volatile and the weakest recently. The
      repo already has a monthly Webull script for it.
3. **Go in with your eyes open.** Momentum as a whole is in a sharp drawdown right now (the
   AI-led selloff since October), and the backtests flatter every strategy because the stock list
   is today's list applied backwards. Expect real returns well below the numbers here.

## How the strategies were compared

The original notebooks couldn't be compared directly. The root-level ones assumed zero costs,
most had never been run, and each used its own timing. Every strategy was re-run through one engine
([engine.py](engine.py), rules in [strategies.py](strategies.py)) with these rules:

| | |
|---|---|
| Universe | the 129 stocks in `equities-list.csv` listed on US exchanges. The 2 OTC ADRs (NSRGY, RHHBY) are excluded because they can't be traded as fractional shares |
| Halal constraints | long only; no shorting, no margin, no leverage; uninvested cash earns 0% (no interest) |
| Settlement | cash account, T+1: sale proceeds can't be spent until the next session (the live script's settled-cash-only rule) |
| Costs | 5 bps per side on every trade (10 bps round trip) as the base case, tested from 0 to 20. Webull has no commission, so this stands in for spread, slippage and SEC/FINRA fees |
| Timing | decide on yesterday's close, trade at today's open; stops that gap through fill at the open, not the stop price. Intraday strategies trade at the decision bar's close |
| Period | Jan 2010 to Dec 23, 2026: 17 years, including 2011, 2015–16, 2018, 2020, 2022 and 2025 |
| Data | the repo's IBKR daily/hourly caches (to Sep 2026), extended with Alpaca SIP bars to Dec 23. Split-adjusted, dividends excluded for everything |

I checked the re-implementations against the original notebooks' own results where those existed.
The 2-hour rotation came out at 15.0% vs 18.0% CAGR with the same −45% max drawdown; the 8-hour
momentum + trend came out at 16.7% vs 18.0%. The small gaps come from a 25% rebalancing band (so
the engine doesn't trade tiny weight drifts) and the extended data.

## Scoreboard

Base case: 5 bps per side, T+1. CAGR, volatility, Sharpe and max drawdown cover 2010 to today.
"Last 12m" and "last 3m" are total returns. "Now vs peak" is the current drawdown.

| Strategy | CAGR | Vol | Sharpe | Max DD | Turnover/yr | 2022 | Last 12m | Last 3m | Now vs peak |
|---|---|---|---|---|---|---|---|---|---|
| **Volatility-adjusted momentum** | 22.1% | 21.4% | **1.04** | −35.4% | 2.9× | **+12.9%** | **+28.6%** | −12.3% | −17.5% |
| **Relative strength rotation, monthly** | **25.0%** | 26.2% | 0.98 | −35.4% | 6.2× | −27.0% | +1.2% | −8.4% | −29.6% |
| **12-1 momentum (hold band)** | 21.7% | 23.7% | 0.95 | **−32.0%** | **1.6×** | +5.8% | +18.5% | −17.2% | −22.0% |
| Momentum + 200-day trend filter | 24.0% | 26.9% | 0.93 | −41.4% | 3.1× | −2.3% | +25.8% | −21.0% | −33.1% |
| Breakout / trend following | 12.9% | 17.1% | 0.79 | −26.0% | 4.8× | −13.6% | +9.3% | −7.8% | −23.2% |
| RSI pullback in uptrend | 8.2% | 10.9% | 0.78 | −28.5% | 4.7× | −1.7% | +17.5% | +3.5% | −0.7% |
| Z-score reversion in uptrend | 8.8% | 15.0% | 0.64 | −30.5% | 9.9× | −6.4% | +6.7% | −1.8% | −8.1% |
| Momentum + trend filter, 8-hour | 8.6% | 18.4% | 0.54 | −34.6% | 50× | −9.0% | +29.8% | −8.0% | −27.1% |
| Relative strength rotation, 2-hour (**live**) | **−20.4%** | 13.2% | −1.65 | −98.0% | 225× | −41.8% | −7.7% | −9.2% | — |
| *Equal-weight universe (benchmark)* | 18.7% | 18.8% | 1.01 | −35.1% | 0.1× | −10.1% | +19.9% | −3.6% | −5.0% |
| *SPUS buy & hold (halal ETF, since 2020)* | 15.3%* | | | | | −24.0% | +6.5% | −7.9% | −10.1% |
| *AAPL buy & hold* | 25.1% | | | −44%† | | −28.6% | +25.7% | +1.6% | |

\* CAGR since Jan 2020; SPUS launched in Dec 2019. † From the original AAPL notebook (2009–2026).

### Costs barely matter for monthly strategies, and decide everything for fast ones

CAGR at different cost levels (bps per side):

| Strategy | 0 | 2 | 5 | 10 | 20 |
|---|---|---|---|---|---|
| Relative strength rotation, monthly | 25.8 | 25.5 | 25.0 | 24.2 | 22.7 |
| Momentum + 200-day trend filter | 24.3 | 24.2 | 24.0 | 23.6 | 22.8 |
| Volatility-adjusted momentum | 22.5 | 22.3 | 22.1 | 21.8 | 21.0 |
| 12-1 momentum | 21.9 | 21.8 | 21.7 | 21.5 | 21.0 |
| Momentum + trend filter, 8-hour | 14.1 | 11.9 | 8.6 | 3.2 | −6.6 |
| Relative strength rotation, 2-hour (live) | −0.3 | −8.9 | −20.4 | −36.4 | −59.4 |

### Settlement costs the monthly strategies little, and you can avoid it

The base case uses settled cash only, so on a rebalance day the stocks are sold and the replacements
bought the next session. That costs the monthly rotation about 1.9 points a year and the others
under 0.6.

**Webull's cash account does let you buy with unsettled sale proceeds.** The only violation (a
"good faith violation") is *selling* that new position before the original sale settles. A
monthly strategy holds each position for weeks, so it can safely sell and buy on the same morning.
That recovers most of the settlement drag: the monthly rotation goes from 25.0% to 26.9% a year at
T+0.

The 2-hour strategy can't do that, because it re-sells positions within hours. Settlement is why
it spends ~89% of its time in cash.

## Why the live strategy has to go

- With zero costs and T+1 settlement it makes −0.3% a year. There's no edge to protect.
- Each 2-hour sale leaves proceeds unsettled until tomorrow, so by mid-morning most of the account is
  cash (11% invested on average). That's exactly what happened to the real account on Dec 3: 19 sells
  and 0 buys.
- Earlier research in this repo points the same way. The frequency experiment found a *negative*
  information coefficient at every horizon from 1 to 24 hours. The minute-level backtest found
  short-term reversal, not momentum, at every lookback from 5 to 120 minutes.
- Making it faster or slower within the day doesn't help. The 8-hour momentum variant is the best of
  the intraday strategies, and it still trails the equal-weight universe by 8.8% a year (t = −2.6).

## Today's market

Measured on the stock universe at the Dec 23 close; percentiles compare with 2010 onward:

| | Today | Reading |
|---|---|---|
| SPY 2026 YTD | +7.7% | still up on the year |
| SPY vs 200-day average | −0.3% | sitting right on the long-term trend line |
| SPY vs 52-week high | −5.7% | a pullback, not a bear market |
| Universe realized volatility | 21% (78th percentile) | elevated |
| Stocks above their 200-day average | 53% (19th percentile) | weak breadth: many stocks have broken down |
| Stocks above their 50-day average | 33% | short-term damage is wide |
| Dispersion of 1-month returns | 89th percentile | stocks are moving very differently from each other |
| **Momentum factor, last 3 months** | **−19.7%** | **a momentum crash**: last year's winners are falling, laggards rising |
| Momentum factor, last 12 months | +6.5% | (long-run average about +3.6% a year) |

That matches the news: a selloff in AI and mega-cap tech from the early-October highs, with money
rotating into cyclicals and dividend payers. You can see it in what the strategies would buy now.
Energy and refiners (VLO, MPC, PSX, COP, EOG, CVX) have moved into the momentum rankings next to
cybersecurity (PANW, CRWD, FTNT).

**What that means for the choice:**

- **Every momentum strategy is in drawdown right now.** Momentum + trend is 33% below its June peak,
  the monthly rotation 30%, 12-1 momentum 22%, volatility-adjusted 17.5%. The live strategy's
  problems are not the only reason recent months felt bad.
- **There have been three earlier episodes since 2010** in which the momentum factor lost more than
  10% over 3 months (2016, 2021, 2023). Six months later, the four monthly momentum strategies were
  positive in 11 of 12 cases. The monthly rotation averaged +19%, volatility-adjusted +10%,
  12-1 momentum +9%, and momentum + trend +8%. Over the first 3 months, though, they often trailed
  the equal-weight basket. With only three episodes this is a hint, not a forecast.
- **Volatility adjustment is built for this kind of market.** Ranking by return ÷ volatility steers
  away from the most volatile winners, and those are the names that fall hardest when momentum
  reverses. In this backtest it made +12.9% in 2022 while the other momentum strategies ranged from
  −27% to +6%. It is also the shallowest of the four in the current drawdown. That matches academic
  work: momentum crashes cluster in high-volatility, rebounding markets, and scaling momentum by its
  own recent volatility substantially reduces those crashes (Daniel & Moskowitz, 2016; Barroso &
  Santa-Clara, 2015).

## The top 3

### 1. Volatility-adjusted momentum (top 20%, monthly)

**Rule:** on the first trading day of each month, score every stock as its 12-month return divided by
its 60-day annualized volatility. Buy the top 20% (about 26 names) at equal weight. Everything else
is sold.

**The case for it:**
- **Best risk-adjusted return:** Sharpe 1.04, 22.1% CAGR at 21.4% volatility.
- **Not fitted to its parameters:** across the 3×3 grid of top 10/20/30% and 20/60/120-day volatility
  windows, the Sharpe ranges from 1.00 to 1.22. The default (60 days, top 20%) sits in the *middle*
  of that range, not at a lucky peak.
- **Holds up in bad markets:** +12.9% in 2022, and the shallowest current drawdown of the momentum
  group (−17.5% vs −22% to −33% for the others).
- **Cheap to run:** 2.9× turnover a year, 0.3 points a year of cost drag at 5 bps.
- **Low tracking error vs the equal-weight universe (10%)**, so it doesn't drift far from the basket
  while still adding +3.5% a year.
- **Practical at your account size:** about 26 positions at roughly $6 each. Webull's fractional
  minimum is $1.

**Risks:** about 26 positions means a lot of small orders (26 buys plus sells) on rebalance day. The
active return over the equal-weight universe has a t-stat of 1.44, so it isn't statistically proven.
And today's top picks are heavy in energy and refiners: check that each one passes your Shariah
screen before buying.

### 2. 12-1 momentum with a hold band (monthly)

**Rule:** rank by the return from 12 months ago to 1 month ago (skipping the latest month, the
classic Jegadeesh & Titman, 1993 setup). Buy the top 20%, and keep holding a name until it falls out
of the top 30%.

**The case for it:**
- **The smallest worst drawdown of the momentum family (−32%)** and the lowest turnover (1.6× a year).
  The hold band means it trades only when a stock clearly drops out.
- **Hardly affected by costs:** 21.9% CAGR at 0 bps, 21.0% at 20 bps.
- **Positive in 2022 (+5.8%)**, beating the equal-weight universe by +3.2% a year with an active
  return that's steady across both halves of the sample (2010–17 and 2018–now are both ≈ +3.2%).
- **The most academically established signal of the group.**

**Risks:** it's 22% below its peak right now and lost 17% in the last 3 months. It holds 26–39 names
($4–6 each at $162), which works with a $1 minimum but means more order tickets than the others.

### 3. Relative strength rotation, monthly (top 10, 3-month return)

**Rule:** on the first trading day of each month, buy the 10 stocks with the highest 3-month return,
10% each.

**The case for it:**
- **The highest long-run return (25.0%)** and the strongest edge over the equal-weight universe:
  +6.7% a year, t = 1.81, the closest of any strategy to statistical significance.
- **The best record after past momentum crashes:** +19% on average 6 months later.
- **Only 10 positions (~$16 each)**, and the infrastructure already exists in
  `relative_strength_rotation/live/relative_strength_rotation_webull.py` (the monthly Webull script).
  It's the smallest operational change from what you run today.
- **The 3-month lookback isn't a fitted peak.** In the lookback × basket-size grid, 3 months is
  slightly *below* the median; 6–12 month lookbacks did better (Sharpe ~1.07–1.11 vs 0.98).

**Risks:** the most volatile of the three (26% volatility), −27% in 2022, and the weakest of the
group recently (+1.2% in 12 months, 30% below its peak). With 10 names, a couple of bad picks hurt.
It also has the highest turnover of the monthly strategies (6.2× a year), so buying with unsettled
proceeds on rebalance day (see above) matters most here.

### Why not the others

- **Momentum + 200-day trend filter:** a respectable 24% CAGR, but the deepest worst drawdown (−41%),
  the deepest current drawdown (−33%), and the worst record after past momentum crashes. The trend
  filter rarely bites, since top-momentum names are almost always above their 200-day average, so it
  mostly adds concentration (15 names at 1/15 each).
- **Breakout / trend following:** half the return of the momentum strategies (12.9%). It trails the
  equal-weight universe by 5% a year and is 23% below its peak right now.
- **RSI pullback and Z-score reversion:** steady but small (8–9% a year), because they sit 50–60% in
  cash waiting for setups. They trail the equal-weight universe by about 10% a year (t ≈ −3.5, the
  clearest negative result in the study). The RSI strategy is the only one near its peak today, which
  is worth knowing but not enough to pick it.
- **The 8-hour momentum + trend and the 2-hour rotation:** turnover of 50× and 225× a year turns
  costs and settlement into the whole story.
- **Minute-by-minute rotation** ([its notebook](../relative_strength_rotation/relative_strength_rotation_minute_backtest.ipynb)):
  no configuration beat costs. Under T+1 it can trade each dollar only once a day anyway.
- **Order-flow reversal (intraday_microstructure):** long-short, and short selling isn't permitted
  under AAOIFI Shariah Standard No. 21. It also needs real-time minute data and has only weeks of
  tick history. It stays as a paper experiment.

## Caveats

1. **Survivorship.** The universe is today's halal candidate list, so it's full of companies already
   known to have grown into large caps. That's why even the equal-weight basket compounds at 18.7%,
   versus 12.5% for SPY since 2016. Every number here is inflated by it. The fairest comparison is a
   strategy against the equal-weight universe, and the fairest real-world benchmark is SPUS.
2. **Nothing is statistically proven.** The best active return over the equal-weight universe has a
   t-stat of 1.81 (the monthly rotation); volatility-adjusted momentum is at 1.44. Picking the best of
   nine strategies on the same data also flatters the winner. The case for momentum leans on its long
   academic track record as much as on this backtest.
3. **The halal status of the list isn't point-in-time.** Companies drift in and out of compliance (debt
   and cash ratios, revenue screens). The backtest assumes today's list was valid throughout.
4. **Dividends are excluded** everywhere, which understates returns by roughly 1–1.5% a year. In live
   trading, dividends from screened stocks still need purification of any non-compliant share.
5. **Costs are a flat rate.** Real fills at the open, on fractional orders, in the smaller ADRs (ASX,
   UMC, BABA) can be worse than 5 bps. The monthly strategies stay positive even at 20 bps.
6. **Momentum can lose for a long time.** The worst drawdowns here are 32–41%. Starting during a
   momentum crash means you may see more losses first.

## Halal checklist for whichever strategy you pick

- Long only, fully paid (cash account): no margin, no shorting, no interest earned or paid.
- Before each monthly rebalance, check every stock you're about to buy against your screener
  (e.g. Zoya or Musaffa). Today's top picks include refiners and energy producers that many screens
  treat differently.
- Purify the non-compliant share of dividends.
- Keep the paper order-flow experiment on paper. It shorts.

## If you switch

1. Turn off the 2-hour strategy: disable its cron-job.org job (or commit the
   `KILL_SWITCH_WEBULL_INTRADAY` file).
2. Pick a strategy from the top 3. All three rebalance on the **first trading day of the month**. The
   next one is **Monday 2027-01-04** (Jan 1 is a holiday).
3. Sell and buy on the same morning, using unsettled proceeds. It's safe for positions held for weeks
   and removes most of the settlement drag.
4. Optional, given the current momentum drawdown: phase in, with half the account in January and the
   rest in February. This is a risk choice, not something the backtest supports either way.

The notebook's last section lists what each strategy would buy at the next rebalance. The monthly
rankings use month-end closes, so the list is provisional until the Dec 31 close.

## Follow-up: VIX and a bigger halal list (volatility-adjusted momentum)

Details and code: [vix_and_universe.ipynb](vix_and_universe.ipynb).

**VIX doesn't improve the strategy.** I tested eleven rules: eight that hold part of the account in
cash when VIX is high or rising, and three that change the stock-picking formula depending on VIX.
- **The cash rules (2010 to now):** every one lowered CAGR, by 2.7–6.8 points a year
  (t = −2.0 to −3.2), and none raised the Sharpe ratio (1.00–1.04 vs 1.04). They did cut the worst
  drawdown, from −35% to between −19% and −26%.
- **Why they fail:** halal cash earns nothing, and VIX spikes arrive after the selloff has started,
  so the rules sell low and buy back late.
- **The selection rules:** none helped beyond noise.
- **Today's falling VIX (15.7):** every rule says "100% invested", which the strategy already is.

If smaller drawdowns matter more than maximum return, scaling exposure by 20/VIX daily gives
−22% worst drawdown instead of −35%, the same Sharpe, and about 3.8 points a year less CAGR.

**A bigger list helps, if the basket stays concentrated.** `equities-list-additions.csv` adds 325
halal-screened, Webull-tradable stocks (about 454 in total). On Alpaca data from 2017-03:

| Universe / basket | CAGR | Sharpe | Max DD | Last 3m |
|---|---|---|---|---|
| Original 129, top 20% (~26 names) | 21.6% | 0.95 | −35% | −12.1% |
| Expanded, top 20% (~80 names) | 23.4% | 1.00 | −35% | −11.7% |
| Expanded, top 26 | 30.3% | 1.06 | −42% | −18.8% |
| Expanded, top 15 | 33.5% | 1.06 | −45% | −24.4% |
| Equal-weight expanded list | 22.2% | 1.02 | −36% | −1.3% |

"Top 20%" stops making sense on a bigger list, because it turns the strategy into an index fund. A
fixed basket of about 20–26 names keeps the character of the strategy. None of these differences is
statistically significant, and the test window is a single growth-heavy market.

## Follow-up 2: all strategies on the expanded list, and commodities

Details: [expanded_universe_comparison.ipynb](expanded_universe_comparison.ipynb). Every daily-horizon
strategy was re-run on the original 129 stocks and on the expanded ~453 (2017-03 to now, Alpaca data).

**Bias found and corrected.** The additions were chosen by today's trading volume, which quietly
favors companies that grew because their stock went up. Without a fix, concentrated momentum looked
spectacular on the expanded list (~47% a year). The fair version only lets a stock be bought once its
trailing dollar volume was already ≥ $100M *at that time*. That cut momentum + trend to ~30% and 12-1
momentum to ~23%. Survivorship (collapsed companies missing from today's list) is still not corrected.

**On the fair expanded list, the ranking changes:**

| 2017-03 to now | CAGR | Sharpe | Max DD | 2022 | Last 12m | t vs EW |
|---|---|---|---|---|---|---|
| Relative strength rotation, monthly (top 10, 3m) | 39.5% | 1.11 | −40% | −16% | +62% | 2.0 |
| 50/50 blend of the two above/below | 33.2% | 1.1 | −40% | −4% | +41% | — |
| Volatility-adjusted momentum (top 26) | 25.8% | 0.95 | −43% | +9% | +19% | 0.7 |
| Momentum + trend filter (top 15) | 30.1% | 0.89 | −54% | | | 1.2 |
| Equal-weight expanded list | 22.2% | 1.02 | −36% | −16% | +20% | — |

- **Monthly rotation is the strongest strategy on the fair expanded list,** and it's robust: Sharpe
  1.0–1.17 across 3–12 month lookbacks and 5–20 stock baskets, in both halves of the window, with
  gains spread across many names.
- **Volatility-adjusted momentum is no longer the top performer there,** but it remains the steadier one
  in bad markets (+9% in 2022). On the long 2010+ original-list test, the two tie on Sharpe.
- **A 50/50 blend has the best risk-adjusted record on both tests:** Sharpe ≈ 1.1 on each; on the long
  test it also has the smallest worst drawdown (−33%).

**Commodities.** The list now includes commodity *producers* (24 on the current list plus 31 additions:
gold and silver miners, copper, aluminum, lithium, fertilizer, steel, energy). Commodity *funds* are
in `equities-list-additions.csv` as `Commodity ETF`:
- **Gold:** GLD (Shariah certification by Amanie Advisors, 2017; check it's current), plus GLDM, IAU,
  SGOL and AAAU, which hold allocated physical gold. Under AAOIFI Shariah Standard No. 57, an ETF whose
  assets are entirely gold takes the ruling of gold.
- **Silver:** SLV and SIVR are marked *debated*.
- **Excluded:** futures-based commodity funds (USO, DBC and similar) are generally impermissible.
- **No halal commodity index fund** is listed in the US.

Adding gold to the strategies changes results by tenths of a percent. It's a diversifier (0.24
correlation), not a booster.

**Data-quality correction (found while building the blend's backtest).** The free Alpaca history for
the expanded list had problems its split adjustment doesn't fix. Some tickers were reused: "SN" was
Sanchez Energy before SharkNinja listed in 2023, which showed up as an +11,000% day. Others were
SPAC shells before listing, or spin-offs that looked like crashes (CTVA, DD, HON, SNX, AA, APTV). Some
rows were stale zero-volume quotes, and AstraZeneca's 2026 ADR-to-share switch looked like a +103% day.
`data_loader.clean_corporate_actions()` now fixes these (on by default in `load_alpaca_panel`). Re-running
with the fix barely moves the strategies (2017-03+, point-in-time):

- blend: 32.8% → 33.1%
- RS top 10: 39.1% → 40.0%
- VAM top 26: 25.8% → 25.3%

It mainly lowers the equal-weight benchmark, from 22.2% to 20.0%, because SN's fake jump had
inflated it. The rankings and conclusions above stand. The momentum blend's own backtest
([momentum_blend/README.md](../momentum_blend/README.md)) uses the cleaned data with dividends and
spin-offs included (total return). That's why its numbers are about a point higher than the table
above.

## Reproducing

```bash
cd strategy_comparison
jupyter nbconvert --to notebook --execute --inplace strategy_comparison.ipynb
```

The first run builds `strategy_comparison/data/` from the repo's `data/` caches plus Alpaca (needs
Alpaca credentials). Later runs are offline and take about a minute. Cost levels, the evaluation
window and parameter grids are set in the notebook's first cells.

## References

- Barroso, P., & Santa-Clara, P. (2015). Momentum has its moments. *Journal of Financial Economics*,
  116(1), 111–120. https://doi.org/10.1016/j.jfineco.2014.11.010
- Daniel, K., & Moskowitz, T. J. (2016). Momentum crashes. *Journal of Financial Economics*, 122(2),
  221–247. https://doi.org/10.1016/j.jfineco.2015.12.002
- Jegadeesh, N., & Titman, S. (1993). Returns to buying winners and selling losers: Implications for
  stock market efficiency. *The Journal of Finance*, 48(1), 65–91.
  https://doi.org/10.1111/j.1540-6261.1993.tb04702.x
- AAOIFI Shariah Standard No. 21 (Financial Papers: Shares and Bonds): short selling is impermissible.
- Webull help center: Good Faith Violation; Trading Fractional Shares ($1 minimum, regular hours only).
