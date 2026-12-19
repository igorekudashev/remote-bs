"""Deduplicate the overlapping SurfaceFlinger windows from an offline compat run."""
import argparse
import csv
import json
from pathlib import Path
import re
from compat import present_times, summary, PACKAGE


def aggregate(text):
    blocks = re.split(r"(?m)^(?:(?:\d+(?:\.\d+)?) )?([^\n]*SurfaceView\[com\.supercell\.brawlstars/[^\n]*\(BLAST\)#\d+)\s*$", text)
    series = {}
    for layer, body in zip(blocks[1::2], blocks[2::2]):
        window = present_times(body)
        if not window:
            continue
        row = series.setdefault(layer, dict(stamps=set(), gaps=0, windows=0))
        if row["stamps"] and not row["stamps"].intersection(window):
            row["gaps"] += 1
        row["stamps"].update(window)
        row["windows"] += 1
    return series


def save(logdir, dest):
    samples = [(d.name, d/"presents.txt") for d in sorted(logdir.iterdir()) if d.name.isdecimal()]
    if (logdir/"after-2.txt").exists():
        samples.append(("post_dialog", logdir/"after-2.txt"))
    report = []
    with dest.with_suffix(".csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["observation", "layer", "actual_present_ns"])
        for name, path in samples:
            if not path.is_file():
                continue
            log = path.parent / "logcat.txt"
            anr = ("ANR in " + PACKAGE in log.read_text(encoding="utf-8")) if log.exists() else None
            for layer, data in aggregate(path.read_text(encoding="utf-8")).items():
                stamps = data.pop("stamps")
                writer.writerows((name, layer, stamp) for stamp in sorted(stamps))
                report.append(dict(observation=name, layer=layer, anr_in_log=anr, **data,
                                   continuous_window=summary(stamps) if not data["gaps"] else None))
    if not report:
        raise ValueError("No matching game layer")
    dest.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logdir", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    save(args.logdir, args.dest)
