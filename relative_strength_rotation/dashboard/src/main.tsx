import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './styles.css';
import './components/chartSetup';
import App from './App';
import { sampleData } from './sampleData';

// Real data is injected into index.html by live/build_dashboard.py. Only the dev server (no
// Python step) falls back to the synthetic sample; a production build never does, so a missing
// injection shows an error instead of silently displaying fake numbers.
const data = window.__DASHBOARD_DATA__ ?? (import.meta.env.DEV ? sampleData : undefined);
const root = createRoot(document.getElementById('root')!);

root.render(
  data ? (
    <StrictMode><App data={data} /></StrictMode>
  ) : (
    <div className="wrap"><div className="data-warning">
      No dashboard data was injected into this page. Run build_dashboard.py to generate dashboard.html.
    </div></div>
  ),
);
