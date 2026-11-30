import type { DashboardData } from '../types';
import { fmtDateTime } from '../format';

export function Notes({ d }: { d: DashboardData }) {
  return (
    <details className="notes">
      <summary>Data notes &amp; methodology</summary>
      <div className="notes-body">
        <ul>
          <li><b>Only this strategy's own money is shown.</b> Everything above excludes every other
          holding in the account that existed before this strategy started, or that it never bought —
          those were never this strategy's capital.</li>
          <li><b>The NAV chart</b> plots this strategy's own computed NAV (settled cash + managed
          position value) at the start of each rebalance cycle, exactly as the live script logs it —
          the same method at every point, so it's internally consistent.</li>
          <li><b>One reading was dropped</b> as a confirmed bad data point (not a real NAV):
            <ul>
              {d.nav_dropped.length
                ? d.nav_dropped.map((p) => (
                    <li key={p.timestamp}><code>{fmtDateTime(p.timestamp)}</code> — {p.reason}</li>
                  ))
                : <li>none</li>}
            </ul>
          </li>
          <li><b>"Portfolio Value" at the top</b> includes cash pending settlement (from a recent
          sell, typically clears in 1-2 business days), which the chart's own NAV method deliberately
          excludes (by design, to make good-faith violations structurally impossible). That's why the
          portfolio value card and the chart's most recent point can differ — both are real, they're
          just measuring slightly different things.</li>
          <li><b>Trade notional</b> is matched from each order's preview-order response at execution
          time, not a separate estimate.</li>
          <li>Generate a fresh snapshot any time with <code>python3 build_dashboard.py</code> from{' '}
          <code>relative_strength_rotation/live/</code>.</li>
        </ul>
      </div>
    </details>
  );
}
