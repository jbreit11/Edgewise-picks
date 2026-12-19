# Hosting the Edgewise API

The API is packaged in the included Dockerfile and listens on the port supplied by the hosting platform (8000 locally by default).

## Required production settings
- `DATABASE_URL`: use a managed PostgreSQL connection string. Do not rely on the container's local SQLite file for production data because container filesystems may be temporary.
- `FRONTEND_ORIGINS`: comma-separated exact browser origins allowed to call the API. Set this to the published app origin.
- `HISTORICAL_IMPORT_KEY`: a long random secret required by the historical data import endpoint. Keep it only in the hosting provider's secret settings; never put it in the frontend or GitHub source.

## Historical backtesting foundation
- `POST /api/backtest/historical/import` accepts up to 5,000 historical moneyline outcome/odds rows per batch and requires the `X-Import-Key` header.
- `POST /api/backtest/markets/import` accepts up to 5,000 historical straight-bet rows per batch and requires the same secret header. Supported market types are moneyline, spread, total, and player prop.
- Import each selectable side as its own row: home and away spread selections, Over and Under totals, and Over and Under player props. Store the actual line value, American closing price, final result (`win`, `loss`, or `push`), sport, league, event identifier, event start, and bookmaker.
- `GET /api/backtest/straight-bets` evaluates straight bets over a date range, with optional filters for market type, sport, league, bookmaker, and market name. It reports sample size, wins, losses, pushes, win rate, total staked, net profit, and ROI. Pushes return the stake and are excluded from the settled-stake ROI denominator.
- `GET /api/backtest/moneyline-parlays` evaluates historical same-day combinations by category, leg count, date range, optional sport, and stake. Parlays remain separate from straight-bet performance.
- Backtests are capped at 50,000 combinations per request. The API only evaluates rows marked as closing lines.
- `POST /api/data/settle-market-history` (protected by `HISTORICAL_IMPORT_KEY`) joins completed scoreboard observations with stored bookmaker odds snapshots and derives moneyline, spread, and total outcomes.
- It selects the latest quote observed strictly before event start for each event/market/selection/line/bookmaker. These rows are labeled `latest_pre_event_snapshot`, **not verified closing lines**. Player props are skipped until player-level final-stat feeds are connected.
- `GET /api/backtest/league-edge-scan` remains limited to verified closing-line rows by default. Set `include_pre_event_snapshots=true` only to inspect the explicitly labeled proxy sample; do not treat proxy results as exact-close profitability.
- Re-running settlement is duplicate-safe. Odds and final-score observations must already be ingested; the endpoint does not fetch providers itself.
- The historical market outcome model now includes a `price_basis` field. Before applying this model change to an existing production database, add a database migration; SQLAlchemy `create_all` does not alter existing tables.
- A historical import is not included in the repository: we still need to find a suitable free or low-cost historical odds/results source. No paid provider should be purchased unless the user explicitly approves it. Results are only as complete and trustworthy as that source's coverage, timestamps, and bookmaker data.

## Before connecting the mobile app
1. Deploy this folder as a Docker web service.
2. Attach a persistent managed PostgreSQL database and set `DATABASE_URL`.
3. Set `FRONTEND_ORIGINS` and `HISTORICAL_IMPORT_KEY` in the hosting provider's secret settings.
4. Confirm `/health` returns `{"status":"ok","service":"edgewise-api"}`.
5. Only then configure the frontend API address and migrate existing local picks.

The API currently has no user accounts or per-user access control. Do not expose private or sensitive data through it until authentication and authorization are implemented. The first release is a single-user development foundation, not a public multi-user service.


## Free sports-data sources

The backend now exposes a source registry at `GET /api/data/providers` and limited scoreboard adapters at `GET /api/data/scoreboard?sport=baseball|basketball|soccer` (optional `date=YYYY-MM-DD` for MLB).

Current adapters:
- MLB Stats API for MLB schedules and scoreboard data.
- SportScore for soccer and basketball match listings; its free tier requires visible attribution.
- SportsDataverse, nflverse, and StatsBomb Open Data are catalogued as open-data sources for historical/statistical ingestion, not falsely presented as live APIs.

