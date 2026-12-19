"""Use the same signed ARM64-only workload in private VMs, with no game or network."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import time

from sdk import ROOT,LOCAL
sys.path[:0]=[str(ROOT),str(LOCAL/"streamdeps")]
import compat
import guest
from measure import quantiles
from stream.lineage import machine

PACKAGE="dev.local.armwork"
APK=LOCAL/"control/cpu/armwork.apk"
REFERENCE="50df4c060a2be4322edccf0063c8191fc30a65420d2b82abb2da01697a3a8f88"


def parse(text):
    rows=[list(map(int,line.split())) for line in text.splitlines() if re.fullmatch(r"\d+(?: \d+){5}",line)]
    if [r[0] for r in rows]!=list(range(90)) or len(set(r[-1] for r in rows))!=90:
        raise ValueError(f"Incomplete workload ({len(rows)} samples)")
    if any(v<=0 or v>5_000_000_000 for r in rows for v in r[1:3]):
        raise ValueError("Invalid clock")
    series=["scalar_ms","neon_ms","scalar_thread_ms","neon_thread_ms"]
    result=dict(samples=80,discarded=10,outputs=[r[-1] for r in rows])
    for i,name in enumerate(series,1):
        values=[r[i] for r in rows[10:]]
        result[name]=quantiles([v/1e6 for v in values]) if min(values)>0 and max(values)<=5_000_000_000 else {}
    result["measured_ns"]=[r[1:-1] for r in rows[10:]]
    return result


def trial():
    if guest._target.get() not in [(5053,"127.0.0.1:5656"),(5049,"emulator-5582")]:
        raise RuntimeError("Not a local test VM")
    if guest.shell("pidof "+compat.PACKAGE,check=False):
        raise RuntimeError("Unexpected running game")
    guest.adb("logcat","-c")
    guest.shell("am start -S -n "+PACKAGE+"/android.app.NativeActivity")
    time.sleep(6)
    for _ in range(12):
        log=guest.adb("logcat","-d","-v","raw","-s","ArmWork:I")
        if re.search("^89 ",log,re.M):
            return parse(log)
        if not guest.shell("pidof "+PACKAGE,check=False):
            break
        time.sleep(2)
    raise RuntimeError("Missing complete ArmWork output")


@contextmanager
def target(name,folder):
    if name in ("tcg","tcg-pcores"):
        folder.mkdir(parents=True)
        with machine(folder,gpu=True,window=True,size=(1496,672),audio=True,cores=6,
                     performance=name=="tcg-pcores"):
            yield
    else:
        with guest.boot(name,folder):
            yield


def run(name,repetitions):
    folder=LOCAL/"logs"/time.strftime("cpu-"+name+"-%Y%m%d-%H%M%S")
    print("Measurements:",folder.name,flush=True)
    with target(name,folder):
        data=dict(machine=name,apk_sha256=hashlib.sha256(APK.read_bytes()).hexdigest(),
                  abi=guest.shell("getprop ro.product.cpu.abi"),api=guest.shell("getprop ro.build.version.sdk"),
                  cpus=guest.shell("cat /sys/devices/system/cpu/online"),
                  bridge=guest.shell("getprop ro.dalvik.vm.native.bridge"),runs=[])
        if guest.shell("pm path "+PACKAGE,check=False):
            raise RuntimeError("CPU package already present")
        if "Success" not in guest.adb("install","--no-incremental",APK,timeout=120):
            raise RuntimeError("Could not install workload")
        try:
            if "primaryCpuAbi=arm64-v8a" not in guest.shell("dumpsys package "+PACKAGE):
                raise RuntimeError("Unexpected worker ABI")
            for _ in range(repetitions):
                r=trial()
                if hashlib.sha256(struct.pack("<90I",*r["outputs"])).hexdigest()!=REFERENCE:
                    raise ValueError("Workload result differs from the original three VM measurements")
                data["runs"].append(r)
                print(name,r["scalar_ms"],r["neon_ms"],flush=True)
                (folder/"report.json").write_text(json.dumps(data,indent=2)+"\n")
        finally:
            guest.adb("uninstall",PACKAGE,check=False)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--target",choices=["tcg","tcg-pcores","34","digitalis17","teto17"],required=True)
    cli.add_argument("--runs",type=int,choices=range(1,6),default=3)
    args=cli.parse_args()
    run(args.target,args.runs)
