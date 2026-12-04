"""S = 7115. First look at the dataset: shape, duplicates, ordering, gaps, dtypes. Usage: python scripts/explore.py <csv>"""
import sys
import pandas as pd
df = pd.read_csv(sys.argv[1])
exp = 40 * 12 * 360
print(f"rows={len(df)} expected={exp} extra={len(df)-exp}")
print(df.dtypes.to_string(), "\n")
print("carts:", df.cart_id.nunique(), "| NaN per column:\n", df.isna().sum().to_string(), "\n")
dup_key = df.duplicated(["cart_id", "ts_s"], keep=False)
print("rows sharing (cart_id, ts_s):", int(dup_key.sum()),
      "| exact full-row duplicates:", int(df.duplicated(keep="first").sum()))
print("same key, DIFFERENT values:", int((df[dup_key].drop_duplicates().duplicated(["cart_id", "ts_s"], keep=False)).sum()))
mono = df.groupby("cart_id").ts_s.apply(lambda s: bool(s.is_monotonic_increasing))
print("carts with non-monotonic ts_s:", list(mono[~mono].index))
d = df.groupby("cart_id").ts_s.diff()
print("\nts_s step counts (top):\n", d.round(1).value_counts().head(8).to_string())
print("\nbackwards jumps:", int((d < 0).sum()), "| gaps > 60 s:", int((d > 60).sum()))
for c in ("door", "compressor"):
    print(f"\n{c} values:", df[c].value_counts(dropna=False).head(6).to_dict())
print("\ncabin_temp:", df.cabin_temp.describe().round(2).to_dict())
print("soc_pct   :", df.soc_pct.describe().round(2).to_dict())

# ---- where are the oddities? (S = 7115) ----
print("\n--- per-cart structure ---")
g = df.drop_duplicates().groupby("cart_id").ts_s.agg(["count", "min", "max"])
print("unique rows per cart: min", int(g["count"].min()), "max", int(g["count"].max()),
      "| carts != 4320:", g[g["count"] != 4320]["count"].to_dict())
print("carts whose last ts_s != 43190:", g[g["max"] != 43190]["max"].to_dict())
big = df.assign(step=d)[d > 60]
print("\nstep > 60 s (cart, ts_s after the step, step):\n", big[["cart_id", "ts_s", "step"]].to_string())
adj = int((df.drop(columns=[]) .eq(df.shift()).all(axis=1)).sum())
print("\nexact duplicates that are IMMEDIATELY adjacent to their original:", adj, "of", int(df.duplicated().sum()))
print("duplicates per cart (top 5):", df[df.duplicated()].cart_id.value_counts().head(5).to_dict())
print("\ncarts by max cabin_temp (top 5):\n", df.groupby("cart_id").cabin_temp.max().nlargest(5).round(2).to_string())
print("rows with cabin_temp > 8:", int((df.cabin_temp > 8).sum()), "| < 2:", int((df.cabin_temp < 2).sum()))
