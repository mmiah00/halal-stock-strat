# Rotation dashboard (React + TypeScript)

Source for the dashboard page. Python still owns the data: `../live/build_dashboard.py` reads the
logs and the live Webull account, then injects a JSON object into the built page.

- `npm install` once, then:
- `npm run dev` — local UI development against synthetic data (`src/sampleData.ts`)
- `npm run build` — typechecks, builds a single self-contained HTML file, and installs it as
  `../live/dashboard_template.html`. Rerun this after any change here, and commit the template.
- `src/types.ts` mirrors the `data` dict in `build_dashboard.py` — change them together.

`index.html` carries the `/*__DASHBOARD_DATA__*/` placeholder that `build_dashboard.py` fills in.
The build fails if it goes missing.
