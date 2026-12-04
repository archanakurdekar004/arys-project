"""S = 7115. Reproducible INR cost model for Option A (100 vs 2,000 carts) in AWS ap-south-1 + ap-south-2 DR."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USD_INR = 93.0
HOURS_MO = 730.0
RECS_PER_CART_MO = 259_200
B = 277  # 180 + (7115 % 121)


def compute():
    raw_bytes_cart_mo = RECS_PER_CART_MO * B
    raw_gb_cart_mo = raw_bytes_cart_mo / 1e9  # decimal GB

    # 100 carts (Single-AZ RDS, 1x t4g.small, ALB, 20 GB gp3, S3 + DR, 10 GB egress)
    c100 = {
        "compute_ec2_t4g_small": 1 * 0.0112 * HOURS_MO,
        "rds_db_t4g_small_single_az": 0.0325 * HOURS_MO + 20 * 0.0912,
        "alb_base_plus_1_lcu": (0.0239 + 0.008) * HOURS_MO,
        "s3_parquet_1yr_plus_hyderabad_dr": (22 * 0.025 * 2) + (1.8 * 0.08) + 2.0,
        "egress_and_monitoring": (10 * 0.1093) + 5.0,
    }
    # 2,000 carts (Multi-AZ RDS db.t4g.medium, 2x t4g.medium, ALB + 2 LCU, 150 GB gp3, S3 1yr + DR, 100 GB egress)
    # 1 year raw = 2,000 * 12 * 0.0718 GB = 1,723 GB -> ~431 GB Parquet+Zstd (4x)
    c2000 = {
        "compute_ec2_2x_t4g_medium": 2 * 0.0224 * HOURS_MO,
        "rds_db_t4g_medium_multi_az_plus_150gb": (2 * 0.065 * HOURS_MO) + (150 * 0.0912) + 5.0,
        "alb_base_plus_2_lcu": (0.0239 + 2 * 0.008) * HOURS_MO,
        "s3_parquet_1yr_plus_hyderabad_dr": (431 * 0.025 * 2) + (36.0 * 0.08) + 1.5,
        "egress_and_monitoring": (100 * 0.1093) + 15.0,
    }

    def summarize(carts, items_usd, sim_inr_per_cart=30.0):
        cloud_usd = sum(items_usd.values())
        cloud_inr = cloud_usd * USD_INR
        cloud_inr_gst = cloud_inr * 1.18
        sim_inr = carts * sim_inr_per_cart
        total_inr = cloud_inr_gst + sim_inr
        return {
            "carts": carts,
            "raw_gb_per_month": round(carts * raw_gb_cart_mo, 2),
            "items_usd": {k: round(v, 2) for k, v in items_usd.items()},
            "items_inr": {k: round(v * USD_INR, 0) for k, v in items_usd.items()},
            "cloud_usd_mo": round(cloud_usd, 2),
            "cloud_inr_mo_pre_gst": round(cloud_inr, 0),
            "cloud_inr_per_cart_pre_gst": round(cloud_inr / carts, 2),
            "cloud_inr_mo_incl_18pct_gst": round(cloud_inr_gst, 0),
            "cloud_inr_per_cart_incl_gst": round(cloud_inr_gst / carts, 2),
            "m2m_sim_inr_per_cart": sim_inr_per_cart,
            "total_tco_inr_mo": round(total_inr, 0),
            "total_tco_inr_per_cart": round(total_inr / carts, 2),
            "target_inr_per_cart": 60.0,
        }

    res = {
        "usd_inr_rate": USD_INR,
        "raw_mb_per_cart_month": round(raw_bytes_cart_mo / 1e6, 2),
        "scale_100": summarize(100, c100),
        "scale_2000": summarize(2000, c2000),
    }
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "cost_model.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    compute()
