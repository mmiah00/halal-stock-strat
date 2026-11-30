import type { DashboardData } from '../types';
import { fmtDateTime, fmtPct } from '../format';

function Row({ label, value, cls }: { label: string; value: string | number; cls?: string }) {
  return (
    <div className="stat-row">
      <span className="stat-label">{label}</span>
      <span className={'stat-value' + (cls ? ' ' + cls : '')}>{value}</span>
    </div>
  );
}

export function StatsPanel({ d }: { d: DashboardData }) {
  const s = d.stats;
  const t = d.trade_summary;
  return (
    <div className="panel">
      <div className="panel-title">Key stats</div>
      <div className="panel-subtitle">Computed from the cycle-level NAV series (small sample — see note).</div>
      <div>
        <Row label="Max drawdown" value={fmtPct(s.max_drawdown_pct)} cls="neg" />
        <div className="stat-note">at {fmtDateTime(s.max_drawdown_at)}</div>
        <Row label="Mean cycle return" value={fmtPct(s.mean_cycle_return_pct)} cls={s.mean_cycle_return_pct >= 0 ? 'pos' : 'neg'} />
        <Row label="Cycle return std. dev." value={(s.std_cycle_return_pct * 100).toFixed(2) + '%'} />
        <Row label="Naive Sharpe (per cycle)" value={s.naive_sharpe_per_cycle.toFixed(2)} />
        <div className="stat-note">
          ⚠ based on only {s.n_observations} cycle observations over a few days — not annualized, not statistically meaningful yet. Treat as directional only.
        </div>
        <Row label="Trades placed" value={t.total} />
        <Row label="Successful buys" value={t.buys} cls="pos" />
        <Row label="Successful sells" value={t.sells} />
        <Row label="Failed orders" value={t.failed} cls="neg" />
      </div>
    </div>
  );
}
