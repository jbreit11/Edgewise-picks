import { useMemo, useState } from 'react';

type Segment = {
  sport: string; league: string; market_type: string; market_name: string; bookmaker: string;
  bets_tested: number; unique_events_tested: number; training_unique_events: number; holdout_unique_events: number; wins: number; losses: number; pushes: number;
  win_rate_percent: number; net_profit: number; roi_percent: number;
  sample_gate_passed: boolean; screening_status: string;
  training: { bets_tested: number; settled_bets: number; win_rate_percent: number; net_profit: number; roi_percent: number; first_event: string | null; last_event: string | null };
  holdout: { bets_tested: number; settled_bets: number; win_rate_percent: number; net_profit: number; roi_percent: number; first_event: string | null; last_event: string | null };
  holdout_minimum_unique_events: number; holdout_gate_passed: boolean;
  validation_status: string; candidate_for_replication: boolean;
};
type ScanResult = {
  closing_line_rows_scanned: number; pre_event_snapshot_rows_scanned: number; price_basis_filter: string; segments_found: number; minimum_unique_events: number;
  flat_stake: number; training_fraction: number; holdout_fraction: number;
  segments: Segment[]; warning: string;
};
const API_BASE = String((import.meta as any).env?.VITE_API_BASE_URL || '').replace(/\/$/, '');
const pct = (v: number) => Number.isFinite(v) ? v.toFixed(1) + '%' : '—';
const money = (v: number) => (v >= 0 ? '+$' : '-$') + Math.abs(v).toFixed(2);
const dateLabel = (value: string | null) => value ? new Date(value).toLocaleDateString() : '—';

