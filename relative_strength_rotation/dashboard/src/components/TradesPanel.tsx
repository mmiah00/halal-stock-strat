import { useMemo } from 'react';
import { Scatter } from 'react-chartjs-2';
import type { ChartData, ChartOptions } from 'chart.js';
import type { DashboardData, Trade } from '../types';
import { fmtDateTime } from '../format';
import { tooltipStyle } from './chartSetup';

interface Pt { x: number; y: number }

function TradesChart({ trades }: { trades: Trade[] }) {
  // Plotted against an index axis (oldest -> newest) so no date adapter is needed; only the
  // position in the sequence has to line up with the tick labels.
  const { labels, data } = useMemo(() => {
    const real = trades.filter((t) => t.status !== 'DRY_RUN').slice().reverse();
    const points = (side: Trade['side']): Pt[] =>
      real.flatMap((t, x) => (t.side === side && t.notional != null ? [{ x, y: t.notional }] : []));
    const chartData: ChartData<'scatter', Pt[]> = {
      datasets: [
        { label: 'Buy', data: points('BUY'), backgroundColor: '#16c784', pointRadius: 5, pointHoverRadius: 7 },
        { label: 'Sell', data: points('SELL'), backgroundColor: '#ea3943', pointRadius: 5, pointHoverRadius: 7 },
      ],
    };
    return { labels: real.map((t) => fmtDateTime(t.timestamp)), data: chartData };
  }, [trades]);

  const options = useMemo<ChartOptions<'scatter'>>(() => ({
    responsive: true,
    plugins: {
      legend: { position: 'top', labels: { boxWidth: 10, padding: 14, font: { size: 11.5 } } },
      tooltip: {
        ...tooltipStyle,
        callbacks: {
          label: (ctx) => {
            const p = ctx.raw as Pt;
            return `$${p.y.toFixed(2)} — ${labels[p.x] ?? ''}`;
          },
        },
      },
    },
    scales: {
      x: {
        type: 'linear', min: -1, max: labels.length,
        grid: { color: '#1b2026' },
        ticks: {
          maxRotation: 0, autoSkip: true, maxTicksLimit: 8,
          callback: (v) => labels[Number(v)] ?? '',
        },
      },
      y: {
        grid: { color: '#1b2026' },
        ticks: { callback: (v) => '$' + v },
        title: { display: true, text: 'Notional ($)', color: '#5a6473', font: { size: 11 } },
      },
    },
  }), [labels]);

  return <Scatter data={data} options={options} height={90} />;
}

export function TradesPanel({ d }: { d: DashboardData }) {
  return (
    <div className="panel">
      <div className="panel-title">Buy / sell log</div>
      <div className="panel-subtitle">Every order this strategy has placed on real money, sized by estimated notional.</div>
      <TradesChart trades={d.trades} />
      <div className="table-scroll" style={{ marginTop: 16 }}>
        <table>
          <thead>
            <tr>
              <th>Date / Time (CT)</th><th>Side</th><th>Ticker</th><th>Status</th>
              <th style={{ textAlign: 'right' }}>Notional</th>
            </tr>
          </thead>
          <tbody>
            {d.trades.map((t, i) => (
              <tr key={`${t.timestamp}-${t.ticker}-${i}`}>
                <td>{fmtDateTime(t.timestamp)}</td>
                <td className={`side-${t.side.toLowerCase()}`}>{t.side}</td>
                <td>{t.ticker}</td>
                <td><span className={`badge badge-${t.status === 'SUCCESS' ? 'success' : 'failed'}`}>{t.status}</span></td>
                <td style={{ textAlign: 'right' }}>{t.notional != null ? '$' + t.notional.toFixed(2) : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
