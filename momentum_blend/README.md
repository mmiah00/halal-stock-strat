# 50/50 Momentum Blend

**Live dashboard:** <https://mmiah00.github.io/halal-stock-strat/blend/> (updated after each trading day; dollar amounts are hidden, results are shown as percentages and growth of 100)

A monthly, long-only momentum strategy for a halal-screened list of US stocks. Half the money
follows **steady winners**: stocks that went up the most over the past year *relative to how bumpy
the ride was*. The other half follows **recent leaders**: stocks that went up the most over the past
three months. Once a month it sells what dropped off both lists, buys what's new, and then does
nothing until the next month.

It replaces the 2-hour [relative strength rotation](../relative_strength_rotation/README.md), which
was losing money (see that README for why). The choice came out of a side-by-side re-test of every
strategy in this repo: [strategy_comparison/STRATEGY_REVIEW.md](../strategy_comparison/STRATEGY_REVIEW.md).

| At a glance | |
|---|---|
| Universe | 454 halal-screened US stocks ([universe.csv](universe.csv)) |
| Positions | ~31–36 (26 from sleeve A + 10 from sleeve B, minus any overlap) |
| Trades | once a month, first trading day (plus up to two "top-up" days) |
| Turnover | about 5× the portfolio per year |
| Backtest, 2017-03 to 2026-12 | **34% a year**, Sharpe 1.13, worst drawdown −39% |
| Long-history check, 2010–2026 (smaller list) | 23% a year, Sharpe 1.04, worst drawdown −33% |
| Projected, base case | **~14% a year**, with a 1-in-3 chance of a losing year |
| Right now | 31% below its June 2026 peak (the worst drawdown in its backtest) |

---

## 1. What the strategy is

**Momentum** is the tendency of stocks that have recently gone up more than other stocks to keep
outperforming for a while. It's one of the best-documented patterns in finance (Jegadeesh & Titman,
1993), seen across decades and countries. It's also known for occasional sharp crashes, usually
when a market turns abruptly (Daniel & Moskowitz, 2016).

This strategy runs two flavours of momentum side by side in one account:

| | Sleeve A: volatility-adjusted momentum | Sleeve B: relative strength rotation |
|---|---|---|
| Share of the account | 50% | 50% |
| Question it asks | "Which stocks have climbed the most over a year, *per unit of risk*?" | "Which stocks have climbed the most in the last 3 months?" |
| Score | 12-month return ÷ 60-day volatility | 3-month return |
| Picks | top 26 | top 10 |
| Size of each position | 50% ÷ 26 ≈ **1.9%** | 50% ÷ 10 = **5%** |
| Personality | steady, diversified, slow to change; did well in 2022 (+17%) | aggressive, concentrated, fast to rotate; strongest in bull runs |

**Why blend them?** Each has a weakness the other partly covers.

- **Sleeve A** favours calm, steady climbers. Dividing by volatility steers it away from stocks
  whose gains came in a few violent jumps, which are the stocks most likely to give them back
  (Barroso & Santa-Clara, 2015). It held up in 2022, but it lags when a fast, speculative rally
  takes off.
- **Sleeve B** jumps on whatever is leading *now*, including rebounds the 12-month view can't see
  yet. It makes the most money in strong markets, but with only 10 names it swings hard. In 2022 it
  lost 18%.
- **Together** they hold ~31 stocks. The two sleeves usually share about 4 names, and their returns
  are 0.8 correlated: related, but not the same bet. Over 2017–2026 the blend kept most of sleeve B's
  return and most of sleeve A's steadiness. On the longer 2010+ test it had a higher risk-adjusted
  return and a smaller worst drawdown than either sleeve alone.

![The blend vs. either sleeve alone](charts/sleeves.png)

Sleeve B alone made more money over this window ($26.6 vs $18.0 per $1). It did so with
more volatility (36% vs 30%), a −18% 2022, and its whole result riding on 10 stocks at a time. The
blend is the version that's easier to stick with through a bad year.

---

## 2. How it works: from prices to trades

