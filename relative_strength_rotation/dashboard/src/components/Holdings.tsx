import { Fragment } from 'react';
import type { DashboardData } from '../types';
import { fmtSignedUsd } from '../format';

export function Holdings({ d }: { d: DashboardData }) {
  const c = d.current;
  const sorted = [...c.managed_positions].sort((a, b) => b.market_value - a.market_value);
  return (
    <div className="panel">
      <div className="panel-title">Current holdings</div>
      <div className="panel-subtitle">
        {c.managed_positions.length} positions, ${c.managed_positions_market_value.toFixed(2)} total
      </div>
      <div>
        {sorted.map((p) => (
          <div className="holding-row" key={p.ticker}>
            <div>
              <div className="holding-ticker">{p.ticker}</div>
              <div className="holding-detail">{p.shares.toFixed(5)} sh @ ${p.cost_price.toFixed(2)}</div>
            </div>
            <div className="holding-value">
              <div>${p.market_value.toFixed(2)}</div>
              <div className={p.unrealized_pl >= 0 ? 'pos' : 'neg'} style={{ fontSize: 11 }}>
                {fmtSignedUsd(p.unrealized_pl)}
              </div>
            </div>
          </div>
        ))}
      </div>
      {c.orphaned_positions.length > 0 && (
        <div className="orphan-box">
          {c.orphaned_positions.map((p, i) => (
            <Fragment key={p.ticker}>
              {i > 0 && <><br /><br /></>}
              <b>{p.ticker}</b> — {p.shares.toFixed(5)} sh, worth ${p.market_value.toFixed(2)} ({fmtSignedUsd(p.unrealized_pl)}).
              {' '}Bought by this strategy, then removed from the halal universe — it's now orphaned: the
              strategy will never automatically sell it again. Excluded from every number above. Sell it
              manually in Webull if you want it gone.
            </Fragment>
          ))}
        </div>
      )}
    </div>
  );
}
