import {
  Chart as ChartJS, CategoryScale, LinearScale, PointElement, LineElement, Filler, Tooltip, Legend,
} from 'chart.js';

ChartJS.register(CategoryScale, LinearScale, PointElement, LineElement, Filler, Tooltip, Legend);

ChartJS.defaults.color = '#8b95a3';
ChartJS.defaults.font.family = "'Inter', sans-serif";
ChartJS.defaults.borderColor = '#262c34';

export const tooltipStyle = {
  backgroundColor: '#14181d', borderColor: '#262c34', borderWidth: 1,
  titleColor: '#e8ecf1', bodyColor: '#e8ecf1', padding: 10,
} as const;
