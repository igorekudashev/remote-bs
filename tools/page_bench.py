"""Measure anonymous page faults in a disposable, offline WHPX guest."""
import hashlib
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
import time

from sdk import ROOT, LOCAL, SDK

sys.path[:0] = [str(ROOT), str(LOCAL/"streamdeps")]
import guest
import compat
from stream.lineage import machine


def summarize(rows):
    if len(rows) != 4*36 or any(len(row) != 10 for row in rows):
        raise ValueError("Incomplete memory test")
    data = []
    for fill in (0, 1):
        for huge in (0, 1):
            group = [r for r in rows if r[0] >= 0 and r[1:3] == [fill, huge]]
            if [r[0] for r in group] != list(range(32)):
                raise ValueError("Missing or repeated trial")
            times = sorted(r[3]/1e6 for r in group)
            worst = max(group, key=lambda row:row[3])
            data.append(dict(fill=fill, huge=huge, n=len(group),
                             faults=statistics.median(r[5] for r in group), maj=sum(r[6] for r in group),
                             p50_ms=round(statistics.median(times), 4),
                             cpu_p50_ms=round(statistics.median(r[7] for r in group)/1e6, 4),
                             worst_cpu_ms=round(worst[7]/1e6, 4), worst_switches=worst[8]+worst[9],
                             p95_ms=round(times[math.ceil(.95*len(times))-1], 4), max_ms=round(times[-1], 4)))
    return data


def main():
    directory = LOCAL/"logs"/time.strftime("page-%Y%m%d-%H%M%S")
    directory.mkdir()
    clang = SDK/"ndk/30.0.16248370/toolchains/llvm/prebuilt/windows-x86_64/bin/clang.exe"
    binary = directory/"page_bench"
    subprocess.run([clang, "--target=x86_64-linux-android30", "-O2", "-Wall", "-Werror",
                    Path(__file__).with_suffix(".c"), "-o", binary], check=True)
    with machine(directory, whpx=True, window=True, gpu=True, cores=8, panel_hz=240,
                 size=(2244,1008), audio=False, performance=True, saved=False):
        if (guest._target.get() != guest.WHPX_ENDPOINT or
                guest.shell("getprop ro.product.device").strip() != "virtio_x86_64" or
                guest.shell("pidof "+compat.PACKAGE, check=False).strip()):
            raise RuntimeError("Expected idle temporary WHPX")
        dest = "/data/local/tmp/page_bench"
        guest.adb("push", binary, dest)
        if guest.shell("sha256sum "+dest).split()[0] != hashlib.sha256(binary.read_bytes()).hexdigest():
            raise RuntimeError("Guest executable mismatch")
        policy = guest.shell("cat /sys/kernel/mm/transparent_hugepage/enabled").strip()
        guest.shell("chmod 700 "+dest)
        for phase in ("page", "settled"):
            if phase == "settled":
                time.sleep(15)
            raw = guest.shell(dest, timeout=30)
            rows = [list(map(int, line.split())) for line in raw.splitlines() if line.strip()]
            data = summarize(rows)
            (directory/(phase+".json")).write_text(json.dumps(dict(policy=policy, runs=data, raw=rows)))
            print(directory.name, phase, policy, data)


if __name__ == "__main__":
    main()

