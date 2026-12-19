"""Reproducible, unpaced, one-frame-in-flight NVENC benchmark."""
import csv
import json
import math
import statistics
import subprocess

from sdk import LOCAL, ROOT


def quantiles(values):
    a = sorted(values)
    if not a:
        return {}
    return {f"p{p}_ms": round(a[math.ceil(len(a) * p / 100) - 1], 4) for p in (50, 90, 95, 99)}


def run():
    exe = LOCAL / "bin/nvprobe.exe"
    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    result = []
    for w, h, mbps in [(2244, 1008, 40), (2992, 1344, 60)]:
        for codec in ["h264", "hevc", "av1"]:
            rows = []
            for trial in range(3):
                proc = subprocess.run([exe, codec, str(w), str(h), str(mbps), "600"],
                                      stdout=subprocess.PIPE, text=True, timeout=60, check=True)
                frames = list(csv.DictReader(proc.stdout.splitlines()))
                if len(frames) != 600 or statistics.median(int(f["bytes"]) for f in frames) < 1000:
                    raise RuntimeError("Missing frames or unexpectedly small bitstreams")
                rows.extend(dict(run=trial + 1, frame=i + 1, **f) for i, f in enumerate(frames))
            times = [float(f["ms"]) for f in rows]
            row = dict(codec=codec, width=w, height=h, target_mbps=mbps, frames=len(times),
                       **quantiles(times), max_ms=max(times),
                       over_8_33_ms=sum(t > 1000 / 120 for t in times),
                       payload_mbps_at_120=round(sum(int(f["bytes"]) for f in rows)*8*120/len(times)/1e6, 2))
            print(row, flush=True)
            result.append(row)
            with (out / f"{codec}-{w}.csv").open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
                writer.writeheader()
                writer.writerows(rows)
    (out / "nvenc.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    run()
