import { useState } from 'react';

type Group = { name: string; bets_tested: number; wins: number; losses: number; pushes: number; win_rate_percent: number; net_profit: number; roi_percent: number };
type EdgeScanRow = { sport:string; league:string; market_type:string; market_name:string; bookmaker:string; bets_tested:number; wins:number; losses:number; pushes:number; win_rate_percent:number; win_rate_95_ci_low_percent:number; win_rate_95_ci_high_percent:number; net_profit:number; roi_percent:number; sample_gate_passed:boolean; screening_status:string };
type TierResult = { tier: 'Lean'|'Strong'|'Elite'; stake_per_bet: number; total_staked: number; net_profit: number; roi_percent: number; win_rate_percent: number };
type EloResult = {
  status: string; sport?: string; league?: string | null; games_available: number;
  training_games: number; holdout_games_requested: number; evaluated_games: number;
  skipped_insufficient_history: number; brier_score?: number; coin_flip_baseline_brier_score?: number;
  brier_improvement_vs_baseline_percent?: number; log_loss?: number;
  directional_accuracy_percent?: number; note: string;
  predictions?: Array<{event_key:string;event_start_at:string;home_probability_percent:number;actual_home_result:number}>;
};
type BacktestResult = {
  start_date: string; end_date: string; bets_tested: number; wins: number; losses: number; pushes: number;
  win_rate_percent: number; win_rate_95_ci_low_percent: number; win_rate_95_ci_high_percent: number; total_staked: number; net_profit: number; roi_percent: number;
  odds_band_breakdown: Array<{odds_band:string; bets_tested:number; wins:number; losses:number; pushes:number; win_rate_percent:number; net_profit:number; roi_percent:number}>;
  sport_breakdown: Group[]; league_breakdown: Group[]; market_breakdown: Group[]; bookmaker_breakdown: Group[];
  tier_stake_breakdown: TierResult[]; data_note: string;
};

const apiBase = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');
const today = new Date();
const isoDate = (date: Date) => date.toISOString().slice(0,10);
const endDefault = isoDate(today);
const startDefault = isoDate(new Date(today.getFullYear()-1,today.getMonth(),today.getDate()));
const money = (n:number) => (n<0?'-':'')+'$'+Math.abs(n).toFixed(2);

