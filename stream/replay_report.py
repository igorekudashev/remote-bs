"""Compare two sets of matching SurfaceFlinger probes without mixing segment boundaries."""
import argparse
import json
from pathlib import Path


def summarize(gaps):
    values = sorted(gaps)
    if not values or values[0] <= 0:
        raise ValueError("Missing or non-monotonic timestamps")
    seconds = sum(values) / 1e9
    stats = dict(intervals=len(values), seconds=round(seconds, 4), fps=round(len(values)/seconds, 2))
    for label, q in (("p50", .5), ("p95", .95), ("p99", .99), ("p999", .999)):
        stats[label+"_ms"] = round(values[int(q*len(values))] / 1e6, 4)
    stats["max_ms"] = round(values[-1]/1e6, 4)
    for label, threshold in (("16_67ms", 10**9//60), ("21ms", 21000000), ("33_33ms", 10**9//30)):
        count = sum(x > threshold for x in values)
        stats["over_"+label] = count
        stats["over_"+label+"_per_min"] = round(count*60/seconds, 2)
    return stats


def segments(folder, first, last):
    found = {}
    for path in sorted(folder.glob("*.json")):
        record = json.loads(path.read_text())
        index = record["index"]
        if not first <= index <= last:
            continue
        if index in found or record["gap"] or record["mode"] not in ("a", "b"):
            raise ValueError(f"Unusable segment {path}")
        found[index] = record
    if set(found) != set(range(first, last+1)):
        raise ValueError(f"Incomplete segment range in {folder}")
    return found


def compare(left, right, first, last):
    if first < 0 or first > last:
        raise ValueError("Invalid range")
    runs = [segments(folder, first, last) for folder in (left, right)]
    masks, paired = {}, []
    all_gaps = {"a": [], "b": []}
    for index in range(first, last+1):
        pair = {}
        for number, run in enumerate(runs, 1):
            segment = run[index]
            mode, mask = segment["mode"], segment["mask"]
            if mode in pair or masks.setdefault(mode, mask) != mask:
                raise ValueError(f"Unpaired CPU settings at {index}")
            timestamps = sorted(map(int, segment["frames"]))
            gaps = [b-a for a, b in zip(timestamps, timestamps[1:])]
            all_gaps[mode].extend(gaps)
            pair[mode] = dict(run=number, first=segment["first"], last=segment["last"], **summarize(gaps))
        paired.append(dict(index=index, **pair))
    if masks["a"] == masks["b"]:
        raise ValueError("Identical masks")
    return dict(masks=masks, pairs=paired, totals={k:summarize(v) for k,v in all_gaps.items()},
                b_wins=dict(fps=sum(r["b"]["fps"] > r["a"]["fps"] for r in paired),
                            p99=sum(r["b"]["p99_ms"] < r["a"]["p99_ms"] for r in paired),
                            over_21ms_per_min=sum(r["b"]["over_21ms_per_min"] <
                                                  r["a"]["over_21ms_per_min"] for r in paired)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    parser.add_argument("--first", type=int, required=True)
    parser.add_argument("--last", type=int, required=True)
    print(json.dumps(compare(**vars(parser.parse_args())), indent=2))

