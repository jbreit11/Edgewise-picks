import { useEffect, useMemo, useState } from 'react';
import MoneylineParlays from './MoneylineParlays';
import BacktestDashboard from './BacktestDashboard';
import BackupTools from './BackupTools';
import SportsDataCenter from './SportsDataCenter';
import EdgeLab from './EdgeLab';
import FantasyDFS from './FantasyDFS';
type Tier='Lean'|'Strong'|'Elite';
type Pick={id:string,event:string,sport:string,market:string,selection:string,odds:string,lineValue:string,tier:Tier,stake:number,status:'Pending'|'Win'|'Loss'|'Push',createdAt:string,startsAt:string};
const stakes:Record<Tier,number>={Lean:10,Strong:20,Elite:30};
function americanOdds(value:string){const n=Number(value);return Number.isInteger(n)&&n!==0?n:null;}
function impliedProbability(value:string){const n=americanOdds(value);if(n===null)return null;return n>0?100/(n+100):Math.abs(n)/(Math.abs(n)+100);}
function profitOnWin(stake:number,value:string){const n=americanOdds(value);if(n===null)return null;return n>0?stake*n/100:stake*100/Math.abs(n);}
function readSavedBankroll(){
 try{const raw=localStorage.getItem('ew-bankroll');if(raw===null)return 1000;const value=Number(raw);return Number.isFinite(value)&&value>=0?value:1000;}catch{return 1000;}
}
function isSavedPick(value:unknown):value is Pick{
 if(!value||typeof value!=='object')return false;
 const p=value as Partial<Pick>;
 return typeof p.id==='string'&&typeof p.event==='string'&&typeof p.sport==='string'&&
  typeof p.market==='string'&&typeof p.selection==='string'&&typeof p.odds==='string'&&
  typeof p.tier==='string'&&['Lean','Strong','Elite'].includes(p.tier)&&
  typeof p.stake==='number'&&Number.isFinite(p.stake)&&
  ['Pending','Win','Loss','Push'].includes(String(p.status))&&
  typeof p.createdAt==='string'&&typeof p.startsAt==='string';
}
function readSavedPicks():Pick[]{
 try{const parsed=JSON.parse(localStorage.getItem('ew-picks')||'[]');return Array.isArray(parsed)?parsed.filter(isSavedPick):[];}catch{return [];}
}
function saveLocal(key:string,value:string){try{localStorage.setItem(key,value);}catch{/* Keep the current session usable if browser storage is unavailable. */}}
export default function App(){
 const [bankroll,setBankroll]=useState(readSavedBankroll);
 const [picks,setPicks]=useState<Pick[]>(readSavedPicks);
 const [tab,setTab]=useState<'Overview'|'Picks'|'Performance'|'Parlays'|'Backtest'|'Sports Data'|'DFS'|'Edge Lab'>('Overview');
 const [form,setForm]=useState({event:'',sport:'Basketball',market:'Spread',selection:'',odds:'-110',lineValue:'',tier:'Lean' as Tier,startsAt:''});
 const [error,setError]=useState('');
 const [clock,setClock]=useState(Date.now());
 useEffect(()=>{const timer=window.setInterval(()=>setClock(Date.now()),30000);return()=>window.clearInterval(timer);},[]);
 useEffect(()=>{saveLocal('ew-bankroll',String(bankroll));},[bankroll]);
 useEffect(()=>{saveLocal('ew-picks',JSON.stringify(picks));},[picks]);
 const settled=picks.filter(p=>p.status!=='Pending');
 const realSettled=settled.filter(p=>p.id!=='demo');
 const wins=realSettled.filter(p=>p.status==='Win').length, losses=realSettled.filter(p=>p.status==='Loss').length;
 const decidedPicks=wins+losses;const winRate=decidedPicks?wins/decidedPicks*100:0;
 const net=realSettled.reduce((s,p)=>s+(p.status==='Win'?(profitOnWin(p.stake,p.odds)??0):p.status==='Loss'?-p.stake:0),0);
 const realPicks=picks.filter(p=>p.id!=='demo');
 const groupStats=(key:'tier'|'sport'|'market')=>{const groups=new Map<string,Pick[]>();realSettled.forEach(p=>{const label=String(p[key]||'Unspecified');groups.set(label,[...(groups.get(label)||[]),p]);});return [...groups.entries()].map(([name,items])=>{const w=items.filter(p=>p.status==='Win').length,l=items.filter(p=>p.status==='Loss').length,push=items.filter(p=>p.status==='Push').length;const profit=items.reduce((s,p)=>s+(p.status==='Win'?(profitOnWin(p.stake,p.odds)??0):p.status==='Loss'?-p.stake:0),0);const risk=items.filter(p=>p.status!=='Push').reduce((s,p)=>s+p.stake,0);return {name,total:items.length,w,l,push,rate:w+l?(w/(w+l))*100:0,profit,roi:risk?profit/risk*100:0};}).sort((a,b)=>b.total-a.total);};
 const rows=useMemo(()=>[...picks].sort((a,b)=>b.createdAt.localeCompare(a.createdAt)),[picks]);
 function addPick(e:React.FormEvent){e.preventDefault();setError('');const start=new Date(form.startsAt).getTime();if(!form.event.trim()||!form.selection.trim()){setError('Enter the matchup and your selection.');return;}if(americanOdds(form.odds)===null){setError('Enter valid American odds, such as -110 or +150.');return;}if(form.lineValue.trim()!==''&&!Number.isFinite(Number(form.lineValue))){setError('Enter a valid numeric spread, total, or prop line.');return;}if(!form.startsAt||!Number.isFinite(start)||start<=Date.now()){setError('Picks must be recorded before the event starts. Enter a future start time.');return;}setPicks(old=>[{...form,id:crypto.randomUUID(),stake:stakes[form.tier],status:'Pending',createdAt:new Date().toISOString()},...old]);setForm({...form,event:'',selection:'',startsAt:''});setTab('Picks');}
 function settle(id:string,status:Pick['status']){setPicks(old=>old.map(p=>p.id===id?{...p,status}:p));}
 function exportPicks(){const fields=['event','sport','market','selection','odds','lineValue','tier','stake','status','createdAt','startsAt'];const csv=[fields,...picks.filter(p=>p.id!=='demo').map(p=>fields.map(k=>String(p[k as keyof Pick]??'')))].map(row=>row.map(v=>'"'+String(v).replace(/"/g,'""')+'"').join(',')).join('\n');const blob=new Blob([csv],{type:'text/csv;charset=utf-8'});const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='edgewise-picks.csv';a.click();URL.revokeObjectURL(url);}
 const probability=impliedProbability(form.odds),winProfit=profitOnWin(stakes[form.tier],form.odds);
 return <main className="shell"><header><div><div className="eyebrow">SPORTS ANALYTICS & TRACKING</div><h1>EDGEWISE <span>PICKS</span></h1><p className="muted">Make the pick. Record the line. Measure the results.</p></div><div className="bankroll"><label>Bankroll ($)</label><input aria-label="Bankroll" type="number" min="0" value={bankroll} onChange={e=>setBankroll(Math.max(0,Number(e.target.value)))}/></div></header>
 <nav>{(['Overview','Picks','Sports Data','DFS','Edge Lab','Parlays','Performance','Backtest'] as const).map(t=><button className={tab===t?'active':''} onClick={()=>setTab(t)} key={t}>{t}</button>)}</nav>
 <section className="tiers"><div><small>LEAN</small><b>$10</b></div><div><small>STRONG</small><b>$20</b></div><div><small>ELITE</small><b>$30</b></div><p>Fixed starting stakes per pick</p></section>
 {tab==='Overview'&&<><section className="stats"><article><small>RECORDED PICKS</small><strong>{realPicks.length}</strong></article><article><small>WIN RATE</small><strong>{decidedPicks?winRate.toFixed(1)+'%':'—'}</strong></article><article><small>NET RESULT</small><strong className={net>=0?'positive':'negative'}>{realSettled.length?(net>=0?'+':'')+'$'+net.toFixed(2):'—'}</strong></article></section><section className="panel"><h2>Add a pick</h2><PickForm form={form} setForm={setForm} onSubmit={addPick} error={error} probability={probability} winProfit={winProfit}/></section><section className="panel"><h2>Latest picks</h2><PickList rows={rows.slice(0,5)} settle={settle} now={clock}/></section><BackupTools/></>}
 {tab==='Picks'&&<><section className="panel"><h2>Record a pick</h2><PickForm form={form} setForm={setForm} onSubmit={addPick} error={error} probability={probability} winProfit={winProfit}/></section><section className="panel"><div className="panelhead"><h2>Pick ledger</h2><button type="button" onClick={exportPicks}>Export CSV</button></div><PickList rows={rows} settle={settle} now={clock}/></section></>}
 {tab==='Sports Data'&&<SportsDataCenter/>}
 {tab==='DFS'&&<FantasyDFS/>}
 {tab==='Edge Lab'&&<EdgeLab/>}
 {tab==='Parlays'&&<MoneylineParlays/>}
 {tab==='Backtest'&&<BacktestDashboard/>}
 {tab==='Performance'&&<section className="panel"><h2>Performance</h2><div className="stats"><article><small>WINS</small><strong>{wins}</strong></article><article><small>LOSSES</small><strong>{losses}</strong></article><article><small>PUSHES</small><strong>{realSettled.filter(p=>p.status==='Push').length}</strong></article></div><p className="muted">Only picks you record are counted. Picks must be entered before the event starts. A small sample can be misleading; track results over time before judging any tier or strategy.</p><h3>By tier</h3><GroupTable rows={groupStats('tier')}/><h3>By sport</h3><GroupTable rows={groupStats('sport')}/><h3>By market</h3><GroupTable rows={groupStats('market')}/><p className="muted">ROI uses settled non-push stakes. Pushes are excluded from win-rate and ROI calculations. These are your recorded results, not a prediction of future performance.</p></section>}
 <footer>EDGEWISE v0.4.0 · Early build · Sports data panel added; backend hosting and AI prediction connection still pending</footer></main>
}
function PickForm({form,setForm,onSubmit,error,probability,winProfit}:{form:{event:string,sport:string,market:string,selection:string,odds:string,lineValue:string,tier:Tier,startsAt:string},setForm:(v:any)=>void,onSubmit:(e:React.FormEvent)=>void,error:string,probability:number|null,winProfit:number|null}){return <form className="form" onSubmit={onSubmit}><label>Event / matchup<input required value={form.event} onChange={e=>setForm({...form,event:e.target.value})} placeholder="Team A vs Team B"/></label><div className="two"><label>Sport<input value={form.sport} onChange={e=>setForm({...form,sport:e.target.value})}/></label><label>Market<input value={form.market} onChange={e=>setForm({...form,market:e.target.value})}/></label></div><label>Pick / selection<input required value={form.selection} onChange={e=>setForm({...form,selection:e.target.value})} placeholder="Team -3.5 / Over 44.5"/></label><label>Exact line (if applicable)<input value={form.lineValue} onChange={e=>setForm({...form,lineValue:e.target.value})} placeholder="e.g. -3.5, 44.5, or 22.5"/></label><div className="two"><label>American odds<input required value={form.odds} onChange={e=>setForm({...form,odds:e.target.value})} placeholder="-110 or +150"/></label><label>Tier<select value={form.tier} onChange={e=>setForm({...form,tier:e.target.value as Tier})}><option>Lean</option><option>Strong</option><option>Elite</option></select></label></div><label>Event start time<input required type="datetime-local" value={form.startsAt} onChange={e=>setForm({...form,startsAt:e.target.value})}/></label><p className="hint">Stake: <b>${stakes[form.tier]}</b>{probability!==null&&winProfit!==null?<> · Break-even probability: <b>{probability.toFixed(1)}%</b> · Profit if win: <b>${winProfit.toFixed(2)}</b></>:<> · Enter valid American odds to calculate payout.</>}</p>{error&&<p className="error">{error}</p>}<button className="primary">Save pick</button></form>}
function PickList({rows,settle,now}:{rows:Pick[],settle:(id:string,s:Pick['status'])=>void,now:number}){if(!rows.length)return <p className="muted">No picks yet. Add one above to start your record.</p>;return <div className="ledger">{rows.map(p=><article className="pick" key={p.id}><div className="picktop"><b>{p.event}</b><span className={'status '+p.status.toLowerCase()}>{p.status}</span></div><p>{p.selection} · {p.sport} / {p.market}{p.lineValue?` · Line ${p.lineValue}`:''}</p><small>{p.tier} · ${p.stake} · {p.odds} · Event: {new Date(p.startsAt).toLocaleString()}</small><br/><small>Recorded: {new Date(p.createdAt).toLocaleString()}</small>{p.status==='Pending'&&(now<new Date(p.startsAt).getTime()?<p className="hint">Result entry unlocks after the scheduled start time.</p>:<div className="actions"><button onClick={()=>settle(p.id,'Win')}>Win</button><button onClick={()=>settle(p.id,'Loss')}>Loss</button><button onClick={()=>settle(p.id,'Push')}>Push</button></div>)}</article>)}</div>}

function GroupTable({rows}:{rows:{name:string,total:number,w:number,l:number,push:number,rate:number,profit:number,roi:number}[]}){if(!rows.length)return <p className="muted">No settled picks in this category yet.</p>;return <div className="tablewrap"><table><thead><tr><th>Group</th><th>W-L-P</th><th>Win %</th><th>Net</th><th>ROI</th></tr></thead><tbody>{rows.map(r=><tr key={r.name}><td>{r.name}</td><td>{r.w}-{r.l}-{r.push}</td><td>{r.rate.toFixed(1)}%</td><td className={r.profit>=0?'positive':'negative'}>{r.profit>=0?'+':''}${r.profit.toFixed(2)}</td><td>{r.roi.toFixed(1)}%</td></tr>)}</tbody></table></div>}