```mermaid
flowchart TD
    U["universe.csv<br/>454 halal-screened US stocks"] --> L{"Liquid enough?<br/>60-day median dollar volume ≥ $100M"}
    L -- no --> X["skip this month<br/>(can't be bought)"]
    L -- yes --> SA["<b>Sleeve A score</b><br/>12-month return ÷ 60-day volatility"]
    L -- yes --> SB["<b>Sleeve B score</b><br/>3-month return"]
    SA --> TA["Top 26<br/>1.9% each (50% total)"]
    SB --> TB["Top 10<br/>5% each (50% total)"]
    TA --> M["<b>Merge</b><br/>a stock in both lists gets both weights (6.9%)"]
    TB --> M
    M --> V{"In EXCLUDE.txt?<br/>(manual halal veto)"}
    V -- yes --> X2["drop; its weight stays in cash"]
    V -- no --> T["<b>Target portfolio</b><br/>~31–36 stocks"]
    T --> O["<b>Orders</b> at the next open<br/>1. sell stocks no longer in the target<br/>2. trim any stock > 25% above its target<br/>3. buy any stock > 25% below its target, biggest targets first, with settled cash"]
    O --> H["Hold until the next month"]
```

### Step by step

**1. Once a month, after the last close of the month,** take every stock in
[universe.csv](universe.csv): the 129 US-listed stocks from the repo's original
[equities-list.csv](../equities-list.csv) plus 325 additions from
[equities-list-additions.csv](../equities-list-additions.csv). The additions are stocks held by
at least one Shariah-screened fund (SPUS, SPTE, SPWO and SPRE, which track S&P Shariah indexes, and
MNZL, which tracks Russell IdealRatings Halal) that are US-listed and fractional-tradable. ETFs and commodity funds aren't in
the strategy's universe.

