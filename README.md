# Edgewise Picks

An Android-first sports picks tracker, built as an installable web app (PWA).

## Current build
- Add picks with event, sport, market, selection, odds, and tier.
- Fixed starting stakes: Lean $10, Strong $20, Elite $30.
- Timestamped local pick ledger with Win / Loss / Push settlement.
- Bankroll, win-rate, and net-result summary.
- Data is stored in the browser on the device; this version does not sync between devices.
- Demo/sample picks are not included in results.

## Run locally
1. Install Node.js 22 or newer.
2. Open a terminal in the `frontend` folder.
3. Run `npm install`.
4. Run `npm run dev` and open the local address shown.
5. Run `npm run build` to create the production build in `frontend/dist`.

## Deployment
The GitHub Actions workflow in `.github/workflows/deploy.yml` builds and deploys the frontend to GitHub Pages when code is pushed to `main`. In the repository's Settings → Pages, set the build and deployment source to **GitHub Actions**. The site will then be available at the repository's GitHub Pages address. Open it in Chrome on Android and use the browser menu's **Install app** or **Add to Home screen** option.

## Important limitations
This is an early working tracker, not a live betting-picks service. Live odds, injuries, lineups, weather, AI-generated predictions, sportsbook integrations, cloud accounts, and automated refreshes are not connected. Performance numbers reflect only picks manually entered and settled in this browser. No outcome or profit is guaranteed.


## Backend foundation (early development)
A separate FastAPI service now provides:
- A health endpoint at `/health`.
- Persistent pick records in SQLite locally (PostgreSQL can be supplied through `DATABASE_URL` for hosting).
- Server-side fixed stakes for Lean ($10), Strong ($20), and Elite ($30).
- Pregame-only pick creation and settlement only after event start.
- Duplicate-settlement protection and automated API tests.

### Run the backend locally
1. From the `backend` folder, create a Python virtual environment.
2. Install dependencies with `pip install -r requirements-dev.txt`.
3. Start the API with `uvicorn app.main:app --reload`.
4. Open `/docs` on the local API address to inspect and try the endpoints.

The backend is not hosted or connected to the Android app yet. The app still uses browser storage until we deploy the API, connect the screens, and verify cloud persistence. Do not add API keys or passwords to this repository.
