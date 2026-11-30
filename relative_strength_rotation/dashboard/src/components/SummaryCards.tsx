import type { ReactNode } from 'react';
import type { DashboardData } from '../types';
import { fmtDate, fmtPct, fmtUsd } from '../format';

function Card({ label, value, valueClass, sub }: { label: string; value: ReactNode; valueClass?: string; sub: ReactNode }) {
  return (
    <div className="card">
      <div className="card-label">{label}</div>
      <div className={'card-value' + (valueClass ? ' ' + valueClass : '')}>{value}</div>
      <div className="card-sub">{sub}</div>
    </div>
  );
}

export function SummaryCards({ d }: { d: DashboardData }) {
  const c = d.current;
  return (
    <div className="cards">
      <Card
        label="Portfolio Value"
        value={fmtUsd(c.true_total_value)}
        sub={`Settled $${c.settled_cash.toFixed(2)} + pending settlement $${c.unsettled_cash.toFixed(2)} + positions $${c.managed_positions_market_value.toFixed(2)}`}
      />
      <Card
        label="Free Cash"
        value={fmtUsd(c.settled_cash)}
        sub={c.unsettled_cash > 0.01 ? `+ ${fmtUsd(c.unsettled_cash)} pending settlement (~1-2 business days)` : 'fully settled'}
      />
      <Card
        label="Total P&L (since inception)"
        value={fmtUsd(d.total_pnl_dollars)}
        valueClass={d.total_pnl_dollars >= 0 ? 'pos' : 'neg'}
        sub={`${fmtPct(d.total_pnl_pct)} \u00A0·\u00A0 from ${fmtUsd(d.inception_nav)} on ${fmtDate(d.inception_timestamp)}`}
      />
      <Card
        label="Open Positions"
        value={c.managed_positions.length}
        sub="in the managed halal universe right now"
      />
    </div>
  );
}
