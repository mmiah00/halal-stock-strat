// SYNTHETIC data for `npm run dev` only — not real trades or balances. Never shipped: main.tsx
// only uses it when import.meta.env.DEV is true.
import type { DashboardData, Position, Trade } from './types';

const t0 = Date.parse('2026-10-05T15:00:00Z');
const navs = [100, 100.4, 99.8, 101.2, 100.9, 102.3, 101.7, 103.1];
const pos = (ticker: string, mv: number, pl: number): Position =>
  ({ ticker, shares: 1.23456, cost_price: 50, last_price: 51, market_value: mv, unrealized_pl: pl });
const trades: Trade[] = [
  { timestamp: '2026-10-05T15:01:00Z', side: 'BUY', ticker: 'AAA', status: 'SUCCESS', notional: 10 },
  { timestamp: '2026-10-05T17:01:00Z', side: 'SELL', ticker: 'AAA', status: 'SUCCESS', notional: 10.4 },
  { timestamp: '2026-10-05T17:01:02Z', side: 'BUY', ticker: 'BBB', status: 'FAILED', notional: null },
].reverse() as Trade[];

export const sampleData: DashboardData = {
  strategy_name: 'Relative Rotation Strategy (sample data)',
  strategy_description: 'Synthetic data for local UI development.',
  inception_date: '2026-10-05',
  inception_timestamp: new Date(t0).toISOString(),
  inception_nav: navs[0],
  generated_at: new Date().toISOString(),
  nav_history: navs.map((nav, i) => ({ timestamp: new Date(t0 + i * 2 * 3600e3).toISOString(), nav })),
  nav_dropped: [{ timestamp: new Date(t0 + 3600e3).toISOString(), reason: 'sample dropped reading' }],
  current: {
    settled_cash: 5, settled_cash_warning: null, unsettled_cash: 2,
    managed_positions: [pos('AAA', 60, 4), pos('BBB', 36, -1.5)],
    orphaned_positions: [pos('ZZZ', 5, -2)],
    unmanaged_count: 3, generated_at: new Date().toISOString(),
    managed_positions_market_value: 96, true_total_value: 103, consistent_method_value: 101,
  },
  total_pnl_dollars: 3, total_pnl_pct: 0.03,
  stats: {
    n_observations: navs.length, max_drawdown_pct: -0.006, max_drawdown_at: new Date(t0 + 4 * 3600e3).toISOString(),
    mean_cycle_return_pct: 0.0043, std_cycle_return_pct: 0.01, naive_sharpe_per_cycle: 0.43,
  },
  trades,
  trade_summary: { total: 3, buys: 1, sells: 1, failed: 1 },
};
