import express from 'express';
import { readFile } from 'node:fs/promises';
import { execFile } from 'node:child_process';

const app = express();
app.use(express.json());

// 計算結果のCSVを読み、画面で扱える形に直す
async function loadReport() {
  const text = await readFile('../report.csv', 'utf-8');
  const rows = text.trim().split('\n').slice(1);
  return rows.map((row) => {
    const [node, stress, status] = row.split(',');
    return { node: Number(node), stress: Number(stress), status };
  });
}

app.get('/api/results', async (req, res) => {
  res.json(await loadReport());
});

app.post('/api/run', (req, res) => {
  execFile('python', ['../main.py', '../data/beam.csv'], (error) => {
    if (error) {
      res.status(500).json({ message: error.message });
      return;
    }
    res.json({ ok: true });
  });
});

app.listen(3000);
