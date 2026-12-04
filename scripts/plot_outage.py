"""S = 7115. Buffer fill vs time for the traced cart: the 'it survives D hours' evidence."""
import pandas as pd, matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
D = 2 + (7115 % 7); B = 180 + (7115 % 121)
t = pd.read_csv("results/buffer_trace.csv")
fig, ax = plt.subplots(figsize=(8, 3.6))
ax.plot(t.ts_s / 3600, t.unacked_records, lw=1.6)
ax.axvspan(3, 3 + D, alpha=0.15, label=f"link down ({D} h)")
ax.axhline(D * 360, ls="--", lw=1, c="gray", label=f"{D*360} records = D x 360/h")
ax.set(xlabel="device time (h)", ylabel="unacked records in buffer",
       title=f"S=7115  cart {t.cart_id.iloc[0]}: backlog during outage and drain (B={B} B)")
ax.legend(); fig.tight_layout(); fig.savefig("results/outage_buffer.png", dpi=150)
print("peak backlog:", int(t.unacked_records.max()), "records;", int(t.unacked_bytes.max()), "bytes in log")
