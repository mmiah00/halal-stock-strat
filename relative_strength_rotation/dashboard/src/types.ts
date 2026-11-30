// Mirrors the `data` dict built in live/build_dashboard.py main(). Keep the two in sync.
// Float fields can be NaN (Python's json.dumps emits it, and it is valid in a JS literal).

export interface NavPoint { timestamp: string; nav: number }
export interface DroppedNav { timestamp: string; reason: string }

export interface Position {
  ticker: string;
  shares: number;
  cost_price: number;
  last_price: number;
  market_value: number;
  unrealized_pl: number;
}

export interface CurrentState {
  settled_cash: number;
  settled_cash_warning: string | null;
  unsettled_cash: number;
  managed_positions: Position[];
  orphaned_positions: Position[];
  unmanaged_count: number;
  generated_at: string;
  managed_positions_market_value: number;
  true_total_value: number;
  consistent_method_value: number;
}

export interface Trade {
  timestamp: string;
  side: 'BUY' | 'SELL';
  ticker: string;
  status: string; // 'SUCCESS' | 'FAILED' | 'DRY_RUN'
  notional: number | null;
}

export interface Stats {
  n_observations: number;
  max_drawdown_pct: number;
  max_drawdown_at: string;
  mean_cycle_return_pct: number;
  std_cycle_return_pct: number;
  naive_sharpe_per_cycle: number;
}

export interface TradeSummary { total: number; buys: number; sells: number; failed: number }

export interface DashboardData {
  strategy_name: string;
  strategy_description: string;
  inception_date: string;
  inception_timestamp: string;
  inception_nav: number;
  generated_at: string;
  nav_history: NavPoint[];
  nav_dropped: DroppedNav[];
  current: CurrentState;
  total_pnl_dollars: number;
  total_pnl_pct: number;
  stats: Stats;
  trades: Trade[];
  trade_summary: TradeSummary;
}

declare global {
  interface Window { __DASHBOARD_DATA__?: DashboardData }
}
