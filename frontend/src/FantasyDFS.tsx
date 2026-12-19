import { useMemo, useState } from 'react';

type Platform = 'DraftKings' | 'FanDuel';
type PlayerRow = {
  id: string;
  name: string;
  position: string;
  team: string;
  opponent: string;
  salary: number;
  points: number | null;
  pointsKind: 'projection' | 'average' | null;
  game: string;
};

function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (char === '"') {
      if (quoted && text[i + 1] === '"') { cell += '"'; i++; }
      else quoted = !quoted;
    } else if (char === ',' && !quoted) {
      row.push(cell.trim()); cell = '';
    } else if ((char === '\n' || char === '\r') && !quoted) {
      if (char === '\r' && text[i + 1] === '\n') i++;
      row.push(cell.trim()); cell = '';
      if (row.some(value => value !== '')) rows.push(row);
      row = [];
    } else cell += char;
  }
  row.push(cell.trim());
  if (row.some(value => value !== '')) rows.push(row);
  return rows;
}

function cleanHeader(value: string) {
  return value.toLowerCase().replace(/[^a-z0-9]/g, '');
}
function numberValue(value: string | undefined): number | null {
  if (!value) return null;
  const parsed = Number(value.replace(/[$,\s]/g, ''));
  return Number.isFinite(parsed) ? parsed : null;
}
function findColumn(headers: string[], aliases: string[]) {
  return headers.findIndex(header => aliases.includes(cleanHeader(header)));
}
function readPlayers(csv: string): PlayerRow[] {
  const rows = parseCsv(csv);
  if (rows.length < 2) throw new Error('The CSV needs a header row and at least one player row.');
  const headers = rows[0];
  const nameCol = findColumn(headers, ['name', 'player', 'nickname', 'playername', 'nameid']);
  const firstCol = findColumn(headers, ['firstname', 'first']);
  const lastCol = findColumn(headers, ['lastname', 'last']);
  const positionCol = findColumn(headers, ['position', 'rosterposition', 'rosterpos']);
  const salaryCol = findColumn(headers, ['salary', 'sal']);
  const teamCol = findColumn(headers, ['team', 'teamabbrev', 'teamname']);
  const opponentCol = findColumn(headers, ['opponent', 'opp']);
  const gameCol = findColumn(headers, ['game', 'gameinfo', 'matchup']);
  const idCol = findColumn(headers, ['id', 'playerid', 'dkid', 'fdid']);
  const projectionCol = findColumn(headers, ['projection', 'proj', 'projectedpoints', 'fptsprojection']);
  const averageCol = findColumn(headers, ['fppg', 'avgfppg', 'avgpointspergame', 'averagefantasypoints', 'fantasypoints']);
  if (salaryCol < 0) throw new Error('I could not find a Salary column. Use the original DraftKings or FanDuel salary CSV.');
  if (nameCol < 0 && (firstCol < 0 || lastCol < 0)) throw new Error('I could not identify player names. The file needs a Name/Nickname column or First Name and Last Name columns.');
  const pointsCol = projectionCol >= 0 ? projectionCol : averageCol;
  const pointsKind = projectionCol >= 0 ? 'projection' : averageCol >= 0 ? 'average' : null;
  const players = rows.slice(1).map((values, index) => {
    const name = nameCol >= 0 ? values[nameCol] : [values[firstCol], values[lastCol]].filter(Boolean).join(' ');
    const salary = numberValue(values[salaryCol]);
    if (!name || !salary || salary <= 0) return null;
    return {
      id: (idCol >= 0 ? values[idCol] : '') || name + '-' + index,
      name, position: positionCol >= 0 ? values[positionCol] || '—' : '—',
      team: teamCol >= 0 ? values[teamCol] || '—' : '—',
      opponent: opponentCol >= 0 ? values[opponentCol] || '—' : '—',
      salary, points: pointsCol >= 0 ? numberValue(values[pointsCol]) : null,
      pointsKind, game: gameCol >= 0 ? values[gameCol] || '' : ''
    } as PlayerRow;
  }).filter((player): player is PlayerRow => player !== null);
  if (!players.length) throw new Error('No usable player rows found. Check that player names and salaries are present.');
  return players;
}

