"""Time-domain metrics for one EPC inside a physically marked observation zone.

Times are seconds from the start marker. No-read periods are observations at
the reader, not measurements of the exact time an RF link ceased to exist.
"""
import math
import statistics
from collections import defaultdict


def continuity_metrics(readings, polls, duration_s, gap_threshold_s):
    if duration_s <= 0 or gap_threshold_s <= 0:
        raise ValueError("Duration and read-gap threshold must be positive")
    records = [r for r in readings if r.get("elapsed_s") is not None
               and math.isfinite(float(r["elapsed_s"]))
               and 0 <= float(r["elapsed_s"]) <= duration_s]
    times = sorted(set(float(r["elapsed_s"]) for r in records))
    gaps = [b - a for a, b in zip(times, times[1:])]
    interruptions = [g for g in gaps if g >= gap_threshold_s]
    boundaries = [times[0], duration_s - times[-1]] if times else [duration_s]
    by_antenna = defaultdict(list)
    bins = defaultdict(list)
    for r in records:
        value = r.get("rssi")
        if value is not None and math.isfinite(float(value)):
            value = float(value)
            by_antenna[str(r.get("antenna"))].append(value)
            position_bin = min(4, int(float(r["elapsed_s"]) / duration_s * 5))
            bins[(str(r.get("antenna")), position_bin)].append(value)
    antenna_std = {a: round(statistics.stdev(v), 3) if len(v) >= 2 else None
                   for a, v in by_antenna.items()}
    # Pooled within-bin variance removes antenna offsets and part of the pass
    # profile. It is descriptive variation, not an isolated RF noise estimate.
    degrees = sum(len(v) - 1 for v in bins.values() if len(v) >= 2)
    ss = sum(sum((x - statistics.fmean(v)) ** 2 for x in v)
             for v in bins.values() if len(v) >= 2)
    valid_polls = [p for p in polls if 0 <= p["start_s"] <= p["end_s"] <= duration_s]
    cadence = defaultdict(list)
    for p in valid_polls:
        cadence[str(p.get("antenna"))].append(p["end_s"])
    cadence = {a: round(statistics.median(b - a0 for a0, b in zip(sorted(v), sorted(v)[1:])), 4)
               for a, v in cadence.items() if len(v) >= 2}
    return {
        "timing_available": bool(records or valid_polls),
        "no_reads": not times,
        "internal_gap_count": len(interruptions),
        "internal_gap_total_s": round(sum(interruptions), 4),
        "max_internal_gap_s": round(max(gaps, default=0), 4) if times else None,
        "leading_no_read_s": round(boundaries[0], 4),
        "trailing_no_read_s": round(boundaries[-1], 4),
        "max_no_read_s": round(max(gaps + boundaries), 4),
        "poll_count": len(valid_polls),
        "median_query_interval_by_antenna_s": cadence,
        "missed_polls": sum(not p.get("hit", False) for p in valid_polls),
        "poll_read_rate": round(sum(bool(p.get("hit")) for p in valid_polls) / len(valid_polls), 4) if valid_polls else None,
        "poll_median_duration_s": round(statistics.median(p["end_s"] - p["start_s"] for p in valid_polls), 4) if valid_polls else None,
        "rssi_stddev_by_antenna": antenna_std,
        "within_bin_stddev": round(math.sqrt(ss / degrees), 3) if degrees else None,
        "within_bin_degrees_of_freedom": degrees,
        "trace": [[round(float(r["elapsed_s"]), 4), r.get("rssi"), r.get("antenna")] for r in records],
    }

