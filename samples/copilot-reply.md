許容値を材料ごとに変えられるようにしました。

```python
# pipeline/stress.py
class StressModel:
    """曲げ応力を求め、許容値と比べる。"""

    # 安全率を掛けて応力を求める
    def calc_stress(self, case, safety=1.5):
        if case["section"] <= 0:
            raise ValueError("断面係数が0以下です")
        return case["moment"] / case["section"] * safety
```

C++側も合わせます。

```cpp
// solver/src/beam.cpp
// 曲げ応力 = モーメント / 断面係数 * 安全率
double BeamSolver::stress(const Case& c) const {
    if (c.section <= 0.0) {
        return 0.0;
    }
    return c.moment / c.section * 1.5;
}
```

```jsx
// web/src/App.jsx
  async function handleRun() {
    setBusy(true);
    try {
      await fetch('/api/run', { method: 'POST' });
      await refresh();
    } finally {
      setBusy(false);
    }
  }
```

```css
/* web/src/app.css */
.ng {
  color: #a51d1d;
  font-weight: 700;
}
```

```bash
python main.py data/beam.csv
```
