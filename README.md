# Edgewise Picks

An Android-first sports picks tracker, built as an installable web app (PWA).

## Current frontend
- Add picks with event, sport, market, selection, odds, and tier.
- Fixed starting stakes: Lean $10, Strong $20, Elite $30.
- Timestamped local pick ledger with Win / Loss / Push settlement.
- Dedicated moneyline parlay builder: Favorites (1–10 legs) and Underdogs (1–3 legs).
- Combined parlay odds, estimated payout, and separate favorites/underdogs performance tracking.
- CSV export for the moneyline parlay ledger.
- Historical backtesting dashboard with date, market, sport, league, and bookmaker filters; fixed Lean / Strong / Elite stake comparison; and performance breakdowns.
- Browser-local storage only; records do not yet sync between devices.

## Run locally
1. Install Node.js 22 or newer.
2. Open a terminal in the `frontend` folder.
3. Run `npm install`.
4. Run `npm run dev` and open the local address shown.
5. Run `npm run build` to create the production build in `frontend/dist`.

## Deployment
The GitHub Actions workflow in `.github/workflows/deploy.yml` builds and deploys the frontend to GitHub Pages when code is pushed to `main`. In the repository's Settings → Pages, set the build and deployment source to **GitHub Actions**. Open the published site in Chrome on Android and use **Install app** or **Add to Home screen**.

## Backend and historical backtesting foundation
A separate FastAPI service currently provides:
- Persistent database models and endpoints for straight picks and moneyline parlays.
- Server-side validation of favorites/underdog leg limits and combined American odds.
- Historical moneyline outcome storage and a protected batch import endpoint.
- A historical parlay backtest endpoint reporting win rate, net profit, and ROI for same-day combinations using imported closing-line outcomes.
- Automated API tests for pick, parlay, historical import, and backtest behavior.

The backend is not hosted yet. The historical backtesting dashboard is built but requires `VITE_API_BASE_URL` to point to the deployed API before it can retrieve results. Set that variable at frontend build time to the backend's base URL (for example, the service's HTTPS origin, without a trailing slash). The app's pick and parlay ledgers still use browser storage. The historical backtest engine has no historical dataset loaded; we must choose a suitable free or low-cost odds/results source and verify its licensing and coverage before meaningful previous-year percentages can be reported. No performance result should be represented as proven until dataset coverage and methodology are verified.

## Important limitations
Live odds, injuries, lineups, weather, AI-generated predictions, sportsbook integrations, cloud accounts, and automated refreshes are not connected. The API has no user accounts or per-user access control and must not be exposed as a public multi-user service yet. Do not add API keys or passwords to this repository. No outcome or profit is guaranteed.
