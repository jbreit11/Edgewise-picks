import { useState } from 'react';

type Sport = 'nfl' | 'ncaab' | 'nhl';
type Game = {
  id: string;
  name: string;
  date?: string;
  home: { name: string; abbreviation: string; score?: string };
  away: { name: string; abbreviation: string; score?: string };
  status: string;
};
type Quote = {
  market_type: string;
  market_name: string;
  selection: string;
  line_value: number | null;
  odds_american: number;
  bookmaker: string;
};

const API_BASE = String((import.meta as any).env?.VITE_API_BASE_URL || '').replace(/\/$/, '');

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
    return {
      id: String(event.id || ''),
      name: event.name || event.shortName || 'Scheduled game',
      date: event.date,
      home: teamInfo(home),
      away: teamInfo(away),
      status: competition.status?.type?.shortDetail || event.status?.type?.shortDetail || event.status?.type?.description || 'Scheduled',
    };
  }).filter((game: Game) => game.id && (game.home.name !== 'Unknown' || game.away.name !== 'Unknown'));
}

export default function SportsDataCenter() {
  const [sport, setSport] = useState<Sport>('nfl');
  const [date, setDate] = useState(localDate);
  const [games, setGames] = useState<Game[]>([]);
  const [quotes, setQuotes] = useState<Record<string, Quote[]>>({});
  const [loading, setLoading] = useState(false);
  const [loadingOdds, setLoadingOdds] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function loadScoreboard() {
    if (!API_BASE) {
      setError('The sports-data backend has not been connected to the app yet. It needs to be hosted and its address added as VITE_API_BASE_URL.');
      return;
    }
    setLoading(true);
    setError('');
    setMessage('');
    setQuotes({});
    try {
      const response = await fetch(`${API_BASE}/api/data/espn/${sport}/scoreboard?date=${encodeURIComponent(date)}`);
      if (!response.ok) throw new Error(`Scoreboard request failed (${response.status}).`);
      const payload = await response.json();
      const found = extractGames(payload);
      setGames(found);
      setMessage(found.length ? `Loaded ${found.length} games from ESPN's public feed.` : 'No games were returned for this sport and date.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the scoreboard.');
    } finally {
      setLoading(false);
    }
  }

  async function loadOdds(game: Game) {
    if (!API_BASE) return;
    setLoadingOdds(game.id);
    setError('');
    try {
      const params = new URLSearchParams({
        home_team: game.home.abbreviation || game.home.name,
        away_team: game.away.abbreviation || game.away.name,
      });
      if (game.date) params.set('event_start_at', game.date);
      const response = await fetch(`${API_BASE}/api/data/espn/${sport}/odds/${game.id}?${params.toString()}`);
      if (!response.ok) throw new Error(`Odds request failed (${response.status}).`);
      const payload = await response.json();
      const found = Array.isArray(payload.normalized_quotes) ? payload.normalized_quotes : [];
      setQuotes(old => ({ ...old, [game.id]: found }));
      if (!found.length) setMessage('ESPN did not return usable American-odds markets for that game.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load odds for this game.');
    } finally {
      setLoadingOdds(null);
    }
  }

  return <section className="panel sports-data">
    <div className="panelhead"><h2>Live sports data</h2><span className="data-source-label">ESPN public feed</span></div>
    <p className="muted">Check schedules and scores, then pull available moneylines, spreads and totals. Lines are not guaranteed for every game.</p>
    <div className="sports-controls">
      <label>Sport<select value={sport} onChange={e => { setSport(e.target.value as Sport); setGames([]); setQuotes({}); }}>
        <option value="nfl">NFL</option><option value="ncaab">NCAAB</option><option value="nhl">NHL</option>
      </select></label>
      <label>Game date<input type="date" value={date} onChange={e => setDate(e.target.value)}/></label>
      <button type="button" className="primary" disabled={loading} onClick={loadScoreboard}>{loading ? 'Loading…' : 'Load games'}</button>
    </div>
    {error && <p className="error">{error}</p>}
    {message && <p className="muted smallnote">{message}</p>}
    {!games.length && !error && <p className="data-empty">Choose a sport and load its games. The live connection appears after the backend is hosted and connected.</p>}
    <div className="sports-games">
      {games.map(game => <article className="sports-game" key={game.id}>
        <div className="sports-game-top"><strong>{game.away.name} at {game.home.name}</strong><span className="status">{game.status}</span></div>
        <div className="sports-game-meta"><span>{game.date ? new Date(game.date).toLocaleString() : 'Start time unavailable'}</span><span>{game.away.score ?? '—'} : {game.home.score ?? '—'}</span></div>
        <button type="button" disabled={loadingOdds === game.id} onClick={() => loadOdds(game)}>{loadingOdds === game.id ? 'Loading odds…' : 'Load available odds'}</button>
        {quotes[game.id] && <div className="sports-quotes">
          {quotes[game.id].length ? <div className="tablewrap"><table><thead><tr><th>Market</th><th>Selection</th><th>Line</th><th>Odds</th><th>Book</th></tr></thead><tbody>
            {quotes[game.id].map((quote, index) => <tr key={index}><td>{quote.market_name}</td><td>{quote.selection}</td><td>{quote.line_value ?? '—'}</td><td>{quote.odds_american > 0 ? '+' : ''}{quote.odds_american}</td><td>{quote.bookmaker}</td></tr>)}
          </tbody></table></div> : <p className="muted smallnote">No usable American-odds lines returned for this game.</p>}
        </div>}
      </article>)}
    </div>
    <p className="backtest-note">ESPN's endpoints are public but undocumented. Data availability, odds providers and reuse rights are not guaranteed. This is a research feed, not yet a verified production sportsbook feed.</p>
  </section>;
}