The scoreboard endpoint returns provider identity, retrieval time, source URL, attribution flag, and the provider payload. Provider failures are surfaced as HTTP 502 rather than silently returning stale or fabricated data.

Important: this is a first integration layer, not yet a full stats warehouse. Player-level endpoints, injuries, lineups, historical imports, automated refresh scheduling, and odds feeds still need separate adapters and coverage validation. Public/open data licensing must be reviewed before commercial launch. The app must not treat a scoreboard feed as a sportsbook odds feed.


SportScore endpoints exposed by the API:
- `GET /api/data/sportscore/match?sport=football&id=<match-id>`
- `GET /api/data/sportscore/player?sport=basketball&slug=<player-slug>`
- `GET /api/data/sportscore/standings?sport=football&slug=<competition-slug>`
- `GET /api/data/sportscore/topscorers?sport=football&slug=<competition-slug>`
- `GET /api/data/sportscore/leaders?sport=basketball&slug=nba`
- `GET /api/data/sportscore/team-leaders?sport=basketball&slug=nba`
- `GET /api/data/sportscore/team?sport=football&slug=<team-slug>`
- `GET /api/data/sportscore/bracket?sport=football&slug=<competition-slug>`
- `GET /api/data/sportscore/tracker?sport=football&id=<match-id>`

SportScore documents fixtures, match details, team schedules, standings, top scorers, player profiles, basketball player leaders, team leaders, brackets and match trackers. Its free attribution tier requires a visible "Powered by SportScore" link on pages using its data and is subject to fair-use limits. The current adapter returns source attribution and retrieval time with every response. See https://sportscore.com/developers/ for current terms and schemas.

The live scoreboard adapter now accepts baseball (MLB Stats API), soccer, basketball, cricket and tennis (SportScore). It does not imply that those feeds provide betting odds, complete player props, or every league worldwide.


## Venue weather

`GET /api/data/weather?latitude=42.27&longitude=-89.09&date=2026-12-21&event_hour=19`

The endpoint uses Open-Meteo's no-key forecast API for dates from today through 16 days ahead, and its historical archive endpoint for past dates. It returns hourly temperature, apparent temperature, humidity, precipitation probability and amount, wind speed/gusts, weather code, venue timezone, and an optional event-hour slice. Coordinates must identify the actual venue; city-center or user-location weather should not be substituted for stadium conditions.

Attribution must be shown wherever weather is displayed: "Weather data by Open-Meteo.com" with a link to https://open-meteo.com/. Important licensing distinction: Open-Meteo's public API is free for non-commercial use; a commercial app must obtain an appropriate commercial plan or permission. Its weather data is CC BY 4.0 and requires attribution. Confirm current terms before a commercial launch. Forecasts are not guarantees, and archived observations are not the forecast that was available before a historical game.


## Venue roof and weather guardrails

- `GET /api/data/venues/{venue_name}` returns curated roof/enclosure facts for recognized venues. Unknown venues stay explicitly unknown.
- `GET /api/data/event-context?venue_name=Lambeau%20Field&date=2026-12-21&event_hour=19` combines venue metadata with weather only when outdoor exposure is established.
- Fixed domes suppress outdoor weather from game-condition inputs.
- Open-air venues use venue-coordinate weather.
- Retractable roofs require a confirmed game-time `roof_status=open` or `roof_status=closed`. If unknown, weather is blocked from game-condition inputs rather than guessed.
- The curated venue list is an initial set, not complete coverage. Add verified venues and aliases as coverage expands. Event-specific roof status is not yet automatically sourced; do not represent the optional query override as independently verified.
- Retractable canopies (for example T-Mobile Park) are not treated as sealed domes; the metadata flags partial exposure separately.


## Normalized sports observation store

The backend now has a source-attributed `data_observations` table for normalized event, team, player, and venue metrics. It stores sport/league, event identity and start time, entity identity, metric name, numeric or text value, unit, source/provider, source record ID, observation timestamp, and context metadata (for example season, game sample, home/away, or competition).

