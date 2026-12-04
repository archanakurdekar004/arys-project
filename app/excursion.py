"""S = 7115. Pure functions: temperature-excursion detection for a delivery record."""
from dataclasses import dataclass, asdict

LO, HI = 2.0, 8.0


@dataclass
class Excursion:
    start_ts_s: float
    end_ts_s: float
    duration_s: float
    kind: str          # "high" | "low"
    peak: float


def find_excursions(samples, min_duration_s=600.0, max_gap_s=60.0, lo=LO, hi=HI):
    """samples: iterable of (ts_s, temp) sorted by ts_s; None temps are skipped.

    An excursion is a run of consecutive out-of-range samples lasting at least
    min_duration_s. A gap larger than max_gap_s ends the run: we do not guess
    what happened during missing data. Returns (excursions, coverage_info).
    """
    pts = [(t, v) for t, v in samples if v is not None]
    out, run = [], None

    def close():
        nonlocal run
        if run and (run["last"] - run["start"]) >= min_duration_s:
            out.append(Excursion(run["start"], run["last"], run["last"] - run["start"],
                                 run["kind"], run["peak"]))
        run = None

    prev_t, gaps = None, 0
    for t, v in pts:
        if prev_t is not None and t - prev_t > max_gap_s:
            gaps += 1
            close()
        kind = "high" if v > hi else "low" if v < lo else None
        if kind is None:
            close()
        elif run and run["kind"] == kind:
            run["last"] = t
            run["peak"] = max(run["peak"], v) if kind == "high" else min(run["peak"], v)
        else:
            close()
            run = {"start": t, "last": t, "kind": kind, "peak": v}
        prev_t = t
    close()
    span = (pts[-1][0] - pts[0][0]) if len(pts) > 1 else 0.0
    return out, {"samples": len(pts), "gaps_over_limit": gaps, "span_s": span}


def to_dicts(excs):
    return [asdict(e) for e in excs]
