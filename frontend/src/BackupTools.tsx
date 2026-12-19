import { useRef, useState } from 'react';

type Backup = {
  format: 'edgewise-backup';
  version: 1;
  exportedAt: string;
  bankroll: number;
  picks: unknown[];
  parlays: unknown[];
};

const keys = {
  bankroll: 'ew-bankroll',
  picks: 'ew-picks',
  parlays: 'ew-moneyline-parlays',
};

function readArray(key: string): unknown[] {
  try {
    const value = JSON.parse(localStorage.getItem(key) || '[]');
    return Array.isArray(value) ? value : [];
  } catch {
    return [];
  }
}

export default function BackupTools() {
  const input = useRef<HTMLInputElement>(null);
  const [message, setMessage] = useState('');

  function exportBackup() {
    const parsedBankroll = Number(localStorage.getItem(keys.bankroll) || 1000);
    const backup: Backup = {
      format: 'edgewise-backup',
      version: 1,
      exportedAt: new Date().toISOString(),
      bankroll: Number.isFinite(parsedBankroll) && parsedBankroll >= 0 ? parsedBankroll : 1000,
      picks: readArray(keys.picks),
      parlays: readArray(keys.parlays),
    };
    const blob = new Blob([JSON.stringify(backup, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `edgewise-backup-${new Date().toISOString().slice(0, 10)}.json`;
    link.click();
    URL.revokeObjectURL(url);
    setMessage('Backup file created. Keep it somewhere safe.');
  }

  async function importBackup(file?: File) {
    if (!file) return;
    setMessage('');
    try {
      const data = JSON.parse(await file.text()) as Partial<Backup>;
      if (
        data.format !== 'edgewise-backup' ||
        data.version !== 1 ||
        typeof data.bankroll !== 'number' ||
        !Number.isFinite(data.bankroll) ||
        data.bankroll < 0 ||
        !Array.isArray(data.picks) ||
        !Array.isArray(data.parlays)
      ) {
        throw new Error('That file is not a valid Edgewise backup.');
      }
      if (!window.confirm('Restore this backup? It will replace the picks, parlays, and bankroll currently saved on this device.')) return;
      localStorage.setItem(keys.bankroll, String(data.bankroll));
      localStorage.setItem(keys.picks, JSON.stringify(data.picks));
      localStorage.setItem(keys.parlays, JSON.stringify(data.parlays));
      setMessage('Backup restored. Reloading your app…');
      window.location.reload();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Could not read that backup file.');
    } finally {
      if (input.current) input.current.value = '';
    }
  }

  return <section className="panel">
    <h2>Backup & restore</h2>
    <p className="muted smallnote">Your picks and parlays are currently saved only in this browser. Make a backup regularly so you can restore them if you change phones or clear browser data.</p>
    <div className="backup-actions">
      <button type="button" onClick={exportBackup}>Download full backup</button>
      <button type="button" onClick={() => input.current?.click()}>Restore from backup</button>
      <input ref={input} type="file" accept="application/json,.json" aria-label="Choose Edgewise backup file" hidden onChange={event => void importBackup(event.target.files?.[0])}/>
    </div>
    {message && <p className="hint" role="status">{message}</p>}
  </section>;
}