- `POST /api/data/observations/import` accepts up to 5,000 observations per batch and requires `X-Import-Key` matching the server-side `HISTORICAL_IMPORT_KEY`.
- `GET /api/data/observations` supports filters for sport, entity type/ID, event key, metric and source.
- Duplicate rows are skipped using sport + entity + metric + provider + source record ID + observation timestamp.
- Values must be numeric or text; source and observed timestamp are retained so downstream models can audit freshness and provenance.

This is a storage and ingestion foundation, not an automated feed yet. Provider adapters must map their source-specific responses into this normalized format before they can drive picks. Do not accept client-supplied data as trusted model truth without source validation, freshness checks and quality rules. The current import key is a shared server secret; never put it in the public frontend. Before production, add user-level access control for private picks and a dedicated ingestion service/secret rotation.


### Data freshness monitoring

`GET /api/data/quality` groups stored observations by sport, source and metric, reports record counts and newest observation times, and labels groups fresh or stale. Initial default freshness limits are 2 minutes for live scores, 30 minutes for injuries/lineups, 1 hour for weather, 6 hours for standings, and 24 hours for player/team/season stats and schedules. Unknown metric names use a 24-hour default and are explicitly flagged. These are configurable engineering guardrails, not claims that a provider updates at those intervals or that its data is accurate. The prediction engine should reject stale critical inputs rather than quietly treating them as current.


### MLB player and roster endpoints

- `GET /api/data/mlb/player/{person_id}/stats?season=2026&group=hitting&stats=season` retrieves official MLB hitting, pitching or fielding stats. Supported splits are season, game log and year-by-year.
- `GET /api/data/mlb/team/{team_id}/roster?season=2026&roster_type=active` retrieves the team's active, 40-man or non-roster list.
- These endpoints return source URLs, retrieval timestamps and raw official API data. They are MLB-only and are not yet automatically normalized into the observation store; the next integration step is mapping stable player/team IDs and selected metrics into observations.


MLB player-stat responses now also include `normalized_observations`: numeric season/game-log metrics are mapped into the shared Edgewise player-observation shape with player ID, season, split, sample-size context, source record ID and retrieval timestamp. This allows the response's normalized rows to be sent to `/api/data/observations/import` without hand-renaming every statistic. Non-numeric labels are deliberately excluded. This is the first provider-specific normalization adapter; equivalent mappings are still needed for other sports and providers.


#### Protected MLB player-stat refresh

`POST /api/data/mlb/player/{person_id}/stats/refresh?season=2026&group=hitting&stats=season` fetches official MLB player statistics, normalizes numeric metrics, and writes them directly to the shared observation store. It requires the server-side `HISTORICAL_IMPORT_KEY` in the `X-Import-Key` header. Repeating the same source record at the same observation timestamp is safely deduplicated. This is a callable refresh operation, not yet a scheduled job; a secure scheduler still needs to be configured after backend hosting and secrets are set up.


#### Protected MLB roster refresh

`POST /api/data/mlb/team/{team_id}/roster/refresh?season=2026&roster_type=active` fetches a current MLB roster and stores each player's roster status and position as normalized observations. It uses the same server-side import secret and deduplication rules as player-stat refresh. This gives the future baseball model a source-attributed roster context, but it does not yet determine confirmed starting lineups, injuries, batting order or pitcher availability.


#### Protected MLB scoreboard refresh

`POST /api/data/mlb/scoreboard/refresh?date=2026-07-04` retrieves the official MLB schedule/scoreboard and stores normalized event status plus home/away team scores in the shared observation store. It requires the server-side `HISTORICAL_IMPORT_KEY` in the `X-Import-Key` header. Repeat refreshes create new timestamped observations when the provider data is observed again; exact duplicate imports are skipped. This is callable on demand; it is not a continuously running feed or scheduled refresh until a hosted scheduler is configured.


## Scheduled MLB scoreboard collection

A GitHub Actions workflow at `.github/workflows/refresh-mlb-scoreboard.yml` is configured to run every 15 minutes and can also be started manually. After the backend is hosted, add two GitHub repository Actions secrets:
- `EDGEWISE_API_URL`: the base URL of the hosted Edgewise API, without a trailing slash.
- `HISTORICAL_IMPORT_KEY`: the same strong secret configured on the backend.