export default function EdgeLab() {
  const [sport, setSport] = useState('all');
  const [market, setMarket] = useState('all');
  const [playerQuery, setPlayerQuery] = useState('');
  const [minBets, setMinBets] = useState('100');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [result, setResult] = useState<ScanResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [showAll, setShowAll] = useState(false);
  const [includeSnapshots, setIncludeSnapshots] = useState(false);

  const candidates = useMemo(() => result?.segments.filter(item => item.candidate_for_replication) ?? [], [result]);
  async function runScan() {
    setError('');
    if (startDate && endDate && endDate < startDate) {
      setError('End date must be on or after the start date.');
      return;
    }
    if (!API_BASE) { setError('The Edgewise analysis server is not connected yet. This screen is ready, but a hosted backend URL is required before historical scans can run.'); return; }
    setLoading(true); setResult(null);
    try {
      const params = new URLSearchParams({ min_bets: minBets, stake: '10' });
      if (includeSnapshots) params.set('include_pre_event_snapshots', 'true');
      if (sport !== 'all') params.set('sport', sport);
      if (market !== 'all') params.set('market_type', market);
      if (playerQuery.trim() && market === 'player_prop') params.set('player_query', playerQuery.trim());
      if (startDate) params.set('start_date', startDate);
      if (endDate) params.set('end_date', endDate);
      const response = await fetch(API_BASE + '/api/backtest/league-edge-scan?' + params.toString());
      if (!response.ok) throw new Error('Analysis request failed (' + response.status + '). Check backend deployment and historical data.');
      setResult(await response.json());
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to run the scan.');
    } finally { setLoading(false); }
  }

  const visible = (result?.segments ?? []).filter(item => showAll || item.sample_gate_passed || item.candidate_for_replication);
  return <section className="panel edge-lab">
    <div className="panelhead"><div><div className="eyebrow">RESEARCH ENGINE</div><h2>Edge Lab</h2></div><span className="status">Out-of-sample testing</span></div>
    <p className="muted">Search historical results across sports, leagues, markets and bookmakers. The scanner separates older results used for discovery from the newest 30% held aside as a chronological test. Verified closing lines are the default.</p>
    <div className="form">
      <div className="two">
        <label>Sport<select value={sport} onChange={e => setSport(e.target.value)}>
          <option value="all">All sports</option><option value="nfl">NFL</option><option value="ncaab">NCAA basketball</option><option value="nhl">NHL</option><option value="soccer">Soccer</option><option value="hockey">Hockey</option><option value="basketball">Basketball</option><option value="baseball">Baseball</option><option value="football">Football</option>
        </select></label>
        <label>Market<select value={market} onChange={e => setMarket(e.target.value)}>
          <option value="all">All markets</option><option value="moneyline">Moneyline</option><option value="spread">Spread</option><option value="total">Totals</option><option value="player_prop">Player props</option>
        </select></label>
      </div>
      {market === 'player_prop' && <label>Player name filter (optional)<input value={playerQuery} onChange={e => setPlayerQuery(e.target.value)} placeholder="e.g. player surname"/></label>}
      <div className="two">
        <label>Minimum unique games/events<select value={minBets} onChange={e => setMinBets(e.target.value)}><option value="50">50</option><option value="100">100</option><option value="250">250</option><option value="500">500</option><option value="1000">1,000</option></select></label>
        <label>Start date (optional)<input type="date" value={startDate} onChange={e => setStartDate(e.target.value)}/></label>
      </div>
      <label>End date (optional)<input type="date" value={endDate} onChange={e => setEndDate(e.target.value)}/></label>
      <label className="inline-check"><input type="checkbox" checked={includeSnapshots} onChange={e => setIncludeSnapshots(e.target.checked)}/> Include latest pregame snapshots (proxy prices, not verified closing lines)</label>
      <button type="button" className="primary" disabled={loading} onClick={runScan}>{loading ? 'Scanning historical data…' : 'Run Edge Lab scan'}</button>
    </div>
    {error && <p className="error">{error}</p>}
    {result && <>
      <div className="stats">
        <article><small>{includeSnapshots ? "CLOSING + PROXY ROWS" : "VERIFIED CLOSING ROWS"}</small><strong>{(result.closing_line_rows_scanned + (includeSnapshots ? result.pre_event_snapshot_rows_scanned : 0)).toLocaleString()}</strong></article>
        <article><small>SEGMENTS FOUND</small><strong>{result.segments_found.toLocaleString()}</strong></article>
        <article><small>HOLDOUT CANDIDATES</small><strong>{candidates.length}</strong></article>
      </div>
      <div className="panel">
        <h3>What passed the test?</h3>
        {candidates.length ? <p className="positive">{candidates.length} segment(s) had positive ROI in the untouched holdout and met the sample gates. They still need a later replication period.</p> : <p className="muted">No segment currently qualifies. That may mean no edge, too little history, or insufficient imported closing-line data. We will not manufacture picks to fill this list.</p>}
      </div>
      <div className="panelhead"><h3>League and market results</h3><label className="inline-check"><input type="checkbox" checked={showAll} onChange={e => setShowAll(e.target.checked)}/> Show every segment</label></div>
      {visible.length ? <div className="tablewrap"><table><thead><tr><th>League / market</th><th>Book</th><th>All W-L-P</th><th>All ROI</th><th>Training ROI</th><th>Holdout ROI</th><th>Holdout sample</th><th>Verdict</th></tr></thead><tbody>
        {visible.map((item, index) => <tr key={item.sport + item.league + item.market_name + item.bookmaker + index}>
          <td><b>{item.league}</b><br/><small>{item.sport} · {item.market_type} · {item.market_name}</small></td>
          <td>{item.bookmaker}</td><td>{item.wins}-{item.losses}-{item.pushes}</td>
          <td className={item.roi_percent >= 0 ? 'positive' : 'negative'}>{pct(item.roi_percent)}</td>
          <td className={item.training.roi_percent >= 0 ? 'positive' : 'negative'}>{pct(item.training.roi_percent)}<br/><small>{item.training.settled_bets} settled</small></td>
          <td className={item.holdout.roi_percent >= 0 ? 'positive' : 'negative'}>{pct(item.holdout.roi_percent)}<br/><small>{item.holdout.settled_bets} settled</small></td>
          <td>{item.holdout_unique_events}/{item.holdout_minimum_unique_events} games<br/><small>{item.holdout.settled_bets} settled bets · {dateLabel(item.holdout.first_event)}–{dateLabel(item.holdout.last_event)}</small></td>
          <td>{item.candidate_for_replication ? <span className="positive">Replicate next</span> : item.validation_status === 'failed_holdout' ? <span className="negative">Failed holdout</span> : <span className="muted">More data needed</span>}</td>
        </tr>)}
      </tbody></table></div> : <p className="muted">No segments match the selected filters and display rules.</p>}
      {includeSnapshots && <p className="backtest-note">Proxy-price mode is on: {result.pre_event_snapshot_rows_scanned.toLocaleString()} latest pre-event snapshot rows are included. They are not verified closing lines and must not be presented as exact-close performance.</p>}
      <p className="backtest-note">{result.warning}</p>
    </>}
    {!result && !error && <p className="data-empty">Run a scan after the backend is connected and historical closing-line outcomes have been imported.</p>}
  </section>;
}
