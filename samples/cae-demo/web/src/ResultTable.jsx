import React from 'react';

// 結果を表にする。NGの行は赤くする
export default function ResultTable({ rows }) {
  if (rows.length === 0) {
    return <p>まだ結果がありません</p>;
  }
  return (
    <table>
      <tbody>
        {rows.map((r) => (
          <tr key={r.node} className={r.status === 'NG' ? 'ng' : ''}>
            <td>{r.node}</td>
            <td>{r.stress.toFixed(1)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