Until both secrets are present, the workflow safely skips rather than attempting an unauthenticated request. It uses the current Eastern Time calendar date for MLB's schedule. The workflow only refreshes MLB scoreboard data; other sports and player/roster refresh schedules still need provider-specific workflows and hosting.


## Priority sports data sources: NFL, NCAAB and NHL

The current development priority is NFL, NCAA men's Division I basketball (NCAAB), and NHL. MLB support remains in the codebase and will be completed after the priority sports are working.

### NFL — nflverse public releases
- Provider registry: `GET /api/data/providers`.
- Fetch schedule rows: `GET /api/data/pro/nfl/schedules`.
- Fetch season player statistics: `GET /api/data/pro/nfl/player_stats?season=2026`.
- Fetch injury reports: `GET /api/data/pro/nfl/injuries?season=2026`.
- Fetch weekly team stats: `GET /api/data/pro/nfl/team_stats?season=2026`.
- Fetch depth charts: `GET /api/data/pro/nfl/depth_charts?season=2026`.
- Fetch rosters: `GET /api/data/pro/nfl/rosters?season=2026`.
- Protected refresh/import for the normalized resources uses `POST /api/data/pro/nfl/{resource}/refresh?season=2026` with `X-Import-Key`.
- The source publishes weekly player statistics, rosters, injuries, depth charts, play-by-play and schedules. Schedules may update every few minutes on game days; injury/depth/roster feeds follow their upstream schedules. This is not a guaranteed live sportsbook odds feed.

### NCAAB — NCAA.com community API
- Daily scoreboard: `GET /api/data/pro/ncaab/scoreboard?date=2026-12-19`.
- Current-season schedule: `GET /api/data/pro/ncaab/schedule?season=2026` (uses the upstream schedule-alt route; the older monthly schedule endpoint is limited to 2025 and earlier).
- AP rankings: `GET /api/data/pro/ncaab/rankings`.
- Game boxscore / play-by-play / team stats: `GET /api/data/pro/ncaab/boxscore?game_id=GAME_ID`, `play_by_play`, or `team_stats`.
- Stat-category discovery: `GET /api/data/pro/ncaab/stat_categories` lists NCAA's available individual/team stat categories.
- Stat data: `GET /api/data/pro/ncaab/stats?season=2026&stat_path=individual/20` or `team/28`; current season uses the upstream `current` period alias.
- Protected NCAAB stat ingestion: `POST /api/data/pro/ncaab/stats/refresh?season=2026&stat_path=team/28` (or `individual/20`) with `X-Import-Key`.
- School directory: `GET /api/data/pro/ncaab/schools`.
- This is an unofficial community wrapper around NCAA.com pages. Its current OpenAPI documents a 5-requests-per-second public limit per IP (the README may be older); responses are currently fetched on demand and not yet normalized into the prediction observation store.

### NHL — NHL public web endpoints
- Scores: `GET /api/data/pro/nhl/score?date=2026-12-19`.
- Schedule: `GET /api/data/pro/nhl/schedule?date=2026-12-19`.
- Standings: `GET /api/data/pro/nhl/standings`.
- Team roster: `GET /api/data/pro/nhl/roster?team=CHI`.
- Skater/goalie leaders: `GET /api/data/pro/nhl/skater_leaders` and `goalie_leaders`.
- Game boxscore, play-by-play and landing data: use `boxscore`, `play_by_play`, or `landing` with `game_id`.
- Player profile: use `player` with `player_id`.
- Protected scoreboard refresh: `POST /api/data/pro/nhl/score/refresh?date=2026-12-19` with `X-Import-Key`; normalized event status and home/away scores are stored.
- Protected season leader refreshes: `POST /api/data/pro/nhl/skater_leaders/refresh` and `POST /api/data/pro/nhl/goalie_leaders/refresh`; normalized player stat leader rows are stored.
- The NHL web endpoints are publicly reachable but undocumented and not a contractual commercial feed. Their stability and reuse terms must be verified before monetization.

