import React, { useEffect, useState } from 'react';
import ResultTable from './ResultTable.jsx';

// 画面全体。計算の実行と結果の表示を行う
export default function App() {
  const [rows, setRows] = useState([]);
  const [busy, setBusy] = useState(false);

  async function refresh() {
    const res = await fetch('/api/results');
    setRows(await res.json());
  }

  async function handleRun() {
    setBusy(true);
    await fetch('/api/run', { method: 'POST' });
    await refresh();
    setBusy(false);
  }

  useEffect(() => {
    refresh();
  }, []);

  return (
    <main className="page">
      <h1>応力ビューア</h1>
      <button onClick={handleRun} disabled={busy}>計算する</button>
      <ResultTable rows={rows} />
    </main>
  );
}
