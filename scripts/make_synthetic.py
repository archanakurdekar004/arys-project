"""S = 7115. SYNTHETIC stand-in with the same columns/shape as the real dataset (for tests and dry runs only).
Replace with your real CSV for every number you report."""
import numpy as np, pandas as pd
rng = np.random.default_rng(7115)
rows = []
for c in range(1, 41):
    n = 12 * 360
    ts = np.arange(n) * 10.0
    temp = 5 + 0.8 * np.sin(ts / 900) + rng.normal(0, 0.15, n)
    door = (rng.random(n) < 0.01).astype(int)
    temp = temp + door * 0.6
    if c % 7 == 0:                                   # a real excursion: 20 min above 8 C
        temp[1500:1620] = 8.8 + rng.normal(0, 0.1, 120)
    comp = (temp > 5).astype(int)
    soc = np.linspace(100, 35, n) + rng.normal(0, 0.1, n)
    df = pd.DataFrame(dict(cart_id=f"C{c:02d}", ts_s=ts, cabin_temp=temp.round(2), door=door,
                           compressor=comp, soc_pct=soc.round(1)))
    df.loc[rng.choice(n, 3, replace=False), "cabin_temp"] = np.nan      # sensor dropouts
    rows.append(df)
df = pd.concat(rows, ignore_index=True)
dup = df.sample(718, random_state=1)                 # replayed rows, like the real file's +718
df = pd.concat([df, dup]).sort_values(["cart_id", "ts_s"], kind="stable").reset_index(drop=True)
df.to_csv("data/synthetic_7115.csv", index=False)
print(len(df), "rows")
