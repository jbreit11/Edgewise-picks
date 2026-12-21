import { useMemo, useState } from 'react';

type League = { sport: 'football' | 'basketball' | 'hockey' | 'baseball' | 'soccer'; code: string; label: string; group: string };
type DataSource = 'espn' | 'sportapi';
type Game = {
  id: string; name: string; date?: string;
  home: { name: string; abbreviation: string; score?: string };
  away: { name: string; abbreviation: string; score?: string };
  status: string;
};
type Quote = { market_type: string; market_name: string; selection: string; line_value: number | null; odds_american: number; bookmaker: string };
type QuoteComparison = { key: string; market: string; line: number | null; best: { selection: string; bookmaker: string; odds: number; line: number | null }[]; noVig: { bookmaker: string; selections: { selection: string; probability: number }[]; overround: number }[] };
type OddsQualityRow = { sport: string; league: string; market_type: string; bookmaker: string; quotes_stored: number; events_covered: number; oldest_quote_at: string; newest_quote_at: string; newest_quote_age_seconds: number; freshness_limit_seconds: number; freshness: 'fresh'|'stale' };
type OddsMovement = { market_type: string; market_name: string; selection: string; bookmaker: string; opening_line_value: number | null; line_value: number | null; opening_odds_american: number; current_odds_american: number; opening_observed_at: string; latest_observed_at: string; snapshots: number; price_changed: boolean; line_changed: boolean };
type QualityRow = { sport: string; source: string; metric: string; observations: number; newest_observed_at: string; age_seconds: number; freshness_limit_seconds: number; freshness: 'fresh'|'stale'; used_default_freshness_policy: boolean };
type PlayerMetric = { metric: string; value_number: number | null; value_text: string | null; unit: string; source: string; observed_at: string; event_key: string | null; context: Record<string, unknown> };
type PlayerGameLog = { event_key: string; game_date: string | null; opponent: string | null; team: string | null; metrics: PlayerMetric[] };
type PlayerProfile = { sport: string; league: string; player_id: string; player_name: string; metric_count: number; game_count: number; newest_observation_at: string | null; metrics: PlayerMetric[]; game_logs: PlayerGameLog[] };
type PropSummary = { games: number; average: number | null; median: number | null; minimum: number | null; maximum: number | null; hit_rate_over: number | null; hit_rate_under: number | null; push_rate: number | null };
type PropBaseline = { requested_opponent_team_id?: string | null; requested_opponent_matchup_found?: boolean; recency_weighted_baseline?: { games_sampled: number; estimated_value: number; historical_weighted_over_rate_pct: number; historical_weighted_under_rate_pct: number; historical_weighted_push_rate_pct: number; weighted_standard_deviation: number; line_gap: number; line_distance_in_standard_deviations: number | null; one_sd_lower: number; one_sd_upper: number; note: string } | null; opportunity_scenario?: { production_metric: string; opportunity_metric: string; paired_games: number; recent_window_paired_games: number; recency_weighted_production_per_opportunity: number; recent_opportunities_per_game: number; scenario_value: number; note: string } | null; games_available: number; line: number | null; last_5: PropSummary; last_10: PropSummary; all_returned_games: PropSummary; consistency: { sample_games: number; sample_standard_deviation: number | null; coefficient_of_variation_pct: number | null; current_over_streak: number | null; note: string }; recent_trend: { recent_5_average: number; previous_5_average: number; difference: number; direction: string; comparison_games: number } | null; opponent_splits: (PropSummary & { opponent_team_id: string | null; opponent_team: string; home_away: string })[]; opponent_defense?: { team_id: string; team: string; games_sampled: number; offensive_production_allowed: Record<string, { games: number; average_allowed: number | null; last_5_average: number | null }>; note: string }[]; opponent_position_defense?: { team_id: string; team: string; positions: { position: string; games_sampled: number; production_allowed: Record<string, { games: number; average_allowed: number | null; last_5_average: number | null }> }[]; note: string }[]; game_context: { event_key: string; game_date: string | null; opponent_team: string | null; home_away: string | null; stadium: string | null; roof: string | null; surface: string | null; temperature_f: number | null; wind_mph: number | null }[]; player_availability: Record<string, { value: string | number | null; observed_at: string; source: string }>; workload: { metric: string; games_with_data: number; last_5_average: number | null; previous_5_average: number | null; difference: number | null; direction: string | null; note: string } | null; workload_signals?: Record<string, { games_with_data: number; recent_window_games_with_data: number; previous_window_games_with_data: number; last_5_average: number | null; previous_5_average: number | null; difference: number | null; direction: string | null; comparison_ready: boolean; minimum_comparison_games_per_window: number; note: string }>; games: { event_key: string; value: number; observed_at: string; game_date: string | null; source: string }[]; data_note: string };
type NflSlateEvent = { event_id: string; event_key: string; name: string; event_start_at: string | null; status: string; completed: boolean; home_team: { id: string; name: string | null; score: string | null }; away_team: { id: string; name: string | null; score: string | null }; venue: string | null; odds_coverage: { stored_quote_count: number; markets_available: string[]; has_moneyline: boolean; has_spread: boolean; has_total: boolean }; model_status: string };
type NflSlate = { sport: string; date: string | null; provider: string | null; checked_at: string | null; events: NflSlateEvent[]; event_count: number; events_with_any_stored_odds: number; warning: string };
type NflPlayerProjection = { rank: number; player_id: string; player_name: string; position: string | null; metric: string; opportunity_metric: string; estimated_value: number; recency_weighted_efficiency_per_opportunity: number; recent_opportunities_per_game: number; usage_change_pct_vs_previous_five: number | null; efficiency_stddev_per_opportunity: number; efficiency_cv_pct: number | null; production_games: number; paired_games: number; recent_paired_games: number; latest_game_at: string; method: string };
type NflTouchdownPlayer = { rank: number; position_rank: number; total_rushing_tds: number; total_receiving_tds: number; player_id: string; player_name: string; position: string | null; games_sampled: number; total_rushing_receiving_tds: number; td_per_game: number; recency_weighted_td_per_game: number; games_with_td: number; historical_td_scoring_rate_pct: number; last_five_tds: number; last_five_games_with_td: number; last_five_scoring_rate_pct: number; last_ten_games_with_td: number; last_ten_scoring_rate_pct: number; opportunity_games_sampled: number; season_red_zone_targets: number; season_red_zone_carries: number; season_inside_5_targets: number; season_inside_5_carries: number; last_five_red_zone_targets: number; last_five_red_zone_carries: number; last_five_inside_5_targets: number; last_five_inside_5_carries: number; latest_game_at: string };
type NflTouchdownBoard = { generated_at: string; players_ranked: number; position_counts: Record<string, number>; eligible_players_before_limit: number; excluded_insufficient_games: number; minimum_games: number; players: NflTouchdownPlayer[]; warning: string };
type NflRedZoneTdSignal = { prior_games: number; opportunity_threshold_per_game: number; players_evaluated: number; prediction_rows: number; high_prior_usage: { samples: number; games_with_td: number; next_game_td_rate_pct: number | null; average_prior_red_zone_opportunities_per_game: number | null }; low_prior_usage: { samples: number; games_with_td: number; next_game_td_rate_pct: number | null; average_prior_red_zone_opportunities_per_game: number | null }; high_minus_low_td_rate_percentage_points: number | null; warning: string; model_status: string };
type NflProjectionBoard = { metric: string; generated_at: string; players_ranked: number; eligible_players_before_limit: number; excluded_insufficient_production: number; excluded_insufficient_usage: number; minimum_production_games: number; minimum_paired_usage_games: number; recent_usage_window: number; players: NflPlayerProjection[]; model_status: string; warning: string };
type PlayerReadinessCoverage = { sport: string; league: string; metric: string; source: string; observation_count: number; player_count: number; event_count: number; game_level_observation_count: number; game_level_player_count: number; game_level_event_count: number; latest_game_at: string | null; latest_observed_at: string | null };
type PlayerReadiness = { generated_at: string; sports_with_numeric_player_data: { sport: string; leagues_with_player_data: number; distinct_metrics: string[]; observation_rows: number; coverage_groups: number }[]; coverage: PlayerReadinessCoverage[]; sports_not_yet_observed: string[]; model_readiness_note: string };

type NflOpportunityBacktest = { evaluation_count: number; baseline: { mae: number | null; rmse: number | null; mean_error: number | null }; opportunity_scenario: { mae: number | null; rmse: number | null; mean_error: number | null }; comparison: { mae_improvement_pct: number | null; opportunity_lower_error_games: number; baseline_lower_or_equal_error_games: number; interpretation: string }; skipped_targets: Record<string, number>; predictions: { event_key: string; actual: number; recency_weighted_baseline: number; opportunity_scenario: number; opportunity_metric: string; feature_cutoff: string }[]; warning: string; methodology: string };
type FantasyBaseline = { scoring: string; games_available: number; average_stat_metric_coverage_percent: number | null; opportunity_usage: Record<string, { games_with_data: number; last_5_average: number | null; last_10_average: number | null; previous_5_average: number | null; recent_change: number | null; metric_unit: string }>; last_5: { games: number; average: number | null; median: number | null; minimum: number | null; maximum: number | null }; last_10: { games: number; average: number | null; median: number | null; minimum: number | null; maximum: number | null }; data_note: string };