These routes provide source access and initial normalized storage, not finished predictions. The next work is to ingest NCAAB game results into the common observation schema, schedule safe refreshes, build feature sets from historical results, and connect those features to the pick engine. Live sportsbook odds, verified player prop markets, injury/news coverage, and a validated prediction model remain separate work.


### Normalized scoreboard ingestion and first analysis layer

- Protected NCAAB scoreboard refresh: `POST /api/data/pro/ncaab/scoreboard/refresh?date=YYYY-MM-DD` with `X-Import-Key`. It stores event status and home/away scores in the shared observation table.
- NHL scoreboard refresh stores game status and home/away scores. NFL schedule, injury, depth-chart, roster, weekly player-stat and weekly team-stat refreshes use the same normalized observation store.
- GitHub Actions workflow `.github/workflows/refresh-priority-sports.yml` is configured for NHL scores and NFL schedules every 10 minutes, NCAAB scoreboards every 20 minutes, NHL player leader refreshes once daily, and NFL injuries/depth charts/rosters/player stats/team stats once daily. It requires repository secrets `EDGEWISE_API_URL` and `HISTORICAL_IMPORT_KEY`; without them it intentionally skips collection. This workflow does not itself provide backend hosting.
- `GET /api/analysis/team-ratings?sport=nfl|ncaab|nhl` calculates transparent Elo ratings from completed games already stored. It only uses events with final statuses and both team scores.
- `GET /api/analysis/matchup?sport=...&home_team_id=...&away_team_id=...&home_odds_american=...&away_odds_american=...` returns exploratory Elo probabilities, de-vigged market probabilities and percentage-point differences. It requires at least five completed games per team by default before marking a matchup eligible for further pick ranking.
- These Elo outputs are a first research baseline, not a validated betting model or an automatic bet recommendation. Calibration, season resets, opponent strength adjustments, venue-specific effects, player availability, market movement, and walk-forward testing still need implementation.


### ESPN public odds benchmark for NFL, NCAAB and NHL

- Discover games and event IDs: `GET /api/data/espn/nfl/scoreboard?date=YYYY-MM-DD`, and replace `nfl` with `ncaab` or `nhl`.
- Fetch an event's available lines: `GET /api/data/espn/{sport}/odds/{event_id}?home_team=HOME_ABBR&away_team=AWAY_ABBR`.
- Store a timestamped odds snapshot: `POST /api/data/espn/{sport}/odds/{event_id}/refresh?home_team=HOME_ABBR&away_team=AWAY_ABBR` with `X-Import-Key`. Include `event_start_at` when known.
- Batch refresh upcoming/live games: `POST /api/data/espn/{sport}/odds/refresh?date=YYYY-MM-DD&max_events=30` with `X-Import-Key`. This skips completed games and caps work per run.
- Read stored quotes: `GET /api/odds?sport=nfl` or filter by `event_key`, `market_type`, and `bookmaker`.
- Current normalizer supports moneylines, spreads when the favored side can be identified from ESPN's details and supplied team abbreviations, and totals when American prices are supplied. It deliberately drops non-American prices and ambiguous spreads instead of guessing.
- ESPN is an undocumented public endpoint, not an official supported developer API or a guaranteed commercial data license. It may return no lines, one provider, incomplete markets, or change without notice. Player props are not yet covered by this adapter. Do not treat it as a permanent production feed until terms, reliability and coverage are verified.
- The scheduled GitHub Actions workflow now calls the batch odds refresh for NFL/NHL every 10 minutes and NCAAB every 20 minutes, capped at 30 upcoming/live events per sport/date. These jobs skip until backend hosting secrets are configured; NCAAB dates with more than 30 games will be partially covered per run.


## Multi-sport and international league coverage