export default function BacktestDashboard() {
  const [startDate,setStartDate]=useState(startDefault);
  const [endDate,setEndDate]=useState(endDefault);
  const [market,setMarket]=useState('all');
  const [sport,setSport]=useState('');
  const [league,setLeague]=useState('');
  const [bookmaker,setBookmaker]=useState('');
  const [result,setResult]=useState<BacktestResult|null>(null);
  const [loading,setLoading]=useState(false);
  const [error,setError]=useState('');
  const [edgeRows,setEdgeRows]=useState<EdgeScanRow[]>([]);
  const [edgeLoading,setEdgeLoading]=useState(false);
  const [edgeError,setEdgeError]=useState('');
  const [eloSport,setEloSport]=useState('nfl');
  const [eloLeague,setEloLeague]=useState('');
  const [minimumTrainingGames,setMinimumTrainingGames]=useState('5');
  const [holdoutGames,setHoldoutGames]=useState('100');
  const [eloResult,setEloResult]=useState<EloResult|null>(null);
  const [eloLoading,setEloLoading]=useState(false);
  const [eloError,setEloError]=useState('');
  async function runEloBacktest() {
    setEloError(''); setEloResult(null);
    if(!apiBase){setEloError('The live analysis service is not connected yet. The walk-forward test is available in the backend, but this screen cannot retrieve results until the API is hosted and VITE_API_BASE_URL is configured.');return;}
    setEloLoading(true);
    try {
      const params=new URLSearchParams({sport:eloSport,minimum_training_games:minimumTrainingGames,holdout_games:holdoutGames});
      if(eloLeague.trim())params.set('league',eloLeague.trim());
      const response=await fetch(apiBase+'/api/analysis/elo-backtest?'+params.toString());
      if(!response.ok)throw new Error(`Elo backtest failed (HTTP ${response.status}).`);
      setEloResult(await response.json() as EloResult);
    } catch(err) {setEloError(err instanceof Error?err.message:'Could not load the Elo walk-forward test.');}
    finally {setEloLoading(false);}
  }
  async function runBacktest(e:React.FormEvent) {
    e.preventDefault(); setError(''); setResult(null);
    if(!apiBase){setError('The live backtesting service has not been connected yet. The dashboard is ready, but historical results will not appear until the backend is deployed and connected.');return;}
    if(!startDate||!endDate||endDate<startDate){setError('Choose a valid date range.');return;}
    setLoading(true);
    try {
      const params=new URLSearchParams({start_date:startDate,end_date:endDate});
      if(market!=='all')params.set('market_type',market);
      if(sport.trim())params.set('sport',sport.trim());
      if(league.trim())params.set('league',league.trim());
      if(bookmaker.trim())params.set('bookmaker',bookmaker.trim());
      const response=await fetch(apiBase+'/api/backtest/straight-bets?'+params.toString());
      if(!response.ok)throw new Error(response.status===404?'Backtesting endpoint was not found. Check the backend deployment.':`Backtest request failed (HTTP ${response.status}).`);
      setResult(await response.json() as BacktestResult);
    } catch(err) {setError(err instanceof Error?err.message:'Could not load backtest results.');}
    finally {setLoading(false);}
  }
  async function scanLeagueEdges() {
    setEdgeError(''); setEdgeRows([]);
    if(!apiBase){setEdgeError('The backend must be hosted and connected before historical league scanning can run.');return;}
    setEdgeLoading(true);
    try {
      const response=await fetch(apiBase+'/api/backtest/league-edge-scan?min_bets=100&stake=10');
      if(!response.ok)throw new Error(`League scan failed (HTTP ${response.status}).`);
      const data=await response.json();
      setEdgeRows(Array.isArray(data.segments)?data.segments:[]);
    } catch(err) {setEdgeError(err instanceof Error?err.message:'Could not scan league history.');}
    finally {setEdgeLoading(false);}
  }
  const groups=(title:string,rows:Group[]) => <section className="panel"><h3>{title}</h3>{rows.length?<div className="tablewrap"><table><thead><tr><th>Name</th><th>Bets</th><th>W-L-P</th><th>Win %</th><th>Net</th><th>ROI</th></tr></thead><tbody>{rows.map(row=><tr key={row.name}><td>{row.name}</td><td>{row.bets_tested}</td><td>{row.wins}-{row.losses}-{row.pushes}</td><td>{row.win_rate_percent.toFixed(1)}%</td><td className={row.net_profit>=0?'positive':'negative'}>{money(row.net_profit)}</td><td>{row.roi_percent.toFixed(1)}%</td></tr>)}</tbody></table></div>:<p className="muted smallnote">No imported records for this breakdown.</p>}</section>;
  return <section>
    <section className="panel"><h2>Historical backtesting</h2><p className="muted">Test recorded historical closing odds against actual results. Straight bets are evaluated separately from fun parlays.</p>
      <form className="form" onSubmit={runBacktest}>
        <div className="two"><label>From<input type="date" value={startDate} onChange={e=>setStartDate(e.target.value)}/></label><label>Through<input type="date" value={endDate} onChange={e=>setEndDate(e.target.value)}/></label></div>
        <label>Market<select value={market} onChange={e=>setMarket(e.target.value)}><option value="all">All straight bets</option><option value="moneyline">Moneyline</option><option value="spread">Point spread</option><option value="total">Over / under</option><option value="player_prop">Player props</option></select></label>
        <div className="two"><label>Sport (optional)<input value={sport} onChange={e=>setSport(e.target.value)} placeholder="e.g. Basketball"/></label><label>League (optional)<input value={league} onChange={e=>setLeague(e.target.value)} placeholder="e.g. NBA"/></label></div>
        <label>Bookmaker (optional)<input value={bookmaker} onChange={e=>setBookmaker(e.target.value)} placeholder="e.g. DraftKings"/></label>
        <button className="primary" disabled={loading}>{loading?'Running backtest…':'Run historical backtest'}</button>
      </form>
      {!apiBase&&!error&&<p className="hint">Not connected yet — no sample or made-up results are shown. The API must be deployed before this screen can retrieve historical data.</p>}
      {error&&<p className="error">{error}</p>}
    </section>
    <section className="panel">
      <h2>Team Elo: chronological walk-forward test</h2>
      <p className="muted">Tests whether a simple team-rating model predicts later games better than a 50/50 baseline. Earlier games build the ratings; the newest holdout games are evaluated in date order, with each prediction using only results available before that game.</p>
      <div className="form">
        <div className="two">
          <label>Sport<select value={eloSport} onChange={e=>setEloSport(e.target.value)}><option value="nfl">NFL</option><option value="ncaab">NCAA basketball</option><option value="nhl">NHL</option><option value="soccer">Soccer</option><option value="basketball">Basketball</option><option value="hockey">Hockey</option><option value="baseball">Baseball</option></select></label>
          <label>League (optional)<input value={eloLeague} onChange={e=>setEloLeague(e.target.value)} placeholder="e.g. NFL"/></label>
        </div>
        <div className="two">
          <label>Minimum prior games per team<select value={minimumTrainingGames} onChange={e=>setMinimumTrainingGames(e.target.value)}><option value="3">3</option><option value="5">5</option><option value="8">8</option><option value="10">10</option></select></label>
          <label>Holdout games<select value={holdoutGames} onChange={e=>setHoldoutGames(e.target.value)}><option value="25">25</option><option value="50">50</option><option value="100">100</option><option value="250">250</option><option value="500">500</option></select></label>
        </div>
        <button type="button" className="primary" disabled={eloLoading} onClick={runEloBacktest}>{eloLoading?'Testing Elo model…':'Run Elo walk-forward test'}</button>
      </div>
      {!apiBase&&!eloError&&<p className="hint">Backend connection pending. No placeholder performance numbers are shown.</p>}
      {eloError&&<p className="error">{eloError}</p>}
      {eloResult&&<>
        {eloResult.status==='evaluated'?<>
          <div className="stats">
            <article><small>HOLDOUT GAMES SCORED</small><strong>{eloResult.evaluated_games.toLocaleString()}</strong></article>
            <article><small>DIRECTIONAL ACCURACY</small><strong>{eloResult.directional_accuracy_percent?.toFixed(1)}%</strong></article>
            <article><small>BRIER VS 50/50</small><strong>{eloResult.brier_improvement_vs_baseline_percent?.toFixed(1)}%</strong></article>
          </div>
          <div className="tablewrap"><table><tbody>
            <tr><th>Training games</th><td>{eloResult.training_games.toLocaleString()}</td></tr>
            <tr><th>Games available</th><td>{eloResult.games_available.toLocaleString()}</td></tr>
            <tr><th>Holdout games skipped (insufficient team history)</th><td>{eloResult.skipped_insufficient_history.toLocaleString()}</td></tr>
            <tr><th>Elo Brier score (lower is better)</th><td>{eloResult.brier_score?.toFixed(5)}</td></tr>
            <tr><th>50/50 baseline Brier score</th><td>{eloResult.coin_flip_baseline_brier_score?.toFixed(5)}</td></tr>
            <tr><th>Log loss (lower is better)</th><td>{eloResult.log_loss?.toFixed(5)}</td></tr>
          </tbody></table></div>
        </>:<p className="hint">Not enough historical games to evaluate this configuration. {eloResult.games_available} completed games were found.</p>}
        <p className="muted smallnote">{eloResult.note}</p>
        {eloResult.predictions?.length ? <div className="tablewrap"><table><thead><tr><th>Holdout event</th><th>Home win estimate</th><th>Actual</th></tr></thead><tbody>{eloResult.predictions.slice(-10).reverse().map(row=><tr key={row.event_key}><td>{row.event_key}<br/><small>{new Date(row.event_start_at).toLocaleDateString()}</small></td><td>{row.home_probability_percent.toFixed(1)}%</td><td>{row.actual_home_result===0.5?'Tie':row.actual_home_result===1?'Home win':'Away win'}</td></tr>)}</tbody></table></div>:null}
      </>}
      <p className="backtest-note">Research only: this is a two-way Elo diagnostic, not a betting recommendation, calibrated probability model, or proof of profitability. It is not yet eligible to rank picks.</p>
    </section>
    <section className="panel">
      <h2>Find softer leagues and markets</h2>
      <p className="muted">Screen imported closing-line results by league, market and bookmaker. A segment needs at least 100 settled bets to pass the initial sample gate; it still needs a separate out-of-sample test.</p>
      <button type="button" className="primary" disabled={edgeLoading} onClick={scanLeagueEdges}>{edgeLoading?'Scanning league history…':'Scan all imported leagues for possible edges'}</button>
      {edgeError&&<p className="error">{edgeError}</p>}
      {edgeRows.length>0&&<div className="tablewrap"><table><thead><tr><th>League / market</th><th>Bets</th><th>W-L-P</th><th>Win % (95% CI)</th><th>Net</th><th>ROI</th><th>Sample</th></tr></thead><tbody>
        {edgeRows.map((row,index)=><tr key={row.sport+row.league+row.market_type+row.market_name+row.bookmaker+index}>
          <td>{row.league}<br/><small>{row.sport} · {row.market_name} · {row.bookmaker}</small></td>
          <td>{row.bets_tested}</td><td>{row.wins}-{row.losses}-{row.pushes}</td>
          <td>{row.win_rate_percent.toFixed(1)}%<br/><small>{row.win_rate_95_ci_low_percent.toFixed(1)}–{row.win_rate_95_ci_high_percent.toFixed(1)}%</small></td>
          <td className={row.net_profit>=0?'positive':'negative'}>{money(row.net_profit)}</td><td>{row.roi_percent.toFixed(1)}%</td>
          <td>{row.sample_gate_passed?'100+ settled':'Too small'}</td>
        </tr>)}
      </tbody></table></div>}
      {!edgeRows.length&&!edgeError&&<p className="hint">No league scan loaded yet. This will only show real imported historical results, never placeholder picks.</p>}
      <p className="backtest-note">Positive historical ROI is only a lead to investigate—not a confirmed edge. The report warns about multiple comparisons, survivorship, stale prices and sample bias.</p>
    </section>
    {result&&<>
      <section className="stats"><article><small>BETS TESTED</small><strong>{result.bets_tested.toLocaleString()}</strong></article><article><small>WIN RATE</small><strong>{result.win_rate_percent.toFixed(1)}%</strong></article><article><small>NET PROFIT</small><strong className={result.net_profit>=0?'positive':'negative'}>{money(result.net_profit)}</strong></article></section>
      <section className="panel"><h2>Overall results</h2><div className="tablewrap"><table><tbody><tr><th>Record (W-L-P)</th><td>{result.wins}-{result.losses}-{result.pushes}</td></tr><tr><th>Win-rate 95% confidence interval</th><td>{result.win_rate_95_ci_low_percent.toFixed(1)}% – {result.win_rate_95_ci_high_percent.toFixed(1)}% <span className="muted">(pushes excluded)</span></td></tr><tr><th>Total staked</th><td>{money(result.total_staked)}</td></tr><tr><th>ROI</th><td>{result.roi_percent.toFixed(2)}%</td></tr><tr><th>Date range</th><td>{result.start_date} to {result.end_date}</td></tr></tbody></table></div><p className="muted smallnote">{result.data_note}</p></section>
      <section className="panel"><h2>Fixed stake comparison</h2><p className="muted smallnote">The same historical selections are replayed at each fixed stake. Win rate stays the same; dollar profit and ROI show the stake effect.</p><div className="tablewrap"><table><thead><tr><th>Tier</th><th>Stake</th><th>Total staked</th><th>Net</th><th>ROI</th><th>Win %</th></tr></thead><tbody>{result.tier_stake_breakdown.map(row=><tr key={row.tier}><td>{row.tier}</td><td>{money(row.stake_per_bet)}</td><td>{money(row.total_staked)}</td><td className={row.net_profit>=0?'positive':'negative'}>{money(row.net_profit)}</td><td>{row.roi_percent.toFixed(2)}%</td><td>{row.win_rate_percent.toFixed(1)}%</td></tr>)}</tbody></table></div></section>
      {groups('By sport',result.sport_breakdown)}
      {groups('By league',result.league_breakdown)}
      {groups('By market',result.market_breakdown)}
      {groups('By bookmaker',result.bookmaker_breakdown)}
      <section className="panel"><h3>By odds range</h3><div className="tablewrap"><table><thead><tr><th>Odds</th><th>Bets</th><th>W-L-P</th><th>Win %</th><th>Net</th><th>ROI</th></tr></thead><tbody>{result.odds_band_breakdown.filter(row=>row.bets_tested>0).map(row=><tr key={row.odds_band}><td>{row.odds_band}</td><td>{row.bets_tested}</td><td>{row.wins}-{row.losses}-{row.pushes}</td><td>{row.win_rate_percent.toFixed(1)}%</td><td className={row.net_profit>=0?'positive':'negative'}>{money(row.net_profit)}</td><td>{row.roi_percent.toFixed(1)}%</td></tr>)}</tbody></table></div></section>
    </>}
  </section>;
}