const API_BASE = String((import.meta as any).env?.VITE_API_BASE_URL || '').replace(/\/$/, '');
const LEAGUES: League[] = [
  {sport:'football',code:'nfl',label:'NFL',group:'American football'},
  {sport:'football',code:'college-football',label:'NCAA football',group:'American football'},
  {sport:'football',code:'cfl',label:'Canadian Football League',group:'American football'},
  {sport:'basketball',code:'mens-college-basketball',label:'NCAA men',group:'Basketball'},
  {sport:'basketball',code:'womens-college-basketball',label:'NCAA women',group:'Basketball'},
  {sport:'basketball',code:'nba',label:'NBA',group:'Basketball'},
  {sport:'basketball',code:'wnba',label:'WNBA',group:'Basketball'},
  {sport:'basketball',code:'euroleague',label:'EuroLeague',group:'Basketball'},
  {sport:'basketball',code:'acb',label:'Spain ACB',group:'Basketball'},
  {sport:'basketball',code:'nbl',label:'Australia NBL',group:'Basketball'},
  {sport:'hockey',code:'nhl',label:'NHL',group:'Hockey'},
  {sport:'hockey',code:'ahl',label:'AHL',group:'Hockey'},
  {sport:'hockey',code:'pwhl',label:'PWHL',group:'Hockey'},
  {sport:'hockey',code:'mens-college-hockey',label:'NCAA men',group:'Hockey'},
  {sport:'baseball',code:'mlb',label:'MLB',group:'Baseball'},
  {sport:'baseball',code:'college-baseball',label:'NCAA baseball',group:'Baseball'},
  {sport:'baseball',code:'kbo',label:'Korea KBO',group:'Baseball'},
  {sport:'soccer',code:'all',label:'All ESPN-covered soccer',group:'International soccer'},
  {sport:'soccer',code:'eng.1',label:'England Premier League',group:'International soccer'},
  {sport:'soccer',code:'eng.2',label:'England Championship',group:'International soccer'},
  {sport:'soccer',code:'eng.3',label:'England League One',group:'International soccer'},
  {sport:'soccer',code:'eng.4',label:'England League Two',group:'International soccer'},
  {sport:'soccer',code:'esp.1',label:'Spain La Liga',group:'International soccer'},
  {sport:'soccer',code:'esp.2',label:'Spain Segunda',group:'International soccer'},
  {sport:'soccer',code:'ger.1',label:'Germany Bundesliga',group:'International soccer'},
  {sport:'soccer',code:'ger.2',label:'Germany 2. Bundesliga',group:'International soccer'},
  {sport:'soccer',code:'ita.1',label:'Italy Serie A',group:'International soccer'},
  {sport:'soccer',code:'ita.2',label:'Italy Serie B',group:'International soccer'},
  {sport:'soccer',code:'fra.1',label:'France Ligue 1',group:'International soccer'},
  {sport:'soccer',code:'fra.2',label:'France Ligue 2',group:'International soccer'},
  {sport:'soccer',code:'ned.1',label:'Netherlands Eredivisie',group:'International soccer'},
  {sport:'soccer',code:'ned.2',label:'Netherlands Eerste Divisie',group:'International soccer'},
  {sport:'soccer',code:'sco.1',label:'Scotland Premiership',group:'International soccer'},
  {sport:'soccer',code:'sco.2',label:'Scotland Championship',group:'International soccer'},
  {sport:'soccer',code:'por.1',label:'Portugal Primeira Liga',group:'International soccer'},
  {sport:'soccer',code:'bra.1',label:'Brazil Serie A',group:'International soccer'},
  {sport:'soccer',code:'arg.1',label:'Argentina Primera',group:'International soccer'},
  {sport:'soccer',code:'mex.1',label:'Mexico Liga MX',group:'International soccer'},
  {sport:'soccer',code:'usa.1',label:'MLS',group:'International soccer'},
  {sport:'soccer',code:'usa.nwsl',label:'NWSL',group:'International soccer'},
  {sport:'soccer',code:'uefa.champions',label:'UEFA Champions League',group:'International soccer'},
  {sport:'soccer',code:'uefa.europa',label:'UEFA Europa League',group:'International soccer'},
  {sport:'soccer',code:'uefa.europa.conf',label:'UEFA Conference League',group:'International soccer'},
  {sport:'soccer',code:'uefa.wchampions',label:'Women Champions League',group:'International soccer'},
  {sport:'soccer',code:'conmebol.libertadores',label:'Copa Libertadores',group:'International soccer'},
  {sport:'soccer',code:'fifa.world',label:'FIFA World Cup',group:'International soccer'},
  {sport:'soccer',code:'ned.3',label:'Netherlands Tweede Divisie',group:'International soccer'},
  {sport:'soccer',code:'sco.3',label:'Scotland League One',group:'International soccer'},
  {sport:'soccer',code:'sco.4',label:'Scotland League Two',group:'International soccer'},
  {sport:'soccer',code:'bel.1',label:'Belgium Pro League',group:'International soccer'},
  {sport:'soccer',code:'aut.1',label:'Austria Bundesliga',group:'International soccer'},
  {sport:'soccer',code:'gre.1',label:'Greece Super League',group:'International soccer'},
  {sport:'soccer',code:'tur.1',label:'Turkey Super Lig',group:'International soccer'},
  {sport:'soccer',code:'den.1',label:'Denmark Superliga',group:'International soccer'},
  {sport:'soccer',code:'nor.1',label:'Norway Eliteserien',group:'International soccer'},
  {sport:'soccer',code:'swe.1',label:'Sweden Allsvenskan',group:'International soccer'},
  {sport:'soccer',code:'cyp.1',label:'Cyprus First Division',group:'International soccer'},
  {sport:'soccer',code:'irl.1',label:'Ireland Premier Division',group:'International soccer'},
  {sport:'soccer',code:'rus.1',label:'Russia Premier League',group:'International soccer'},
  {sport:'soccer',code:'ksa.1',label:'Saudi Pro League',group:'International soccer'},
  {sport:'soccer',code:'jpn.1',label:'Japan J.League',group:'International soccer'},
  {sport:'soccer',code:'chn.1',label:'China Super League',group:'International soccer'},
  {sport:'soccer',code:'ind.1',label:'India Super League',group:'International soccer'},
  {sport:'soccer',code:'tha.1',label:'Thailand League 1',group:'International soccer'},
  {sport:'soccer',code:'mys.1',label:'Malaysia Super League',group:'International soccer'},
  {sport:'soccer',code:'idn.1',label:'Indonesia Super League',group:'International soccer'},
  {sport:'soccer',code:'sgp.1',label:'Singapore Premier League',group:'International soccer'},
  {sport:'soccer',code:'aus.1',label:'Australia A-League Men',group:'International soccer'},
  {sport:'soccer',code:'eng.w.1',label:'England Women Super League',group:'International soccer'},
  {sport:'soccer',code:'esp.w.1',label:'Spain Liga F',group:'International soccer'},
  {sport:'soccer',code:'fra.w.1',label:'France Premiere Ligue',group:'International soccer'},
  {sport:'soccer',code:'ned.w.1',label:'Netherlands Women Eredivisie',group:'International soccer'},
  {sport:'soccer',code:'caf.champions',label:'CAF Champions League',group:'International soccer'},
  {sport:'soccer',code:'caf.confed',label:'CAF Confederation Cup',group:'International soccer'},
  {sport:'soccer',code:'rsa.1',label:'South Africa Premiership',group:'International soccer'},
  {sport:'soccer',code:'nga.1',label:'Nigeria Professional League',group:'International soccer'},
  {sport:'soccer',code:'gha.1',label:'Ghana Premier League',group:'International soccer'},
  {sport:'soccer',code:'afc.champions',label:'AFC Champions League Elite',group:'International soccer'},
];

function impliedProbability(odds: number): number {
  return odds > 0 ? 100 / (odds + 100) : Math.abs(odds) / (Math.abs(odds) + 100);
}
function compareQuotes(quotes: Quote[]): QuoteComparison[] {
  const grouped = new Map<string, Quote[]>();
  for (const quote of quotes) {
    const line = quote.market_type === 'spread' && quote.line_value != null ? Math.abs(quote.line_value) : quote.line_value;
    const key = [quote.market_type, quote.market_name, line ?? ''].join('|');
    grouped.set(key, [...(grouped.get(key) || []), quote]);
  }
  return [...grouped.entries()].map(([key, rows]) => {
    const selections = new Map<string, Quote[]>();
    rows.forEach(row => selections.set(row.selection, [...(selections.get(row.selection) || []), row]));
    const best = [...selections.entries()].map(([selection, offers]) => {
      const chosen = offers.reduce((a, b) => impliedProbability(a.odds_american) < impliedProbability(b.odds_american) ? a : b);
      return {selection, bookmaker: chosen.bookmaker, odds: chosen.odds_american, line: chosen.line_value};
    });
    const books = new Map<string, Quote[]>();
    rows.forEach(row => books.set(row.bookmaker, [...(books.get(row.bookmaker) || []), row]));
    const noVig = [...books.entries()].flatMap(([bookmaker, offers]) => {
      const unique = new Map<string, Quote>();
      offers.forEach(offer => unique.set(offer.selection, offer));
      const outcomes = [...unique.values()];
      if (outcomes.length < 2) return [];
      const raw = outcomes.map(row => impliedProbability(row.odds_american));
      const total = raw.reduce((sum, value) => sum + value, 0);
      return [{bookmaker, selections: outcomes.map((row, index) => ({
        selection: row.selection, probability: raw[index] / total * 100,
      })), overround: (total - 1) * 100}];
    });
    return {key, market: rows[0].market_name, line: rows[0].line_value, best, noVig};
  });
}

function availablePropMetrics(player: PlayerProfile): string[] {
  const workloadOnly = new Set([
    'snap_pct', 'defense_snap_pct', 'special_teams_snap_pct',
    'offense_snaps', 'defense_snaps', 'special_teams_snaps',
  ]);
  return [...new Set(player.game_logs.flatMap(game => game.metrics.map(metric => metric.metric))
    .filter(metric => !metric.endsWith('_made') && !metric.endsWith('_attempts') && !workloadOnly.has(metric)))].sort();
}
function selectedPropMetric(player: PlayerProfile, preferred: string): string {
  const available = availablePropMetrics(player);
  return available.includes(preferred) ? preferred : available[0] || '';
}

function localDate() {
  const d = new Date();
  return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'), String(d.getDate()).padStart(2, '0')].join('-');
}
function extractGames(payload: any): Game[] {
  const events = Array.isArray(payload?.data?.events) ? payload.data.events : [];
  return events.map((event: any) => {
    const competition = event.competitions?.[0] || {};
    const competitors = Array.isArray(competition.competitors) ? competition.competitors : [];
    const home = competitors.find((team: any) => team.homeAway === 'home') || {};
    const away = competitors.find((team: any) => team.homeAway === 'away') || {};
    const teamInfo = (entry: any) => ({
      name: entry.team?.displayName || entry.team?.name || entry.displayName || 'Unknown',
      abbreviation: entry.team?.abbreviation || entry.abbreviation || '',
      score: entry.score,
    });
    return { id: String(event.id || ''), name: event.name || event.shortName || 'Scheduled game',
      date: event.date, home: teamInfo(home), away: teamInfo(away),
      status: competition.status?.type?.shortDetail || event.status?.type?.shortDetail || event.status?.type?.description || 'Scheduled' };
  }).filter((game: Game) => game.id && (game.home.name !== 'Unknown' || game.away.name !== 'Unknown'));
}

