import { useMemo, useState } from 'react';
import { Line } from 'react-chartjs-2';
import type { ChartData, ChartOptions } from 'chart.js';
import type { DashboardData } from '../types';
import { fmtDateTime } from '../format';
import { tooltipStyle } from './chartSetup';

type Mode = 'dollar' | 'pct';

export function NavChart({ d }: { d: DashboardData }) {
  const [mode, setMode] = useState<Mode>('dollar');

  const data = useMemo<ChartData<'line'>>(() => ({
    labels: d.nav_history.map((p) => fmtDateTime(p.timestamp)),
    datasets: [{
      label: 'NAV',
      data: d.nav_history.map((p) => (mode === 'pct' ? (p.nav / d.inception_nav - 1) * 100 : p.nav)),
      borderColor: '#3b82f6',
      backgroundColor: 'rgba(59,130,246,0.08)',
      borderWidth: 2,
      pointRadius: 4,
      pointHoverRadius: 6,
      pointBackgroundColor: '#3b82f6',
      tension: 0.15,
      fill: true,
    }],
  }), [d, mode]);

  const options = useMemo<ChartOptions<'line'>>(() => ({
    responsive: true,
    interaction: { mode: 'index', intersect: false },
    plugins: {
      legend: { display: false },
      tooltip: {
        ...tooltipStyle,
        callbacks: {
          label: (ctx) => (mode === 'pct'
            ? 'Return since inception: ' + (ctx.parsed.y ?? 0).toFixed(2) + '%'
            : 'NAV: $' + (ctx.parsed.y ?? 0).toFixed(2)),
        },
      },
    },
    scales: {
      y: {
        grid: { color: '#1b2026' },
        ticks: { callback: (v) => (mode === 'pct' ? Number(v).toFixed(0) + '%' : '$' + v) },
      },
      x: { grid: { display: false } },
    },
  }), [mode]);

  return (
    <div className="panel">
      <div className="panel-title">Portfolio value over time</div>
      <div className="panel-subtitle">
        Every point is this strategy's own NAV computation, logged at the start of each rebalance cycle — hover for detail.
      </div>
      <div className="chart-toggle">
        <button className={'toggle-btn' + (mode === 'dollar' ? ' active' : '')} onClick={() => setMode('dollar')}>$ Value</button>
        <button className={'toggle-btn' + (mode === 'pct' ? ' active' : '')} onClick={() => setMode('pct')}>% Since Inception</button>
      </div>
      <Line data={data} options={options} height={110} />
    </div>
  );
}
