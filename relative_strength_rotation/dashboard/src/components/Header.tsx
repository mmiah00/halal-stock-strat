import type { DashboardData } from '../types';
import { fmtDate, fmtSnapshotTime } from '../format';

export function Header({ d, reloadMinutes }: { d: DashboardData; reloadMinutes: number }) {
  return (
    <header className="hero">
      <div className="wrap">
        <div className="hero-top">
          <div>
            <h1 className="hero-title">{d.strategy_name}</h1>
            <p className="hero-desc">{d.strategy_description}</p>
          </div>
          <span className="live-badge">
            <span className="live-dot" />
            <span>Live since {fmtDate(d.inception_timestamp)}</span>
          </span>
        </div>
        <div className="generated-note">
          Snapshot generated {fmtSnapshotTime(d.generated_at)} CT — this page auto-refreshes every {reloadMinutes} min
        </div>
        {d.current.settled_cash_warning && (
          <div className="data-warning">⚠ {d.current.settled_cash_warning}</div>
        )}
      </div>
    </header>
  );
}