function extractSportApiGames(payload: any): Game[] {
  const events = Array.isArray(payload?.data?.data) ? payload.data.data : [];
  return events.map((event: any) => {
    const teamInfo = (entry: any) => ({
      name: entry?.name || 'Unknown',
      abbreviation: entry?.abbreviation || '',
      score: entry?.score == null ? undefined : String(entry.score),
    });
    const home = teamInfo(event.home || event.home_team);
    const away = teamInfo(event.away || event.away_team);
    return {
      id: String(event.id || ''),
      name: event.name || away.name + ' at ' + home.name,
      date: event.start || event.kickoff || event.date,
      home, away, status: String(event.status || event.state || 'Scheduled'),
    };
  }).filter((game: Game) => game.id && (game.home.name !== 'Unknown' || game.away.name !== 'Unknown'));
}

export default function SportsDataCenter() {
  const [source, setSource] = useState<DataSource>('espn');
  const [sportApiSport, setSportApiSport] = useState<'soccer'|'basketball'|'hockey'>('soccer');
  const [sportApiLeague, setSportApiLeague] = useState('');
  const [leagueKey, setLeagueKey] = useState('football:nfl');
  const league = useMemo(() => LEAGUES.find(item => `${item.sport}:${item.code}` === leagueKey) || LEAGUES[0], [leagueKey]);
  const [date, setDate] = useState(localDate);
  const [games, setGames] = useState<Game[]>([]);
  const [quotes, setQuotes] = useState<Record<string, Quote[]>>({});
  const [movements, setMovements] = useState<Record<string, OddsMovement[]>>({});
  const [oddsQuality, setOddsQuality] = useState<OddsQualityRow[] | null>(null);
  const [oddsQualityLoading, setOddsQualityLoading] = useState(false);
  const [oddsQualityError, setOddsQualityError] = useState('');
  const [movementLoading, setMovementLoading] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingOdds, setLoadingOdds] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [quality, setQuality] = useState<QualityRow[] | null>(null);
  const [qualityLoading, setQualityLoading] = useState(false);
  const [qualityError, setQualityError] = useState('');
  const [qualityCheckedAt, setQualityCheckedAt] = useState('');
  const [playerQuery, setPlayerQuery] = useState('');
  const [playerSport, setPlayerSport] = useState('all');
  const [players, setPlayers] = useState<PlayerProfile[] | null>(null);
  const [playerLoading, setPlayerLoading] = useState(false);
  const [playerError, setPlayerError] = useState('');
  const [propMetric, setPropMetric] = useState('points');
  const [propLine, setPropLine] = useState('20.5');
  const [propOpponentTeamId, setPropOpponentTeamId] = useState('');
  const [propBaselines, setPropBaselines] = useState<Record<string, PropBaseline>>({});
  const [propLoading, setPropLoading] = useState<string | null>(null);
  const [propError, setPropError] = useState('');
  const [nflBacktests, setNflBacktests] = useState<Record<string, NflOpportunityBacktest>>({});
  const [nflBacktestLoading, setNflBacktestLoading] = useState<string | null>(null);
  const [nflBacktestError, setNflBacktestError] = useState('');
  const [fantasyBaselines, setFantasyBaselines] = useState<Record<string, FantasyBaseline>>({});
  const [fantasyScoring, setFantasyScoring] = useState('ppr');
  const [fantasyLoading, setFantasyLoading] = useState<string | null>(null);
  const [fantasyError, setFantasyError] = useState('');
  const [nflSlate, setNflSlate] = useState<NflSlate | null>(null);
  const [nflSlateLoading, setNflSlateLoading] = useState(false);
  const [nflSlateError, setNflSlateError] = useState('');
  const [nflProjectionMetric, setNflProjectionMetric] = useState('receiving_yards');
  const [nflProjectionPosition, setNflProjectionPosition] = useState('all');
  const [nflProjectionBoard, setNflProjectionBoard] = useState<NflProjectionBoard | null>(null);
  const [nflProjectionLoading, setNflProjectionLoading] = useState(false);
  const [nflProjectionError, setNflProjectionError] = useState('');
  const [nflTouchdownBoard, setNflTouchdownBoard] = useState<NflTouchdownBoard | null>(null);
  const [nflTouchdownLoading, setNflTouchdownLoading] = useState(false);
  const [nflTouchdownError, setNflTouchdownError] = useState('');
  const [nflRedZoneSignal, setNflRedZoneSignal] = useState<NflRedZoneTdSignal | null>(null);
  const [nflRedZoneSignalLoading, setNflRedZoneSignalLoading] = useState(false);
  const [nflRedZoneSignalError, setNflRedZoneSignalError] = useState('');
  const [playerReadiness, setPlayerReadiness] = useState<PlayerReadiness | null>(null);
  const [playerReadinessLoading, setPlayerReadinessLoading] = useState(false);
  const [playerReadinessError, setPlayerReadinessError] = useState('');


  async function searchPlayers() {
    if (!API_BASE) { setPlayerError('The backend must be hosted before player search can run.'); return; }
    if (playerQuery.trim().length < 2) { setPlayerError('Enter at least two letters of a player name.'); return; }
    setPlayerLoading(true); setPlayerError('');
    try {
      const params = new URLSearchParams({q: playerQuery.trim()});
      if (playerSport !== 'all') params.set('sport', playerSport);
      const response = await fetch(API_BASE + '/api/data/players?' + params.toString());
      if (!response.ok) throw new Error('Player search failed (' + response.status + ').');
      const payload = await response.json();
      setPlayers(Array.isArray(payload.players) ? payload.players : []);
    } catch (err) { setPlayerError(err instanceof Error ? err.message : 'Could not search player data.'); }
    finally { setPlayerLoading(false); }
  }

  async function loadPropBaseline(player: PlayerProfile, metric: string) {
    if (!API_BASE) { setPropError('The backend must be hosted before prop baselines can run.'); return; }
    const line = Number(propLine);
    if (!Number.isFinite(line) || !propLine.trim()) { setPropError('Enter a valid prop line.'); return; }
    const opponentId = player.sport === 'nfl' ? propOpponentTeamId.trim().toUpperCase() : '';
    const key = player.sport + ':' + player.player_id + ':' + metric + ':' + opponentId;
    setPropLoading(key); setPropError('');
    try {
      const params = new URLSearchParams({sport: player.sport, metric, line: String(line)});
      if (opponentId) params.set('opponent_team_id', opponentId);
      const response = await fetch(API_BASE + '/api/data/players/' + encodeURIComponent(player.player_id) + '/prop-baseline?' + params.toString());
      if (!response.ok) throw new Error('Prop baseline request failed (' + response.status + ').');
      const data = await response.json();
      setPropBaselines(previous => ({...previous, [key]: data}));
    } catch (err) { setPropError(err instanceof Error ? err.message : 'Could not calculate prop baseline.'); }
    finally { setPropLoading(null); }
  }


  async function loadNflOpportunityBacktest(player: PlayerProfile, metric: string) {
    if (player.sport !== 'nfl') return;
    if (!API_BASE) { setNflBacktestError('The backend must be hosted before NFL validation can run.'); return; }
    const key = player.player_id + ':' + metric;
    setNflBacktestLoading(key); setNflBacktestError('');
    try {
      const params = new URLSearchParams({player_id: player.player_id, metric});
      const response = await fetch(API_BASE + '/api/backtest/nfl-opportunity-scenarios?' + params.toString());
      if (!response.ok) throw new Error('NFL walk-forward validation failed (' + response.status + ').');
      const data = await response.json();
      setNflBacktests(previous => ({...previous, [key]: data}));
    } catch (err) { setNflBacktestError(err instanceof Error ? err.message : 'Could not run NFL validation.'); }
    finally { setNflBacktestLoading(null); }
  }

  async function loadFantasyBaseline(player: PlayerProfile) {
    if (player.sport !== 'nfl') return;
    if (!API_BASE) { setFantasyError('The backend must be hosted before fantasy scoring can run.'); return; }
    const key = player.player_id + ':' + fantasyScoring;
    setFantasyLoading(key); setFantasyError('');
    try {
      const response = await fetch(API_BASE + '/api/data/players/' + encodeURIComponent(player.player_id) + '/fantasy-baseline?scoring=' + encodeURIComponent(fantasyScoring));
      if (!response.ok) throw new Error('Fantasy baseline request failed (' + response.status + ').');
      const data = await response.json();
      setFantasyBaselines(previous => ({...previous, [key]: data}));
    } catch (err) { setFantasyError(err instanceof Error ? err.message : 'Could not calculate fantasy baseline.'); }
    finally { setFantasyLoading(null); }
  }

  async function loadDataQuality() {
    if (!API_BASE) { setQualityError('The backend must be hosted before data-health checks can run.'); return; }
    setQualityLoading(true); setQualityError('');
    try {
      const response = await fetch(API_BASE + '/api/data/quality');
      if (!response.ok) throw new Error('Data-health request failed (' + response.status + ').');
      const payload = await response.json();
      setQuality(Array.isArray(payload.summary) ? payload.summary : Array.isArray(payload.groups) ? payload.groups : []);
      setQualityCheckedAt(payload.checked_at || new Date().toISOString());
    } catch (err) { setQualityError(err instanceof Error ? err.message : 'Could not load data health.'); }
    finally { setQualityLoading(false); }
  }

  async function loadOddsQuality() {
    if (!API_BASE) { setOddsQualityError('The backend must be hosted before odds-health checks can run.'); return; }
    setOddsQualityLoading(true); setOddsQualityError('');
    try {
      const response = await fetch(API_BASE + '/api/odds/quality?sport=nfl&freshness_seconds=900');
      if (!response.ok) throw new Error('Odds-health request failed (' + response.status + ').');
      const payload = await response.json();
      setOddsQuality(Array.isArray(payload.groups) ? payload.groups : []);
    } catch (err) { setOddsQualityError(err instanceof Error ? err.message : 'Could not load odds health.'); }
    finally { setOddsQualityLoading(false); }
  }

  async function loadNflSlate() {
    if (!API_BASE) { setNflSlateError('The backend must be hosted before the NFL slate can load.'); return; }
    setNflSlateLoading(true); setNflSlateError('');
    try {
      const response = await fetch(API_BASE + '/api/analysis/nfl-slate?date=' + encodeURIComponent(date));
      if (!response.ok) throw new Error('NFL slate request failed (' + response.status + ').');
      const payload = await response.json();
      setNflSlate({ ...payload, events: Array.isArray(payload.events) ? payload.events : [] });
    } catch (err) { setNflSlateError(err instanceof Error ? err.message : 'Could not load the NFL slate.'); }
    finally { setNflSlateLoading(false); }
  }

  async function loadPlayerReadiness() {
    if (!API_BASE) { setPlayerReadinessError('The backend must be hosted before cross-sport coverage can load.'); return; }
    setPlayerReadinessLoading(true); setPlayerReadinessError('');
    try {
      const response = await fetch(API_BASE + '/api/analysis/player-model-readiness');
      if (!response.ok) throw new Error('Cross-sport coverage failed (' + response.status + ').');
      const payload = await response.json();
      setPlayerReadiness(payload);
    } catch (err) { setPlayerReadinessError(err instanceof Error ? err.message : 'Could not load cross-sport coverage.'); }
    finally { setPlayerReadinessLoading(false); }
  }

  async function loadNflPlayerProjections() {
    if (!API_BASE) { setNflProjectionError('The backend must be hosted before player projections can load.'); return; }
    setNflProjectionLoading(true); setNflProjectionError('');
    try {
      const params = new URLSearchParams({metric: nflProjectionMetric, limit: '100'});
      const response = await fetch(API_BASE + '/api/analysis/nfl-player-projections?' + params.toString());
      if (!response.ok) throw new Error('NFL player projections failed (' + response.status + ').');
      const payload = await response.json();
      setNflProjectionBoard({ ...payload, players: Array.isArray(payload.players) ? payload.players : [] });
    } catch (err) { setNflProjectionError(err instanceof Error ? err.message : 'Could not load NFL player projections.'); }
    finally { setNflProjectionLoading(false); }
  }

  async function loadNflTouchdownResearch() {
    if (!API_BASE) { setNflTouchdownError('The backend must be hosted before touchdown research can load.'); return; }
    setNflTouchdownLoading(true); setNflTouchdownError('');
    try {
      const response = await fetch(API_BASE + '/api/analysis/nfl-touchdown-research?limit=100');
      if (!response.ok) throw new Error('NFL touchdown research failed (' + response.status + ').');
      const payload = await response.json();
      setNflTouchdownBoard({ ...payload, players: Array.isArray(payload.players) ? payload.players : [] });
    } catch (err) { setNflTouchdownError(err instanceof Error ? err.message : 'Could not load touchdown research.'); }
    finally { setNflTouchdownLoading(false); }
  }


  async function loadNflRedZoneTdSignal() {
    if (!API_BASE) { setNflRedZoneSignalError('Backend hosting is required for this check.'); return; }
    setNflRedZoneSignalLoading(true); setNflRedZoneSignalError('');
    try {
      const response = await fetch(API_BASE + '/api/backtest/nfl-red-zone-td-signal?prior_games=5&opportunity_threshold=1');
      if (!response.ok) throw new Error('NFL red-zone validation failed (' + response.status + ').');
      setNflRedZoneSignal(await response.json());
    } catch (err) { setNflRedZoneSignalError(err instanceof Error ? err.message : 'Could not load red-zone validation.'); }
    finally { setNflRedZoneSignalLoading(false); }
  }

  async function loadScoreboard() {
    if (!API_BASE) { setError('The sports-data backend has not been connected yet. It needs hosting and its address added to the app.'); return; }
    setLoading(true); setError(''); setMessage(''); setQuotes({});
    try {
      const url = source === 'espn'
        ? API_BASE + '/api/data/espn/' + league.sport + '/' + league.code + '/scoreboard?date=' + encodeURIComponent(date)
        : API_BASE + '/api/data/sportapi/' + sportApiSport + '/scoreboard?date=' + encodeURIComponent(date) + '&tz=America%2FChicago' + (sportApiLeague.trim() ? '&league=' + encodeURIComponent(sportApiLeague.trim()) : '');
      const response = await fetch(url);
      if (!response.ok) throw new Error(`Scoreboard request failed (${response.status}). Provider coverage or API-key setup may be the issue.`);
      const payload = await response.json();
      const found = source === 'espn' ? extractGames(payload) : extractSportApiGames(payload);
      setGames(found);
      setMessage(found.length ? `Loaded ${found.length} games from ${source === 'espn' ? league.label : 'SportAPI ' + sportApiSport}.` : 'No games returned for this source and date.');
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not load the scoreboard.'); }
    finally { setLoading(false); }
  }

  async function loadOdds(game: Game) {
    if (!API_BASE) return;
    if (source === 'sportapi') { setMessage('SportAPI provides scores and statistics, not bookmaker odds. Use ESPN where odds are available.'); return; }
    setLoadingOdds(game.id); setError('');
    try {
      const params = new URLSearchParams({home_team: game.home.abbreviation || game.home.name, away_team: game.away.abbreviation || game.away.name});
      if (game.date) params.set('event_start_at', game.date);
      const response = await fetch(`${API_BASE}/api/data/espn/${league.sport}/${league.code}/odds/${game.id}?${params.toString()}`);
      if (!response.ok) throw new Error(`Odds request failed (${response.status}). The provider may not publish lines for this competition.`);
      const payload = await response.json();
      const found = Array.isArray(payload.normalized_quotes) ? payload.normalized_quotes : [];
      setQuotes(old => ({...old, [game.id]: found}));
      if (!found.length) setMessage('No usable odds were returned for this event. Edgewise will not invent a line.');
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not load odds for this game.'); }
    finally { setLoadingOdds(null); }
  }

  async function loadMovement(game: Game) {
    if (!API_BASE) return;
    setMovementLoading(game.id); setError('');
    try {
      const eventKey = `espn:${league.sport}:${league.code}:${game.id}`;
      const params = new URLSearchParams({sport: league.code, event_key: eventKey});
      const response = await fetch(`${API_BASE}/api/odds/movement?${params.toString()}`);
      if (!response.ok) throw new Error(`Line movement request failed (${response.status}).`);
      const payload = await response.json();
      const found = Array.isArray(payload.movements) ? payload.movements : [];
      setMovements(old => ({...old, [game.id]: found}));
      if (!found.length) setMessage('No tracked price changes yet. Edgewise only shows movement captured after historical quote tracking was enabled.');
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not load line movement.'); }
    finally { setMovementLoading(null); }
  }

  const groups = [...new Set(LEAGUES.map(item => item.group))];
  return <section className="panel sports-data">
    <div className="panelhead"><h2>Sports data center</h2><span className="data-source-label">{source === 'espn' ? 'ESPN public feed' : 'SportAPI global feed'}</span></div>
    <p className="muted">Explore US and international leagues, then check whatever odds the data source actually publishes. Coverage and prices vary by competition.</p>
    <div className="panel nfl-slate-panel">
      <div className="panelhead"><div><h3>NFL daily slate</h3><p className="muted smallnote">Schedule, venue and verified stored-odds coverage. This view does not invent lines or generate picks.</p></div>
        <button type="button" onClick={loadNflSlate} disabled={nflSlateLoading}>{nflSlateLoading ? 'Loading…' : 'Load NFL slate'}</button>
      </div>
      <div className="inline-controls">
        <label className="field-label">Slate date <input type="date" value={date} onChange={event => setDate(event.target.value)} /></label>
      </div>
      {nflSlateError && <p className="error">{nflSlateError}</p>}
      {nflSlate && <div className="nfl-slate-results">
        <p className="muted smallnote">{nflSlate.event_count} games · {nflSlate.events_with_any_stored_odds} with stored odds · Checked {nflSlate.checked_at ? new Date(nflSlate.checked_at).toLocaleString() : 'time unavailable'}</p>
        {nflSlate.events.length ? <div className="tablewrap"><table><thead><tr><th>Matchup</th><th>Kickoff</th><th>Venue</th><th>Moneyline</th><th>Spread</th><th>Total</th><th>Status</th></tr></thead><tbody>
          {nflSlate.events.map(event => <tr key={event.event_id}>
            <td><strong>{event.away_team.name || 'Away team'}</strong>{event.away_team.score !== null ? ' ' + event.away_team.score : ''}<br /><strong>{event.home_team.name || 'Home team'}</strong>{event.home_team.score !== null ? ' ' + event.home_team.score : ''}</td>
            <td>{event.event_start_at ? new Date(event.event_start_at).toLocaleString() : 'TBD'}</td>
            <td>{event.venue || 'Not listed'}</td>
            <td>{event.odds_coverage.has_moneyline ? 'Stored' : '—'}</td>
            <td>{event.odds_coverage.has_spread ? 'Stored' : '—'}</td>
            <td>{event.odds_coverage.has_total ? 'Stored' : '—'}</td>
            <td>{event.status}</td>
          </tr>)}
        </tbody></table></div> : <p className="muted smallnote">No NFL games were returned for this date.</p>}
        <p className="muted smallnote">{nflSlate.warning}</p>
      </div>}
    </div>
    <div className="panel player-readiness-panel">
      <div className="panelhead"><div><h3>Multi-sport player data readiness</h3><p className="muted smallnote">See which leagues and player statistics have actually been collected before building models.</p></div>
        <button type="button" onClick={loadPlayerReadiness} disabled={playerReadinessLoading}>{playerReadinessLoading ? 'Checking coverage…' : 'Check all sports'}</button>
      </div>
      {playerReadinessError && <p className="error">{playerReadinessError}</p>}
      {playerReadiness && <>
        <div className="tablewrap"><table><thead><tr><th>Sport</th><th>Leagues</th><th>Player stat types</th><th>Observations</th></tr></thead><tbody>
          {playerReadiness.sports_with_numeric_player_data.map(item => <tr key={item.sport}><td><strong>{item.sport.toUpperCase()}</strong></td><td>{item.leagues_with_player_data}</td><td>{item.distinct_metrics.join(', ')}</td><td>{item.observation_rows.toLocaleString()}</td></tr>)}
        </tbody></table></div>
        <p className="muted smallnote">No numeric player observations currently stored: {playerReadiness.sports_not_yet_observed.length ? playerReadiness.sports_not_yet_observed.join(', ') : 'none of the tracked sports'}.</p>
        <details><summary>Detailed source coverage</summary><div className="tablewrap"><table><thead><tr><th>Sport / league</th><th>Metric</th><th>Source</th><th>Players (game / all)</th><th>Games (game / all)</th><th>Rows (game / all)</th><th>Latest game</th></tr></thead><tbody>
          {playerReadiness.coverage.map((item, index) => <tr key={item.sport + item.league + item.metric + item.source + index}><td>{item.sport.toUpperCase()} / {item.league}</td><td>{item.metric}</td><td>{item.source}</td><td>{item.game_level_player_count} / {item.player_count}</td><td>{item.game_level_event_count} / {item.event_count}</td><td>{item.game_level_observation_count} / {item.observation_count}</td><td>{item.latest_game_at ? new Date(item.latest_game_at).toLocaleDateString() : 'No game-level rows'}</td></tr>)}
        </tbody></table></div></details>
        <p className="muted smallnote">{playerReadiness.model_readiness_note}</p>
      </>}
    </div>
    <div className="panel nfl-projection-panel">
      <div className="panelhead"><div><h3>NFL player yardage board</h3><p className="muted smallnote">Opportunity-based research rankings from stored game logs. No touchdown probabilities or betting picks are generated.</p></div>
        <button type="button" onClick={loadNflPlayerProjections} disabled={nflProjectionLoading}>{nflProjectionLoading ? 'Building board…' : 'Load player board'}</button>
      </div>
      <div className="inline-controls">
        <label className="field-label">Projection market <select value={nflProjectionMetric} onChange={event => setNflProjectionMetric(event.target.value)}><option value="receiving_yards">Receiving yards (WR / TE)</option><option value="rushing_yards">Rushing yards (RB)</option><option value="passing_yards">Passing yards (QB)</option></select></label>
        <label className="field-label">Position <select value={nflProjectionPosition} onChange={event => setNflProjectionPosition(event.target.value)}><option value="all">All positions</option><option value="WR">WR</option><option value="TE">TE</option><option value="RB">RB</option><option value="QB">QB</option></select></label>
      </div>
      {nflProjectionError && <p className="error">{nflProjectionError}</p>}
      {nflProjectionBoard && <div className="nfl-projection-results">
        <p className="muted smallnote">{nflProjectionBoard.eligible_players_before_limit} eligible players · {nflProjectionBoard.excluded_insufficient_production} excluded for fewer than 8 production games · {nflProjectionBoard.excluded_insufficient_usage} excluded for insufficient usage data.</p>
        {(() => {
          const visible = nflProjectionBoard.players.filter(player => nflProjectionPosition === 'all' || player.position === nflProjectionPosition);
          return visible.length ? <div className="tablewrap"><table><thead><tr><th>Rank</th><th>Player</th><th>Position</th><th>Yard estimate</th><th>Recent usage / game</th><th>Usage trend vs prior 5</th><th>Efficiency CV</th><th>Games</th><th>Usage sample</th></tr></thead><tbody>
            {visible.map(player => <tr key={player.player_id}><td>{player.rank}</td><td><strong>{player.player_name}</strong></td><td>{player.position || '—'}</td><td>{player.estimated_value.toFixed(1)}</td><td>{player.recent_opportunities_per_game.toFixed(1)} {player.opportunity_metric}</td><td>{player.usage_change_pct_vs_previous_five === null ? '—' : (player.usage_change_pct_vs_previous_five > 0 ? '+' : '') + player.usage_change_pct_vs_previous_five.toFixed(1) + '%'}</td><td>{player.efficiency_cv_pct === null ? '—' : player.efficiency_cv_pct.toFixed(1) + '%'}</td><td>{player.production_games}</td><td>{player.paired_games}</td></tr>)}
          </tbody></table></div> : <p className="muted smallnote">No players match this position filter in the returned sample.</p>;
        })()}
        <p className="muted smallnote">{nflProjectionBoard.warning}</p>
      </div>}
    </div>
    <div className="panel nfl-touchdown-panel">
      <div className="panelhead"><div><h3>NFL touchdown history board</h3><p className="muted smallnote">Historical rushing + receiving TD production, not anytime-TD probabilities.</p></div>
        <button type="button" onClick={loadNflTouchdownResearch} disabled={nflTouchdownLoading}>{nflTouchdownLoading ? 'Loading TD history…' : 'Load touchdown board'}</button>
      </div>
      {nflTouchdownError && <p className="error">{nflTouchdownError}</p>}
      {nflTouchdownBoard && <>
        <p className="muted smallnote">{nflTouchdownBoard.eligible_players_before_limit} eligible players · minimum {nflTouchdownBoard.minimum_games} game-level stat games · {nflTouchdownBoard.excluded_insufficient_games} excluded for insufficient history.</p>
        {(['WR', 'RB', 'TE'] as const).map(position => {
          const leaders = nflTouchdownBoard.players.filter(player => player.position === position).sort((a, b) => a.position_rank - b.position_rank).slice(0, 3);
          return <section key={position} className="nfl-td-position">
            <h4>Top {position}s <span className="muted smallnote">({nflTouchdownBoard.position_counts[position] || 0} qualified)</span></h4>
            {leaders.length ? <div className="tablewrap"><table><thead><tr><th>Pos. rank</th><th>Player</th><th>Weighted TD / game</th><th>Receiving TDs</th><th>Rushing TDs</th><th>Scored in games (all)</th><th>Last 5 scoring rate</th><th>Last 10 scoring rate</th><th>Last 5 TDs</th><th>Red-zone targets / carries (season · L5)</th><th>Inside-5 targets / carries (season · L5)</th><th>PBP games</th></tr></thead><tbody>
              {leaders.map(player => <tr key={player.player_id}><td>{player.position_rank}</td><td><strong>{player.player_name}</strong></td><td>{player.recency_weighted_td_per_game.toFixed(2)}</td><td>{player.total_receiving_tds}</td><td>{player.total_rushing_tds}</td><td>{player.historical_td_scoring_rate_pct.toFixed(1)}%</td><td>{player.last_five_scoring_rate_pct.toFixed(1)}%</td><td>{player.last_ten_scoring_rate_pct.toFixed(1)}%</td><td>{player.last_five_tds.toFixed(1)} ({player.last_five_games_with_td}/5)</td><td>{player.opportunity_games_sampled ? `${player.season_red_zone_targets}/${player.season_red_zone_carries} · ${player.last_five_red_zone_targets}/${player.last_five_red_zone_carries}` : '—'}</td><td>{player.opportunity_games_sampled ? `${player.season_inside_5_targets}/${player.season_inside_5_carries} · ${player.last_five_inside_5_targets}/${player.last_five_inside_5_carries}` : '—'}</td><td>{player.opportunity_games_sampled || '—'}</td></tr>)}
            </tbody></table></div> : <p className="muted smallnote">No {position} players meet the minimum game-level TD history requirement.</p>}
          </section>;
        })}
        <p className="muted smallnote">{nflTouchdownBoard.warning}</p>
      </>}
    </div>

    <div className="panel nfl-red-zone-signal-panel">
      <div className="panelhead"><div><h3>NFL red-zone TD signal check</h3><p className="muted smallnote">Walk-forward comparison of prior five games of red-zone usage against the next game TD result.</p></div>
        <button type="button" onClick={loadNflRedZoneTdSignal} disabled={nflRedZoneSignalLoading}>{nflRedZoneSignalLoading ? 'Running check…' : 'Run red-zone check'}</button>
      </div>
      {nflRedZoneSignalError && <p className="error">{nflRedZoneSignalError}</p>}
      {nflRedZoneSignal && <>
        <p className="muted smallnote">{nflRedZoneSignal.players_evaluated} players · {nflRedZoneSignal.prediction_rows} next-game observations · threshold {nflRedZoneSignal.opportunity_threshold_per_game.toFixed(1)} prior opportunities/game</p>
        <div className="tablewrap"><table><thead><tr><th>Prior usage group</th><th>Next-game TD rate</th><th>Games with TD</th><th>Samples</th><th>Avg. prior opportunities/game</th></tr></thead><tbody>
          <tr><td>Higher usage</td><td>{nflRedZoneSignal.high_prior_usage.next_game_td_rate_pct === null ? '—' : nflRedZoneSignal.high_prior_usage.next_game_td_rate_pct.toFixed(1) + '%'}</td><td>{nflRedZoneSignal.high_prior_usage.games_with_td}</td><td>{nflRedZoneSignal.high_prior_usage.samples}</td><td>{nflRedZoneSignal.high_prior_usage.average_prior_red_zone_opportunities_per_game === null ? '—' : nflRedZoneSignal.high_prior_usage.average_prior_red_zone_opportunities_per_game.toFixed(2)}</td></tr>
          <tr><td>Lower usage</td><td>{nflRedZoneSignal.low_prior_usage.next_game_td_rate_pct === null ? '—' : nflRedZoneSignal.low_prior_usage.next_game_td_rate_pct.toFixed(1) + '%'}</td><td>{nflRedZoneSignal.low_prior_usage.games_with_td}</td><td>{nflRedZoneSignal.low_prior_usage.samples}</td><td>{nflRedZoneSignal.low_prior_usage.average_prior_red_zone_opportunities_per_game === null ? '—' : nflRedZoneSignal.low_prior_usage.average_prior_red_zone_opportunities_per_game.toFixed(2)}</td></tr>
        </tbody></table></div>
        <p className="muted smallnote">Higher-minus-lower TD-rate difference: {nflRedZoneSignal.high_minus_low_td_rate_percentage_points === null ? 'not available' : (nflRedZoneSignal.high_minus_low_td_rate_percentage_points > 0 ? '+' : '') + nflRedZoneSignal.high_minus_low_td_rate_percentage_points.toFixed(1) + ' percentage points'}.</p>
        <p className="muted smallnote">{nflRedZoneSignal.warning}</p>
      </>}
    </div>
    <div className="panel odds-health-panel">
      <div className="panelhead"><div><h3>NFL odds feed health</h3><p className="muted smallnote">Checks the newest stored quote per bookmaker and market. Fresh means updated within 15 minutes.</p></div>
        <button type="button" onClick={loadOddsQuality} disabled={oddsQualityLoading}>{oddsQualityLoading ? 'Checking…' : 'Check odds freshness'}</button>
      </div>
      {oddsQualityError && <p className="error">{oddsQualityError}</p>}
      {oddsQuality && (oddsQuality.length ? <div className="tablewrap"><table><thead><tr><th>Status</th><th>Book</th><th>Market</th><th>Events</th><th>Quotes</th><th>Newest quote age</th></tr></thead><tbody>
        {oddsQuality.map((row, index) => <tr key={row.bookmaker + row.market_type + index}>
          <td><span className={row.freshness === 'fresh' ? 'status-good' : 'status-warning'}>{row.freshness.toUpperCase()}</span></td>
          <td>{row.bookmaker}</td><td>{row.market_type}</td><td>{row.events_covered}</td><td>{row.quotes_stored}</td>
          <td>{row.newest_quote_age_seconds < 3600 ? Math.floor(row.newest_quote_age_seconds / 60) + ' min' : (row.newest_quote_age_seconds / 3600).toFixed(1) + ' hr'}</td>
        </tr>)}
      </tbody></table></div> : <p className="muted smallnote">No NFL bookmaker quotes are stored yet. This is a coverage warning, not evidence that a book has no available lines.</p>)}
    </div>
    <div className="sports-controls">
      <label>Data source<select value={source} onChange={e => {setSource(e.target.value as DataSource); setGames([]); setQuotes({});}}>
        <option value="espn">ESPN (available odds)</option><option value="sportapi">SportAPI (scores and stats)</option>
      </select></label>
      {source === 'espn' ? <label>League<select value={leagueKey} onChange={e => {setLeagueKey(e.target.value); setGames([]); setQuotes({});}}>
        {groups.map(group => <optgroup key={group} label={group}>{LEAGUES.filter(item => item.group === group).map(item => <option key={item.sport + ':' + item.code} value={item.sport + ':' + item.code}>{item.label}</option>)}</optgroup>)}
      </select></label> : <>
        <label>Sport<select value={sportApiSport} onChange={e => {setSportApiSport(e.target.value as 'soccer'|'basketball'|'hockey'); setGames([]);}}>
          <option value="soccer">International soccer</option><option value="hockey">International hockey</option><option value="basketball">International basketball</option>
        </select></label>
        <label>League slug (optional)<input value={sportApiLeague} onChange={e => setSportApiLeague(e.target.value)} placeholder="Blank = all available leagues"/></label>
      </>}
      <label>Game date<input type="date" value={date} onChange={e => setDate(e.target.value)}/></label>
      <button type="button" className="primary" disabled={loading} onClick={loadScoreboard}>{loading ? 'Loading…' : 'Load games'}</button>
    </div>
    {error && <p className="error">{error}</p>}
    {message && <p className="muted smallnote">{message}</p>}
    {!games.length && !error && <p className="data-empty">Choose a league and load its games. The live connection appears after the backend is hosted and connected.</p>}
    <div className="sports-games">
      {games.map(game => <article className="sports-game" key={game.id}>
        <div className="sports-game-top"><strong>{game.away.name} at {game.home.name}</strong><span className="status">{game.status}</span></div>
        <div className="sports-game-meta"><span>{game.date ? new Date(game.date).toLocaleString() : 'Start time unavailable'}</span><span>{game.away.score ?? '—'} : {game.home.score ?? '—'}</span></div>
        {source === 'espn' ? <button type="button" disabled={loadingOdds === game.id} onClick={() => loadOdds(game)}>{loadingOdds === game.id ? 'Loading odds…' : 'Load available odds'}</button> : <p className="muted smallnote">Scores and stats only — this provider has no bookmaker odds.</p>}
        {quotes[game.id] && <div className="sports-quotes">
          <button className="secondary" onClick={() => loadMovement(game)} disabled={movementLoading === game.id}>{movementLoading === game.id ? 'Loading tracked movement…' : 'View tracked line movement'}</button>
          {movements[game.id] && <div className="tablewrap"><table><thead><tr><th>Market / selection</th><th>Book</th><th>Open → current</th><th>Line</th><th>Captured</th></tr></thead><tbody>
            {movements[game.id].map((item,index) => <tr key={index}><td>{item.market_name} · {item.selection}</td><td>{item.bookmaker}</td><td>{item.opening_odds_american > 0 ? '+' : ''}{item.opening_odds_american} → {item.current_odds_american > 0 ? '+' : ''}{item.current_odds_american}</td><td>{item.opening_line_value ?? '—'} → {item.line_value ?? '—'}</td><td>{item.snapshots}</td></tr>)}
          </tbody></table>{!movements[game.id].length && <p className="muted smallnote">No retained movement for this event yet.</p>}</div>}

          {quotes[game.id].length ? <>
            <h4>Best available prices</h4>
            <div className="tablewrap"><table><thead><tr><th>Market</th><th>Selection</th><th>Line</th><th>Best odds</th><th>Book</th></tr></thead><tbody>
              {compareQuotes(quotes[game.id]).flatMap(group => group.best.map(item => <tr key={group.key + item.selection}><td>{group.market}</td><td>{item.selection}</td><td>{item.line ?? '—'}</td><td>{item.odds > 0 ? '+' : ''}{item.odds}</td><td>{item.bookmaker}</td></tr>))}
            </tbody></table></div>
            <h4>Book-by-book no-vig baseline</h4>
            <p className="muted smallnote">Calculated only when the same book offers at least two outcomes for the same market and line. These are market reference probabilities, not Edgewise predictions.</p>
            {compareQuotes(quotes[game.id]).map(group => <div className="quote-baseline" key={group.key}>
              <strong>{group.market}{group.line == null ? '' : ' · ' + group.line}</strong>
              {group.noVig.length ? group.noVig.map(book => <p key={book.bookmaker}><b>{book.bookmaker}</b> — {book.selections.map(item => item.selection + ' ' + item.probability.toFixed(1) + '%').join(' / ')} <span className="muted">· margin {book.overround.toFixed(1)}%</span></p>) : <p className="muted smallnote">Not enough matching outcomes from one bookmaker to remove the margin.</p>}
            </div>)}
            <details><summary>Show all returned quotes</summary>
              <div className="tablewrap"><table><thead><tr><th>Market</th><th>Selection</th><th>Line</th><th>Odds</th><th>Book</th></tr></thead><tbody>
                {quotes[game.id].map((quote, index) => <tr key={index}><td>{quote.market_name}</td><td>{quote.selection}</td><td>{quote.line_value ?? '—'}</td><td>{quote.odds_american > 0 ? '+' : ''}{quote.odds_american}</td><td>{quote.bookmaker}</td></tr>)}
              </tbody></table></div>
            </details>
          </> : <p className="muted smallnote">No usable American-odds lines returned for this game.</p>}
        </div>}
      </article>)}
    </div>
    <div className="panel player-explorer">
      <div className="panelhead"><div><h3>Player statistics explorer</h3><p className="muted smallnote">Search player stats already stored in Edgewise. Some feeds are season leaders or totals, not game-by-game projections; source and update time are shown.</p></div></div>
      <div className="sports-controls">
        <label>Player name<input value={playerQuery} onChange={e => setPlayerQuery(e.target.value)} onKeyDown={e => {if (e.key === 'Enter') searchPlayers();}} placeholder="Search player name"/></label>
        <label>Sport<select value={playerSport} onChange={e => setPlayerSport(e.target.value)}>
          <option value="all">All sports</option><option value="nfl">NFL</option><option value="ncaab">NCAA basketball</option><option value="nhl">NHL</option><option value="baseball">Baseball / MLB</option><option value="basketball">Other basketball</option><option value="hockey">Other hockey</option><option value="soccer">Soccer</option><option value="football">Other football</option>
        </select></label>
        <button type="button" className="primary" disabled={playerLoading} onClick={searchPlayers}>{playerLoading ? 'Searching…' : 'Search player stats'}</button>
      </div>
      {playerError && <p className="error">{playerError}</p>}
      {players && (players.length ? <div className="sports-games">{players.map(player => <article className="sports-game" key={player.sport + ':' + player.league + ':' + player.player_id}>
        <div className="sports-game-top"><strong>{player.player_name}</strong><span className="status">{player.sport.toUpperCase()} · {player.league || 'League unspecified'}</span></div>
        <p className="muted smallnote">{player.metric_count} metrics · Latest observation {player.newest_observation_at ? new Date(player.newest_observation_at).toLocaleString() : 'unknown'}</p>
        <div className="tablewrap"><table><thead><tr><th>Metric</th><th>Value</th><th>Source</th><th>Updated</th></tr></thead><tbody>
          {player.metrics.map(metric => <tr key={metric.metric}><td>{metric.metric.replaceAll('_', ' ')}</td><td>{metric.value_number ?? metric.value_text ?? '—'} {metric.unit}</td><td>{metric.source}</td><td>{new Date(metric.observed_at).toLocaleString()}</td></tr>)}
        </tbody></table></div>

        {player.sport === 'nfl' && player.game_count > 0 && <div className="player-prop-tool">
          <h4>Fantasy & DFS research</h4>
          <label>Fantasy scoring<select value={fantasyScoring} onChange={event => setFantasyScoring(event.target.value)}>
            <option value="standard">Standard</option><option value="half_ppr">Half PPR</option><option value="ppr">Full PPR</option>
          </select></label>
          <button type="button" disabled={fantasyLoading === player.player_id + ':' + fantasyScoring} onClick={() => loadFantasyBaseline(player)}>
            {fantasyLoading === player.player_id + ':' + fantasyScoring ? 'Calculating…' : 'Calculate fantasy history'}
          </button>
          {fantasyError && <p className="error">{fantasyError}</p>}
          {fantasyBaselines[player.player_id + ':' + fantasyScoring] && (() => {
            const fantasy = fantasyBaselines[player.player_id + ':' + fantasyScoring];
            return <>
              <div className="stats">
                <article><small>LAST 5 FANTASY AVG</small><strong>{fantasy.last_5.average ?? '—'}</strong><small>{fantasy.last_5.games} games</small></article>
                <article><small>LAST 10 FANTASY AVG</small><strong>{fantasy.last_10.average ?? '—'}</strong><small>{fantasy.last_10.games} games</small></article>
                <article><small>LAST 10 MEDIAN</small><strong>{fantasy.last_10.median ?? '—'}</strong><small>Fantasy points</small></article>
                <article><small>LAST 10 RANGE</small><strong>{fantasy.last_10.minimum ?? '—'}–{fantasy.last_10.maximum ?? '—'}</strong><small>Floor to ceiling observed</small></article>
                <article><small>STAT DATA COVERAGE</small><strong>{fantasy.average_stat_metric_coverage_percent == null ? '—' : fantasy.average_stat_metric_coverage_percent + '%'}</strong><small>Average metrics observed per game</small></article>
              </div>
              {Object.keys(fantasy.opportunity_usage || {}).length > 0 && <div className="tablewrap">
                <h4>Opportunity & workload (historical)</h4>
                <table><thead><tr><th>Metric</th><th>Last 5 avg</th><th>Last 10 avg</th><th>Change vs prior 5</th><th>Games</th></tr></thead><tbody>
                  {Object.entries(fantasy.opportunity_usage).map(([metric, usage]) => <tr key={metric}>
                    <td>{metric.replaceAll('_', ' ')}</td><td>{usage.last_5_average ?? '—'}{usage.metric_unit === 'percent' ? '%' : ''}</td>
                    <td>{usage.last_10_average ?? '—'}{usage.metric_unit === 'percent' ? '%' : ''}</td>
                    <td>{usage.recent_change == null ? '—' : (usage.recent_change > 0 ? '+' : '') + usage.recent_change}{usage.metric_unit === 'percent' ? ' pts' : ''}</td>
                    <td>{usage.games_with_data}</td>
                  </tr>)}
                </tbody></table>
                <p className="muted smallnote">Usage is descriptive historical volume, not a forecast. Metrics appear only when source data exists.</p>
              </div>}
              <p className="muted smallnote">{fantasy.data_note}</p>
            </>;
          })()}
        </div>}
        {player.game_count > 0 && <div className="player-prop-tool">
          <h4>Player prop research</h4>
          <div className="two">
            <label>Stat<select value={selectedPropMetric(player, propMetric)} onChange={event => setPropMetric(event.target.value)}>
              {availablePropMetrics(player).map(metric => <option key={metric} value={metric}>{metric.replaceAll('_', ' ')}</option>)}
            </select></label>
            <label>Sportsbook line<input type="number" step="0.5" value={propLine} onChange={event => setPropLine(event.target.value)}/></label>
          </div>
          {player.sport === 'nfl' && <label>Upcoming opponent team ID (optional)<input value={propOpponentTeamId} onChange={event => setPropOpponentTeamId(event.target.value.toUpperCase())} placeholder="e.g. GB, CHI, DET" maxLength={8}/></label>}
          <button type="button" disabled={propLoading === player.sport + ':' + player.player_id + ':' + selectedPropMetric(player, propMetric) + ':' + (player.sport === 'nfl' ? propOpponentTeamId.trim().toUpperCase() : '')} onClick={() => loadPropBaseline(player, selectedPropMetric(player, propMetric))}>
            {propLoading === player.sport + ':' + player.player_id + ':' + selectedPropMetric(player, propMetric) + ':' + (player.sport === 'nfl' ? propOpponentTeamId.trim().toUpperCase() : '') ? 'Calculating…' : 'Analyze recent games'}
          </button>
          {propError && <p className="error">{propError}</p>}
          {propBaselines[player.sport + ':' + player.player_id + ':' + selectedPropMetric(player, propMetric) + ':' + (player.sport === 'nfl' ? propOpponentTeamId.trim().toUpperCase() : '')] && (() => {
            const baseline = propBaselines[player.sport + ':' + player.player_id + ':' + selectedPropMetric(player, propMetric) + ':' + (player.sport === 'nfl' ? propOpponentTeamId.trim().toUpperCase() : '')];
            return <>
            {baseline.recency_weighted_baseline && <div className="stats">
              <article><small>RECENCY-WEIGHTED BASELINE</small><strong>{baseline.recency_weighted_baseline.estimated_value}</strong><small>{baseline.recency_weighted_baseline.games_sampled} games · research estimate, not forecast</small></article>
              <article><small>WEIGHTED OVER / UNDER / PUSH</small><strong>{baseline.recency_weighted_baseline.historical_weighted_over_rate_pct}% / {baseline.recency_weighted_baseline.historical_weighted_under_rate_pct}% / {baseline.recency_weighted_baseline.historical_weighted_push_rate_pct}%</strong><small>Weighted historical frequencies at line {baseline.line}</small></article>
              <article><small>WEIGHTED VOLATILITY</small><strong>{baseline.recency_weighted_baseline.weighted_standard_deviation}</strong><small>Weighted standard deviation</small></article>
              <article><small>BASELINE VS LINE</small><strong>{baseline.recency_weighted_baseline.line_gap > 0 ? '+' : ''}{baseline.recency_weighted_baseline.line_gap}</strong><small>Estimate minus sportsbook line · not an edge probability</small></article>
              <article><small>LINE DISTANCE</small><strong>{baseline.recency_weighted_baseline.line_distance_in_standard_deviations == null ? '—' : (baseline.recency_weighted_baseline.line_distance_in_standard_deviations > 0 ? '+' : '') + baseline.recency_weighted_baseline.line_distance_in_standard_deviations + ' SD'}</strong><small>Historical standard deviations from line</small></article>
              <article><small>ONE-SD HISTORICAL BAND</small><strong>{baseline.recency_weighted_baseline.one_sd_lower}–{baseline.recency_weighted_baseline.one_sd_upper}</strong><small>Descriptive spread, not a prediction interval</small></article>
            </div>}
            {baseline.requested_opponent_team_id && <p className="muted smallnote">Requested matchup: {baseline.requested_opponent_team_id} · {baseline.requested_opponent_matchup_found ? 'Historical position-defense data found.' : 'No matching position-defense sample found; do not assume neutral defense.'}</p>}
            <div className="stats">
              <article><small>LAST 5 AVG</small><strong>{baseline.last_5.average ?? '—'}</strong><small>{baseline.last_5.games} games</small></article>
              <article><small>LAST 5 MEDIAN</small><strong>{baseline.last_5.median ?? '—'}</strong><small>Middle result</small></article>
              <article><small>LAST 5 RANGE</small><strong>{baseline.last_5.minimum ?? '—'}–{baseline.last_5.maximum ?? '—'}</strong><small>Low to high</small></article>
              <article><small>LAST 5 OVER / UNDER / PUSH</small><strong>{baseline.last_5.hit_rate_over == null ? '—' : baseline.last_5.hit_rate_over + '%'} / {baseline.last_5.hit_rate_under == null ? '—' : baseline.last_5.hit_rate_under + '%'} / {baseline.last_5.push_rate == null ? '—' : baseline.last_5.push_rate + '%'}</strong><small>At line {baseline.line}</small></article>
              <article><small>LAST 10 AVG</small><strong>{baseline.last_10.average ?? '—'}</strong><small>{baseline.last_10.games} games</small></article>
              <article><small>LAST 10 MEDIAN</small><strong>{baseline.last_10.median ?? '—'}</strong><small>Middle result</small></article>
              <article><small>LAST 10 RANGE</small><strong>{baseline.last_10.minimum ?? '—'}–{baseline.last_10.maximum ?? '—'}</strong><small>Low to high</small></article>
              <article><small>LAST 10 OVER / UNDER / PUSH</small><strong>{baseline.last_10.hit_rate_over == null ? '—' : baseline.last_10.hit_rate_over + '%'} / {baseline.last_10.hit_rate_under == null ? '—' : baseline.last_10.hit_rate_under + '%'} / {baseline.last_10.push_rate == null ? '—' : baseline.last_10.push_rate + '%'}</strong><small>At line {baseline.line}</small></article>
            </div>
            {baseline.opportunity_scenario && <div className="stats">
              <article><small>OPPORTUNITY SCENARIO · HISTORICAL</small><strong>{baseline.opportunity_scenario.scenario_value}</strong><small>{baseline.opportunity_scenario.production_metric.replaceAll('_', ' ')} from {baseline.opportunity_scenario.recent_opportunities_per_game} recent {baseline.opportunity_scenario.opportunity_metric.replaceAll('_', ' ')} per game</small></article>
              <article><small>PAIRED GAME SAMPLE</small><strong>{baseline.opportunity_scenario.paired_games}</strong><small>{baseline.opportunity_scenario.recent_window_paired_games} paired games in recent five</small></article>
              <article><small>PRODUCTION PER OPPORTUNITY</small><strong>{baseline.opportunity_scenario.recency_weighted_production_per_opportunity}</strong><small>Recency-weighted historical rate</small></article>
            </div>}
            {baseline.opportunity_scenario && <p className="muted smallnote">{baseline.opportunity_scenario.note}</p>}
            {player.sport === 'nfl' && ['receiving_yards', 'rushing_yards', 'passing_yards'].includes(selectedPropMetric(player, propMetric)) && <div className="player-prop-tool">
              <h4>Walk-forward model validation</h4>
              <p className="muted smallnote">Compares historical production estimates with the opportunity-based scenario using only information available before each game's kickoff.</p>
              <button type="button" disabled={nflBacktestLoading === player.player_id + ':' + selectedPropMetric(player, propMetric)} onClick={() => loadNflOpportunityBacktest(player, selectedPropMetric(player, propMetric))}>
                {nflBacktestLoading === player.player_id + ':' + selectedPropMetric(player, propMetric) ? 'Validating…' : 'Compare historical prediction errors'}
              </button>
              {nflBacktestError && <p className="error">{nflBacktestError}</p>}
              {nflBacktests[player.player_id + ':' + selectedPropMetric(player, propMetric)] && (() => {
                const validation = nflBacktests[player.player_id + ':' + selectedPropMetric(player, propMetric)];
                return <>
                  <div className="stats">
                    <article><small>GAMES EVALUATED</small><strong>{validation.evaluation_count}</strong><small>Chronological out-of-sample predictions</small></article>
                    <article><small>BASELINE MAE</small><strong>{validation.baseline.mae ?? '—'}</strong><small>Average absolute stat error</small></article>
                    <article><small>OPPORTUNITY MAE</small><strong>{validation.opportunity_scenario.mae ?? '—'}</strong><small>Average absolute stat error</small></article>
                    <article><small>BASELINE RMSE</small><strong>{validation.baseline.rmse ?? '—'}</strong><small>Penalizes larger misses</small></article>
                    <article><small>OPPORTUNITY RMSE</small><strong>{validation.opportunity_scenario.rmse ?? '—'}</strong><small>Penalizes larger misses</small></article>
                    <article><small>MAE CHANGE VS BASELINE</small><strong>{validation.comparison.mae_improvement_pct == null ? '—' : (validation.comparison.mae_improvement_pct > 0 ? '+' : '') + validation.comparison.mae_improvement_pct + '%'}</strong><small>{validation.comparison.opportunity_lower_error_games} of {validation.evaluation_count} games had lower opportunity error</small></article>
                  </div>
                  <p className="muted smallnote">{validation.methodology}</p>
                  <p className="muted smallnote">Excluded historical targets: {Object.values(validation.skipped_targets).reduce((total, count) => total + count, 0)} ({Object.entries(validation.skipped_targets).map(([reason, count]) => reason.replaceAll('_', ' ') + ': ' + count).join(' · ')}). A small eligible sample should not be treated as strong evidence.</p>
                  <p className="muted smallnote">{validation.warning}</p>
                  {validation.predictions.length > 0 && <details><summary>Review individual historical predictions</summary>
                    <div className="tablewrap"><table><thead><tr><th>Game</th><th>Actual</th><th>Baseline</th><th>Opportunity</th><th>Workload</th></tr></thead><tbody>
                      {validation.predictions.map(item => <tr key={item.event_key}><td>{item.event_key}</td><td>{item.actual}</td><td>{item.recency_weighted_baseline}</td><td>{item.opportunity_scenario}</td><td>{item.opportunity_metric.replaceAll('_', ' ')}</td></tr>)}
                    </tbody></table></div>
                  </details>}
                </>;
              })()}
            </div>}
            {baseline.workload_signals && Object.keys(baseline.workload_signals).length > 0 && <div className="tablewrap">
              <h4>Workload signals · tracked separately</h4>
              <table><thead><tr><th>Metric</th><th>Last 5 avg</th><th>Prior 5 avg</th><th>Change</th><th>Coverage</th></tr></thead><tbody>
                {Object.entries(baseline.workload_signals).map(([metric, signal]) => <tr key={metric}>
                  <td>{metric.replaceAll('_', ' ')}</td>
                  <td>{signal.last_5_average}</td>
                  <td>{signal.previous_5_average ?? '—'}</td>
                  <td>{signal.difference == null ? '—' : (signal.difference > 0 ? '+' : '') + signal.difference}</td>
                  <td>{signal.recent_window_games_with_data}/5 recent · {signal.previous_window_games_with_data}/5 prior</td>
                </tr>)}
              </tbody></table>
              <p className="muted smallnote">Snap share, targets and carries are different kinds of opportunity. Trends are shown only when each five-game window has at least three observations; missing games are not silently shifted into the wrong window.</p>
            </div>}
            <div className="stats">
              <article><small>VOLATILITY (STD. DEV.)</small><strong>{baseline.consistency.sample_standard_deviation ?? '—'}</strong><small>Across {baseline.consistency.sample_games} games</small></article>
              <article><small>VARIATION VS AVERAGE</small><strong>{baseline.consistency.coefficient_of_variation_pct == null ? '—' : baseline.consistency.coefficient_of_variation_pct + '%'}</strong><small>Lower means steadier in this sample</small></article>
              <article><small>CURRENT OVER STREAK</small><strong>{baseline.consistency.current_over_streak == null ? '—' : baseline.consistency.current_over_streak}</strong><small>Consecutive games above line</small></article>
              <article><small>LAST 5 VS PREVIOUS 5</small><strong>{baseline.recent_trend ? (baseline.recent_trend.difference > 0 ? '+' : '') + baseline.recent_trend.difference : 'Need 10 games'}</strong><small>{baseline.recent_trend ? 'Recent average is ' + baseline.recent_trend.direction : 'More game history required'}</small></article>
              <article><small>WORKLOAD · LAST 5 AVG</small><strong>{baseline.workload?.last_5_average ?? '—'}</strong><small>{baseline.workload ? baseline.workload.metric.replaceAll('_', ' ') + ' · ' + baseline.workload.games_with_data + ' games' : 'No workload data available'}</small></article>
              <article><small>WORKLOAD CHANGE</small><strong>{baseline.workload?.difference == null ? '—' : (baseline.workload.difference > 0 ? '+' : '') + baseline.workload.difference}</strong><small>{baseline.workload?.direction ? 'Recent workload is ' + baseline.workload.direction : 'Need prior 5-game sample'}</small></article>
            </div>
            {baseline.opponent_splits.length > 0 && <div className="tablewrap">
              <h4>Results by opponent and venue</h4>
              <table><thead><tr><th>Opponent</th><th>Venue</th><th>Games</th><th>Average</th><th>Over line</th></tr></thead><tbody>
                {baseline.opponent_splits.map((split, index) => <tr key={(split.opponent_team_id || split.opponent_team) + split.home_away + index}>
                  <td>{split.opponent_team}</td><td>{split.home_away}</td><td>{split.games}</td>
                  <td>{split.average ?? '—'}</td><td>{split.hit_rate_over == null ? '—' : split.hit_rate_over + '%'}</td>
                </tr>)}
              </tbody></table>
              <p className="muted smallnote">Descriptive split only. Small samples are noisy; this does not measure opponent defensive strength.</p>
            </div>}
            {baseline.opponent_position_defense && baseline.opponent_position_defense.length > 0 && <div className="tablewrap">
              <h4>Opponent defense · production allowed by position</h4>
              {baseline.opponent_position_defense.map(defense => <div key={defense.team_id}>
                <p><b>{defense.team}</b></p>
                {defense.positions.map(position => <div key={position.position}>
                  <p><b>{position.position}</b> · {position.games_sampled} games represented</p>
                  <table><thead><tr><th>Stat allowed</th><th>Games</th><th>Average</th><th>Last 5 average</th></tr></thead><tbody>
                    {Object.entries(position.production_allowed).map(([metric, summary]) => <tr key={metric}>
                      <td>{metric.replaceAll('_', ' ')}</td><td>{summary.games}</td>
                      <td>{summary.average_allowed ?? '—'}</td><td>{summary.last_5_average ?? '—'}</td>
                    </tr>)}
                  </tbody></table>
                </div>)}
                <p className="muted smallnote">{defense.note}</p>
              </div>)}
            </div>}
            {baseline.opponent_defense && baseline.opponent_defense.length > 0 && <div className="tablewrap">
              <h4>Opponent defense · team production allowed</h4>
              {baseline.opponent_defense.map(defense => <div key={defense.team_id}>
                <p><b>{defense.team}</b> · {defense.games_sampled} team games in sample</p>
                <table><thead><tr><th>Offensive stat allowed</th><th>Sample games</th><th>Average allowed</th><th>Last 5 average</th></tr></thead><tbody>
                  {Object.entries(defense.offensive_production_allowed).map(([metric, summary]) => <tr key={metric}>
                    <td>{metric.replaceAll('_', ' ')}</td><td>{summary.games}</td>
                    <td>{summary.average_allowed ?? '—'}</td><td>{summary.last_5_average ?? '—'}</td>
                  </tr>)}
                </tbody></table>
                <p className="muted smallnote">{defense.note}</p>
              </div>)}
            </div>}
            {Object.keys(baseline.player_availability).length > 0 && <div className="tablewrap">
              <h4>Latest availability &amp; role information</h4>
              <table><thead><tr><th>Signal</th><th>Latest value</th><th>Updated</th></tr></thead><tbody>
                {Object.entries(baseline.player_availability).map(([key, item]) => <tr key={key}>
                  <td>{key.replaceAll('_', ' ')}</td><td>{item.value ?? '—'}</td><td>{new Date(item.observed_at).toLocaleString()}</td>
                </tr>)}
              </tbody></table>
              <p className="muted smallnote">Provider-reported status and depth chart data can lag official team announcements. Verify late injury news before betting.</p>
            </div>}
            {baseline.game_context.length > 0 && <div className="tablewrap">
              <h4>Game environment &amp; matchup history</h4>
              <table><thead><tr><th>Date</th><th>Opponent</th><th>Venue</th><th>Conditions</th></tr></thead><tbody>
                {baseline.game_context.map(game => <tr key={game.event_key}>
                  <td>{game.game_date || '—'}</td>
                  <td>{game.opponent_team ? game.opponent_team + (game.home_away ? ' · ' + game.home_away : '') : '—'}</td>
                  <td>{[game.stadium, game.roof, game.surface].filter(Boolean).join(' · ') || '—'}</td>
                  <td>{[game.temperature_f == null ? null : game.temperature_f + '°F', game.wind_mph == null ? null : game.wind_mph + ' mph wind'].filter(Boolean).join(' · ') || '—'}</td>
                </tr>)}
              </tbody></table>
              <p className="muted smallnote">Historical game conditions are context only. They are not yet used to adjust projections.</p>
            </div>}
            <p className="muted smallnote">Based on {baseline.games_available} available game-level observations. This is a historical sample, not a forecast.</p>
            </>;
          })()}
          <p className="muted smallnote">Descriptive history only—not a forecast or an edge. Workload and opponent splits are context, not adjustments. Opponent defense is displayed as descriptive team-level context only; it is not yet used to adjust projections.</p>
        </div>}
        {player.game_count > 0 && <div className="player-game-logs">
          <h4>Game-by-game stats · {player.game_count} games</h4>
          {player.game_logs.map(game => <div className="tablewrap" key={game.event_key}>
            <p className="muted smallnote">{game.game_date || game.event_key}{game.team ? ' · ' + game.team : ''}{game.opponent ? ' vs ' + game.opponent : ''}</p>
            <table><thead><tr><th>Game stat</th><th>Value</th><th>Source</th></tr></thead><tbody>
              {game.metrics.map(metric => <tr key={metric.metric}><td>{metric.metric.replaceAll('_', ' ')}</td><td>{metric.value_number ?? metric.value_text ?? '—'} {metric.unit}</td><td>{metric.source}</td></tr>)}
            </tbody></table>
          </div>)}
        </div>}
      </article>)}</div> : <p className="muted">No player records matched. No match means no matching ingested data—not a zero stat line.</p>)}
    </div>
    <div className="panel data-health">
      <div className="panelhead"><div><h3>Data health monitor</h3><p className="muted smallnote">Checks the freshness of data already stored by Edgewise. A fresh timestamp does not guarantee accuracy or completeness.</p></div><button type="button" disabled={qualityLoading} onClick={loadDataQuality}>{qualityLoading ? 'Checking…' : 'Check data health'}</button></div>
      {qualityError && <p className="error">{qualityError}</p>}
      {quality && <div className="stats">
        <article><small>DATA GROUPS</small><strong>{quality.length}</strong></article>
        <article><small>FRESH GROUPS</small><strong>{quality.filter(item => item.freshness === 'fresh').length}</strong></article>
        <article><small>STALE GROUPS</small><strong>{quality.filter(item => item.freshness === 'stale').length}</strong></article>
      </div>}
      {qualityCheckedAt && <p className="muted smallnote">Checked {new Date(qualityCheckedAt).toLocaleString()} · These are stored observations, not a guarantee that every provider is connected.</p>}
      {quality && (quality.length ? <div className="tablewrap"><table><thead><tr><th>Sport / metric</th><th>Source</th><th>Records</th><th>Newest update</th><th>Status</th></tr></thead><tbody>
        {quality.map((item, index) => <tr key={item.sport + item.source + item.metric + index}><td><b>{item.sport}</b><br/><small>{item.metric}{item.used_default_freshness_policy ? ' · default freshness rule' : ''}</small></td><td>{item.source}</td><td>{item.observations.toLocaleString()}</td><td>{item.newest_observed_at ? new Date(item.newest_observed_at).toLocaleString() : '—'}</td><td className={item.freshness === 'fresh' ? 'positive' : 'negative'}>{item.freshness === 'fresh' ? 'Fresh' : 'Stale'}</td></tr>)}
      </tbody></table></div> : <p className="muted">No normalized observations have been stored yet. This is a real empty result, not an assumed healthy feed.</p>)}
    </div>
    <p className="backtest-note">ESPN is a public, mostly undocumented feed. SportAPI uses a server-side free key and supplies scores/statistics but no bookmaker odds. Coverage and reuse terms must be checked before monetization; Edgewise never invents missing lines.</p>
  </section>;
}