**2. Liquidity filter.** A stock can only be bought if its median daily dollar volume over the last
60 trading days is at least $100M. That keeps the strategy in stocks with tight spreads, and it's
also what keeps the backtest honest (see [caveats](#6-caveats-and-risks)).

**3. Score every stock twice**, using month-end closing prices:

```
Sleeve A score = (price at last month-end / price 12 month-ends ago − 1)
                 ÷ (standard deviation of the last 60 daily returns × √252)

Sleeve B score =  price at last month-end / price 3 month-ends ago − 1
```

**4. Pick and weight.** Sleeve A takes its top 26 at 1/52 of the account each (≈1.9%); sleeve B
takes its top 10 at 1/20 each (5%). A stock picked by both gets 1.9% + 5% = 6.9%. Weights always
sum to 100%.

**5. Trade on the first trading day of the month, shortly after the open:**
- Sell everything that's no longer in the target.
- Trim any position that has grown more than 25% above its target weight. Buy any position that's
  more than 25% below its target. The 25% band stops the strategy from paying to nudge positions
  that are close enough.
- Buy with **settled cash only**. Sale proceeds take one business day to settle (T+1), so in a
  cash account some buys wait for day 2 or 3. The biggest targets get funded first.

**6. Hold for the month.** No stop-losses, no daily checks. The next decision is the next month's
first trading day.

### Worked example: December 2026

On **Tuesday, December 1, 2026**, using the November 30 closes, 446 of the 453 stocks with data passed
the liquidity filter. The resulting target portfolio:

![Target portfolio after the December 2026 rebalance](charts/picks_dec2026.png)

A few rows show how the two sleeves see the world differently (full table:
[charts/picks_dec2026.csv](charts/picks_dec2026.csv)):

| Stock | 12-month return | 60-day volatility | Sleeve A rank | 3-month return | Sleeve B rank | Target |
|---|---|---|---|---|---|---|
| **MRNA** (Moderna) | +838% | 90% | **1** | +74% | **2** | **6.9%** (both) |
| **TGT** (Target) | +95% | 32% | **4** | +7% | 136 | 1.9% (A) |
| **LIN** (Linde) | +31% | 17% | **23** | +9% | 121 | 1.9% (A) |
| **WING** (Wingstop) | −38% | 66% | 400 | +49% | **3** | 5% (B) |
| **RBLX** (Roblox) | −40% | 77% | 397 | +37% | **8** | 5% (B) |
| **GKOS** (Glaukos) | +147% | 84% | 27 (just missed) | +46% | **4** | 5% (B) |

- **Linde** got into sleeve A with only a +31% year, because its ride was very smooth (17%
  volatility). Sleeve A rewards that kind of steadiness.
- **Wingstop and Roblox** were *down* on the year, so sleeve A ranks them near the bottom. But both
  rebounded sharply over three months, and sleeve B buys rebounds like these.
- **Moderna** was top of both lists, so it got both weights.

In dollars, a $1,000 account would put about $19 into each sleeve-A stock, $50 into each sleeve-B
stock, and $69 into Moderna. Webull's minimum fractional order is $1, so even small accounts can
hold every position.

### The monthly calendar in practice

```mermaid
gantt
    dateFormat  YYYY-MM-DD
    axisFormat  %b %d
    title A typical month (January 2027)
    section Signals
    Last close of the month, compute picks, email preview :milestone, 2026-12-31, 0d
    Check picks against your screener, update EXCLUDE.txt :2026-12-31, 1d
    section Trades
    Day 1 - sell, trim, buy with settled cash :crit, 2027-01-04, 1d
    Day 2 - top up with newly settled cash :2027-01-05, 1d
    Day 3 - final top-up :2027-01-06, 1d
    section Hold
    Hold, no trading :2027-01-07, 2027-01-29
```

---

## 3. Backtest results

**Setup.** Daily data from March 2017 (the first month with 12 months of history plus a 60-day
volatility window) to December 24, 2026. Every rule a small cash account faces is modelled:

- long only, no margin, no shorting
- uninvested cash earns nothing
- T+1 settlement
- 5 bps (0.05%) per side for spreads and slippage
- decisions on the prior close, fills at the next day's open
- prices adjusted for splits, dividends and spin-offs (total return), for the strategy and the
  benchmarks alike

Engine and rules: [strategy_comparison/engine.py](../strategy_comparison/engine.py),
`momentum_blend()` in [strategy_comparison/strategies.py](../strategy_comparison/strategies.py).
Everything below is reproduced by [momentum_blend_backtest.ipynb](momentum_blend_backtest.ipynb).

![Growth of $1](charts/equity_curve.png)

### Key statistics

| March 2017 – Dec 2026 | CAGR | Volatility | Sharpe | Worst drawdown | 2022 | Last 12 months | Now vs. peak |
|---|---|---|---|---|---|---|---|
| **50/50 blend** | **34.3%** | 30.3% | **1.13** | −39.4% | −1.8% | +50.0% | −30.6% |
| Sleeve A alone (vol-adjusted momentum, top 26) | 26.9% | 28.4% | 0.98 | −43.1% | +17.0% | +17.2% | −39.1% |
| Sleeve B alone (RS rotation, top 10) | 39.8% | 35.7% | 1.12 | −39.6% | −17.8% | +73.2% | −23.5% |
| Equal-weight halal universe (all 453, monthly) | 21.8% | 20.8% | 1.05 | −36.5% | −14.5% | +21.7% | −3.2% |
| SPY (S&P 500, *not* halal; reference only) | 13.9% | 18.1% | 0.81 | −33.8% | −18.2% | +8.4% | −4.7% |

The halal ETFs only exist from late 2019, so they're compared from January 2020:

| January 2020 – Dec 2026 | CAGR | Volatility | Sharpe | Worst drawdown |
|---|---|---|---|---|
| **50/50 blend** | **43.6%** | 33.6% | **1.25** | −39.4% |
| Equal-weight halal universe | 22.4% | 22.9% | 1.00 | −36.5% |
| SPUS (S&P 500 Shariah ETF) | 16.5% | 21.0% | 0.83 | −32.0% |
| HLAL (FTSE USA Shariah ETF) | 14.6% | 20.7% | 0.76 | −33.6% |

How to read these:
- **CAGR** is the average yearly growth rate.
- **Sharpe** is return per unit of volatility. Higher is better, and above 1 is good for a stock
  strategy.
- **Worst drawdown** is the biggest fall from a previous high before recovering.
- Other stats: about 98% of the money is invested on average; turnover is 5.3× a year; the
  average number of positions is 31.

### Year by year

![Calendar-year returns](charts/annual_returns.png)

| Year | Blend | Sleeve A | Sleeve B | Equal-weight | SPUS | Blend − equal-weight |
|---|---|---|---|---|---|---|
| 2017 (from Mar) | +14.2% | +20.6% | +8.3% | +21.1% | | −6.9 |
| 2018 | −2.4% | −1.5% | −1.5% | −0.4% | | −2.0 |
| 2019 | +28.5% | +30.9% | +27.1% | +38.9% | | −10.4 |
| 2020 | +106.2% | +64.5% | +148.0% | +43.4% | +25.6% | +62.8 |
| 2021 | +27.7% | +16.8% | +38.1% | +31.6% | +36.0% | −3.9 |
| 2022 | −1.8% | +17.0% | −17.8% | −14.5% | −22.8% | +12.8 |
| 2023 | +26.9% | +21.7% | +29.9% | +35.6% | +34.2% | −8.7 |
| 2024 | +66.2% | +50.6% | +82.2% | +22.3% | +26.5% | +43.9 |
| 2025 | +49.0% | +34.4% | +64.4% | +24.0% | +19.8% | +25.0 |
| 2026 (to Dec 24) | +54.3% | +20.1% | +79.3% | +23.7% | +8.9% | +30.6 |

**The blend beat the equal-weight list in only 5 of 10 years.** Its edge comes in bursts (2020,
2022, 2024–2026), and it can trail for a year or more in between (2017, 2019, 2023). That's normal
for momentum, and it's the main thing that makes it hard to stick with.

### Drawdowns

![Drawdown](charts/drawdown.png)

| Peak | Bottom | Fall | Recovered | Months to recover |
|---|---|---|---|---|
| 2026-06-22 | 2026-11-20 | **−39.4%** | **not yet** | |
| 2020-02-19 | 2020-03-16 | −33.2% | 2020-05-11 | 1.8 |
| 2025-01-24 | 2025-04-08 | −27.2% | 2025-08-12 | 4.1 |
| 2018-09-28 | 2018-12-24 | −25.2% | 2019-07-15 | 6.7 |
| 2022-06-07 | 2022-09-26 | −24.2% | 2023-07-12 | 9.5 |

**The strategy is in its worst drawdown right now.** Momentum stocks have sold off sharply since June 2026,
and harder in the AI-led selloff from October. The blend is still about 31% below its June peak, even though it's up
50% over the last 12 months. A new account starts at today's prices, not at the peak, but expect
the coming months to be volatile.

![Rolling 12-month return](charts/rolling_12m.png)

### Costs and settlement

Because it only trades monthly, costs barely matter:

| Cost per side | CAGR | Sharpe |
|---|---|---|
| 0 bps | 35.0% | 1.14 |
| **5 bps (base case)** | **34.3%** | **1.13** |
| 10 bps | 33.6% | 1.11 |
| 20 bps | 32.2% | 1.07 |
| 40 bps | 29.5% | 1.00 |
| 5 bps, no settlement wait (T+0) | 35.4% | 1.14 |

Waiting for settled cash costs about 1 point a year.

### Long-history check: 2010–2026, original 129 stocks

The 325 added stocks have no free price data before 2016, so the 17-year test can only use the
original 129. That window covers more kinds of market: 2011, 2015–16, 2018, 2020, 2022.

| Jan 2010 – Dec 2026 (129 stocks, price only) | CAGR | Volatility | Sharpe | Worst drawdown | 2022 |
|---|---|---|---|---|---|
| **50/50 blend** | **23.3%** | 22.7% | **1.04** | **−32.9%** | −7.9% |
| Sleeve A alone | 21.6% | 21.4% | 1.02 | −34.7% | +12.9% |
| Sleeve B alone | 24.5% | 26.2% | 0.97 | −35.0% | −26.3% |
| Equal-weight (129) | 18.7% | 18.8% | 1.01 | −35.1% | −10.4% |

On the long test the blend has the best Sharpe and the smallest worst drawdown of the four.

### Is the edge real?

| | Months | Average edge over equal-weight | t-statistic | Months the blend beat equal-weight |
|---|---|---|---|---|
| Full list, 2017–2026 | 118 | +12.2% a year | 1.90 | 56% |
| Original 129, 2010–2026 | 204 | +4.4% a year | 1.68 | 57% |

A t-statistic above about 2 would mean the edge is unlikely to be luck. Both tests come close but
fall short. **The honest reading: there's probably some edge, it's smaller than the headline
numbers, and a few more years of data could still show it's mostly noise.** That's why the
projections below don't assume the backtest repeats.

---

## 4. Projected performance

A backtest is one path through history, chosen with hindsight (this strategy was picked *because*
it tested well) over a period that was mostly a strong market for growth stocks. So the projections
re-centre the blend's real monthly returns on more modest assumptions:

| Scenario | Assumed return |
|---|---|
| **Cautious** | no edge at all: a long-run stock-market return of 8% a year |
| **Base case** | 8% + half the backtest's edge over the equal-weight list = **14% a year** |
| **Backtest repeats** | 34% a year, the historical average. Shown for reference, **not expected** |

**Method.** Take the blend's 116 monthly returns (Apr 2017 – Nov 2026), shift them to the assumed
average, and resample them in 6-month blocks so bad months stay clustered the way real selloffs do.
That gives 20,000 simulated five-year paths. These are simulated outcomes, not forecasts.

![Simulated growth of $1 over 5 years](charts/projection_fan.png)

| | Cautious (8%) | **Base case (14%)** | Backtest repeats (34%) |
|---|---|---|---|
| 1 year: bad case (5th percentile) | −23% | **−19%** | −5% |
| 1 year: typical (median) | +5% | **+11%** | +30% |
| 1 year: good case (95th percentile) | +81% | **+92%** | +125% |
| Chance of a losing year | 42% | **31%** | 8% |
| 5 years: bad case | −35% | **−14%** | +93% |
| 5 years: typical | +58% | **+109%** | +372% |
| 5 years: good case | +369% | **+518%** | +1,298% |
| Chance of being down after 5 years | 21% | **9%** | 0.1% |
| Typical worst drawdown within 5 years | −35% | **−31%** | −22% |
| Chance of a drawdown worse than −30% | 71% | **57%** | 22% |

**What to expect, in plain terms (base case):**
- About **14% a year** on average, assuming the market itself returns 8%.
- About **1 year in 3 will lose money.**
- **A fall of 30% or more at some point in five years is more likely than not.**
- The range is wide: after five years, $1,000 most likely becomes about $2,100, with a 1-in-20 chance of
  under $860 and a 1-in-20 chance of over $6,000.

Monthly data slightly understates drops that happen within a month, so real drawdowns may run a few
points deeper than the table shows.

---

## 5. Halal compliance

| Rule | How the strategy follows it |
|---|---|
| Only Shariah-compliant businesses | Universe limited to stocks screened by Shariah index providers ([universe.csv](universe.csv), column `Halal Status`). Screens change, so each month's picks are previewed and can be vetoed in `EXCLUDE.txt` before any trade |
| No short selling | Long only (AAOIFI Shariah Standard No. 21 treats short selling as impermissible) |
| No interest (riba) | Cash account, no margin or borrowing. Idle cash isn't swept into interest-bearing products |
| No excessive speculation (gharar/maysir) | Owns real shares for at least a month. No options, futures or leveraged products |
| Purification | Dividends from companies with a small share of non-compliant income should be purified (donate that share). The backtest counts dividends as reinvested; live, track them separately |

The list is a list of *candidates*: being on it doesn't guarantee a stock is compliant today. Check
picks against your preferred screener.

---

## 6. Caveats and risks

- **Survivorship bias.** The list is today's list applied backwards. Companies that collapsed or
  lost their halal status during 2017–2026 aren't in it. This flatters every strategy, including the
  equal-weight benchmark, and is a big reason the projections cut the backtest edge in half.
- **Look-ahead in the list, partly fixed.** The 325 additions were chosen by *today's* trading volume.
  Without the point-in-time liquidity filter, the backtest would buy today's big companies back when
  they were small, right before their run. The filter fixes the direct effect, but the list itself
  was still chosen with hindsight.
- **Data cleaning.** Free daily data had reused tickers, unadjusted spin-offs and stale quotes. For
  example, "SN" was Sanchez Energy before SharkNinja listed in 2023, which showed up as an +11,000%
  day. These are fixed in `data_loader.clean_corporate_actions()` (every fix listed in
  `CORPORATE_ACTION_FIXES`). Every remaining one-day move above +100% or below −55% was checked by
  hand as a real event (biotech trial results, the March 2020 oil crash). The cleaning moved the
  blend's CAGR by less than half a point.
- **The window was kind to momentum.** 2017–2026 was mostly a growth-led bull market. 2020 alone
  (+106%) accounts for a large share of the total.
- **Concentration.** Sleeve B puts 5% into each of 10 names, often in one theme. December 2026's
  sleeve A held 6 energy stocks and sleeve B leaned heavily on tech and biotech. A single stock can
  move the account by a few percent in a day.
- **Momentum crashes.** Momentum strategies can lose a lot quickly when leadership flips (2009 is
  the textbook case, and June–November 2026 is a live one). A VIX-based cash filter was tested and
  rejected: it cut returns 3–7 points a year without improving risk-adjusted returns
  ([STRATEGY_REVIEW.md](../strategy_comparison/STRATEGY_REVIEW.md), Follow-up).
- **Taxes.** About 5× turnover a year means most gains are short-term. The backtest ignores taxes.
- **Data gaps.** DOW has no history in the free data source, so it can't be scored (453 of 454
  stocks are used).

---

## 7. Files

```
momentum_blend/
├── README.md                        — this file
├── universe.csv                     — the 454 stocks the strategy can buy (source list + halal status for each)
├── momentum_blend_backtest.ipynb    — every number and chart in this README
├── charts/                          — PNG charts + CSV tables written by the notebook
│   ├── stats_*.csv                  — the tables above (main, since 2020, costs, yearly, drawdowns, long test, t-stat, projections)
│   └── picks_dec2026.csv            — the December 2026 worked example, with both scores and ranks per stock
└── (live/)                          — the live trading code, to be built (signal, orders, Webull execution)
```

Shared code lives in [../strategy_comparison/](../strategy_comparison/): `data_loader.py` (Alpaca
data, corporate-action cleaning), `engine.py` (cash-account simulator), `strategies.py`
(`blend_targets()` and `momentum_blend()`).

**To reproduce:** set Alpaca API keys (see `relative_strength_rotation/live/alpaca_credentials.env.example`),
then run `momentum_blend_backtest.ipynb` top to bottom. The first run downloads about 10 years of
daily bars for 453 stocks (under a minute) and caches them in `strategy_comparison/data/`.

---

## References

- Jegadeesh, N., & Titman, S. (1993). Returns to buying winners and selling losers: Implications for
  stock market efficiency. *Journal of Finance*, 48(1), 65–91. https://doi.org/10.1111/j.1540-6261.1993.tb04702.x
- Barroso, P., & Santa-Clara, P. (2015). Momentum has its moments. *Journal of Financial Economics*,
  116(1), 111–120. https://doi.org/10.1016/j.jfineco.2014.11.010
- Daniel, K., & Moskowitz, T. J. (2016). Momentum crashes. *Journal of Financial Economics*, 122(2),
  221–247. https://doi.org/10.1016/j.jfineco.2015.12.002
- AAOIFI Shariah Standard No. 21, *Financial Papers (Shares and Bonds)*: short selling.

*Backtest run on 2026-12-24 with data through the 2026-12-24 close. Past performance, simulated or
real, doesn't guarantee future results. This is a personal research project, not investment advice.*
