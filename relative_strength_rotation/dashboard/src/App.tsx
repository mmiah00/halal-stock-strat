import { useEffect } from 'react';
import type { DashboardData } from './types';
import { Header } from './components/Header';
import { SummaryCards } from './components/SummaryCards';
import { NavChart } from './components/NavChart';
import { TradesPanel } from './components/TradesPanel';
import { StatsPanel } from './components/StatsPanel';
import { Holdings } from './components/Holdings';
import { Notes } from './components/Notes';

// build_dashboard.py is cron-scheduled every 30 minutes during market hours, so a tab left open
// reloads a bit more often than that to pick up each fresh snapshot without being disruptive.
const AUTO_RELOAD_MINUTES = 5;

export default function App({ data }: { data: DashboardData }) {
  useEffect(() => {
    const id = setTimeout(() => location.reload(), AUTO_RELOAD_MINUTES * 60 * 1000);
    return () => clearTimeout(id);
  }, []);

  return (
    <>
      <Header d={data} reloadMinutes={AUTO_RELOAD_MINUTES} />
      <div className="wrap">
        <SummaryCards d={data} />
        <div className="layout">
          <div>
            <NavChart d={data} />
            <TradesPanel d={data} />
          </div>
          <div>
            <StatsPanel d={data} />
            <Holdings d={data} />
          </div>
        </div>
        <Notes d={data} />
      </div>
    </>
  );
}