export default function FantasyDFS() {
  const [platform, setPlatform] = useState<Platform>('DraftKings');
  const [players, setPlayers] = useState<PlayerRow[]>([]);
  const [fileName, setFileName] = useState('');
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [position, setPosition] = useState('All');
  const [sort, setSort] = useState<'salary' | 'value' | 'name'>('salary');
  const [salaryCap, setSalaryCap] = useState(50000);

  async function importFile(file?: File) {
    if (!file) return;
    setError('');
    try {
      const parsed = readPlayers(await file.text());
      setPlayers(parsed);
      setFileName(file.name);
      setSearch('');
      setPosition('All');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not read this CSV file.');
    }
  }

  const positions = useMemo(() => ['All', ...Array.from(new Set(players.flatMap(player => player.position.split('/').map(p => p.trim()).filter(Boolean)))).sort()], [players]);
  const filtered = useMemo(() => players.filter(player =>
    (position === 'All' || player.position.split('/').map(p => p.trim()).includes(position)) &&
    (player.name + ' ' + player.team + ' ' + player.opponent).toLowerCase().includes(search.toLowerCase())
  ).sort((a, b) => sort === 'name' ? a.name.localeCompare(b.name) : sort === 'value' ? ((b.points ?? -1) / (b.salary / 1000)) - ((a.points ?? -1) / (a.salary / 1000)) : b.salary - a.salary), [players, position, search, sort]);
  const averageCount = players.filter(player => player.points !== null).length;
  const pointLabel = players.find(player => player.pointsKind)?.pointsKind === 'projection' ? 'Imported projection' : 'Imported fantasy average';

  return <div className="dfs-panel">
    <section className="panel">
      <h2>NFL DFS salary lab</h2>
      <p className="muted">Import a salary CSV you download from DraftKings or FanDuel. The file stays in this browser; no paid data feed is required.</p>
      <div className="category-switch">
        <button className={platform === 'DraftKings' ? 'active' : ''} onClick={() => { setPlatform('DraftKings'); setSalaryCap(50000); }}>DraftKings</button>
        <button className={platform === 'FanDuel' ? 'active' : ''} onClick={() => { setPlatform('FanDuel'); setSalaryCap(60000); }}>FanDuel</button>
      </div>
      <label className="dfs-upload">Choose {platform} salary CSV
        <input type="file" accept=".csv,text/csv" onChange={event => importFile(event.target.files?.[0])}/>
      </label>
      {fileName && <p className="hint">Loaded: <b>{fileName}</b> · {players.length} player rows · {platform}</p>}
      {error && <p className="error">{error}</p>}
      <p className="smallnote muted">Supported common fields include player name or first/last name, position, salary, team, opponent, and optional FPPG or projection columns. Salary-file formats can vary by contest.</p>
    </section>
    {players.length > 0 && <>
      <section className="stats">
        <article><small>PLAYER ROWS</small><strong>{players.length}</strong></article>
        <article><small>WITH POINT DATA</small><strong>{averageCount}</strong></article>
        <article><small>PLATFORM CAP</small><strong>${salaryCap.toLocaleString()}</strong></article>
      </section>
      <section className="panel">
        <h2>Player pool</h2>
        <div className="dfs-controls">
          <label>Search player / team<input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search players"/></label>
          <label>Position<select value={position} onChange={event => setPosition(event.target.value)}>{positions.map(value => <option key={value}>{value}</option>)}</select></label>
          <label>Sort<select value={sort} onChange={event => setSort(event.target.value as typeof sort)}><option value="salary">Salary: high to low</option><option value="value">Points per $1k</option><option value="name">Player name</option></select></label>
          <label>Salary cap<input type="number" min="1" step="100" value={salaryCap} onChange={event => setSalaryCap(Math.max(1, Number(event.target.value) || 1))}/></label>
        </div>
        <div className="tablewrap"><table>
          <thead><tr><th>Player</th><th>Pos</th><th>Team</th><th>Opp</th><th>Salary</th><th>{pointLabel}</th><th>Pts / $1k</th></tr></thead>
          <tbody>{filtered.map(player => <tr key={player.id}>
            <td>{player.name}</td><td>{player.position}</td><td>{player.team}</td><td>{player.opponent}</td>
            <td>${player.salary.toLocaleString()}</td><td>{player.points === null ? '—' : player.points.toFixed(2)}</td>
            <td>{player.points === null ? '—' : (player.points / (player.salary / 1000)).toFixed(2)}</td>
          </tr>)}</tbody>
        </table></div>
        <p className="smallnote muted">Points per $1,000 uses only the points value present in your uploaded file. It is not an Edgewise projection or a proven DFS edge. A salary-only file will correctly show no points value.</p>
      </section>
    </>}
  </div>;
}