- `GET /api/data/espn/leagues` returns the current league catalog.
- `GET /api/data/espn/{sport_category}/{league_code}/scoreboard?date=YYYY-MM-DD` retrieves a league scoreboard. Supported categories are football, basketball, hockey, baseball and soccer. Current catalog includes NFL, NCAA football, NCAA men's/women's basketball, NBA, WNBA, EuroLeague, Spanish ACB, Australian NBL, NHL, AHL, PWHL, NCAA men's hockey, MLB, NCAA baseball, KBO, and a range of international soccer competitions including English lower divisions (Championship, League One and League Two), Spain Segunda, Germany 2. Bundesliga, Italy Serie B, France Ligue 2, Netherlands Eerste Divisie, Scotland Championship, UEFA competitions, MLS, Brazil, Argentina and Mexico.
- `POST /api/data/espn/{sport_category}/{league_code}/scoreboard/refresh` imports normalized event states and team scores using `X-Import-Key`.
- `GET /api/data/espn/{sport_category}/{league_code}/odds/{event_id}` retrieves available event prices. `POST /api/data/espn/{sport_category}/{league_code}/odds/{event_id}/refresh` stores them. `POST /api/data/espn/{sport_category}/{league_code}/odds/refresh` checks upcoming events on a date and stores published quotes, with a conservative event cap.
- The Android-first Sports Data Center now has a league selector for these competitions. The interface uses the same ESPN public feed routes.
- The scheduled GitHub Actions workflow includes two daily passes over selected international soccer, basketball and hockey leagues, alongside the more frequent NFL/NHL/NCAAB refreshes. It requires repository secrets `EDGEWISE_API_URL` and `HISTORICAL_IMPORT_KEY`, and a hosted backend. Without both secrets and a deployed API it skips collection; a schedule in GitHub is not proof that data is being collected yet.
- `GET /api/backtest/league-edge-scan` groups imported historical closing-line outcomes by sport, league, market and bookmaker. It reports flat-stake net profit, ROI and a 95% win-rate interval, and flags segments below the minimum settled-bet threshold. It is a screening tool, not a validated edge detector; any promising segment needs an untouched out-of-sample test and checks for multiple comparisons and market capacity.
- ESPN endpoints used here are public but undocumented. A league catalog entry does not guarantee that ESPN covers the league on the requested date or publishes odds for it. Data rights and commercial reuse must be reviewed before monetization. The league catalog is an expansion path, not a claim of complete global coverage.
- Football-Data.co.uk has extensive historical European and worldwide soccer results/odds data, including lower divisions, but its published terms currently restrict its free files to private individual use and prohibit commercial use and automated bot/AI data use. Edgewise must not ingest or train on those files for this app unless explicit permission or a suitable license is obtained.
- International hockey remains thinner than international soccer: the current no-key ESPN targets include AHL, PWHL and NCAA men's hockey, while broad European league coverage (such as SHL, Liiga, DEL and KHL) still needs a reliable, permitted source. Do not assume those leagues are available just because the app supports a sport category.


## SportAPI: global soccer, basketball and hockey

- SportAPI is now an additional server-side provider for soccer, basketball and hockey. Its published free tier is 1,000 requests/day and 7,000/month; it requires an API key and has no bookmaker odds.
- Create a free SportAPI account and keep the key private. When the backend is hosted, set `SPORTAPI_API_KEY` in the backend's secret/environment settings. Never place it in React, GitHub source, or a public URL. No purchase is required for the free tier.
- `GET /api/data/sportapi/{sport}/leagues` fetches the live league catalog. Sport values: soccer, basketball, hockey.
- `GET /api/data/sportapi/{sport}/scoreboard?date=YYYY-MM-DD&tz=America/Chicago&league={optional_slug}` fetches a date scoreboard. Leave the league filter empty to request all leagues returned for that sport/date.
- `POST /api/data/sportapi/{sport}/scoreboard/refresh` imports normalized event status and team scores to the shared observation store. It requires `X-Import-Key`.
- Current SportAPI documentation describes broad soccer coverage (147 leagues/cups), basketball including NCAA, EuroLeague, EuroCup and NBL, and hockey including NHL, SHL, Liiga, SDHL, PWHL, NCAA and Olympic competitions. Data depth varies; some competitions provide scores only. The provider does not supply sportsbook odds.
- The scheduled refresh workflow now requests soccer, basketball and hockey scoreboards twice daily through the hosted backend. It still requires `EDGEWISE_API_URL`, `HISTORICAL_IMPORT_KEY` in GitHub Actions and `SPORTAPI_API_KEY` on the backend host. If any are missing, live collection will not occur.
