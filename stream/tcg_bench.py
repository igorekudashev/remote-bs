"""Instrument one temporary offline ARM64 game boot. No game inputs or saved user data."""
import argparse
import asyncio
from collections import deque
import json
from pathlib import Path
import re
import secrets
from statistics import median
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tools"),str(ROOT),str(ROOT/".local/streamdeps")]
from sdk import LOCAL
import compat
import guest
import lineage_run as vm
from stream.lineage import machine, game, display_rate
from stream.metrics import LayerService, GameFrames
from stream.phone_report import long_intervals


def interval(stamps):
    values=sorted(set(stamps))
    if len(values)<2:
        return None
    return dict(**compat.summary(values),**long_intervals([b-a for a,b in zip(values,values[1:])]))


def steady_batch(samples):
    """First poll ending a continuous ~4 s interval, independent of the scene."""
    recent=deque()
    for batch in samples:
        if batch["gap"]:
            recent.clear()
        for stamp in batch["ns"]:
            if recent and (stamp<=recent[-1] or stamp-recent[-1]>=100_000_000):
                recent.clear()
            recent.append(stamp)
            while stamp-recent[0]>=4_000_000_000:
                recent.popleft()
        if len(recent)>=180 and recent[-1]-recent[0]>3_950_000_000:
            return batch["s"]
    return None


async def observe(directory,seconds):
    if not vm.SNAPSHOT or guest._target.get()!=(5053,"127.0.0.1:5656") or vm.PROFILE!="cpu":
        raise RuntimeError("Not a temporary guest")
    path="/data/local/tmp/stream-"+secrets.token_hex(10)+".jar"
    guest.adb("push",LOCAL/"stream/touch.jar",path)
    service=LayerService(path)
    samples=[]
    polls=[]
    try:
        guest.shell("chmod 444 "+path)
        start=time.perf_counter()
        game()
        def now():
            return round(time.perf_counter()-start,4)
        def record(stamps,gap):
            if not samples:
                print("First observed presentation batch after launch request:",now(),flush=True)
            samples.append(dict(s=now(),gap=gap,ns=stamps))
        tracker=GameFrames(record)
        while now()<seconds:
            before=now()
            if tracker.resolve():
                raw=await service.query(tracker.layer)
                polls.append(round(1000*(now()-before),3))
                tracker.parse(raw)
            await asyncio.sleep(max(.06,.43-(now()-before)))
        elapsed=now()
        alive=bool(guest.shell("pidof "+compat.PACKAGE,check=False))
    finally:
        await service.close()
        guest.shell("rm -f "+path,check=False)
        (directory/"frames.json").write_text(json.dumps(samples)+"\n")
    stamps=[v for part in samples for v in part["ns"]]
    if not alive or len(stamps)<2:
        raise RuntimeError("No live game surface")
    tail=[v for v in stamps if v>=stamps[-1]-20_000_000_000]
    return dict(request_to_first_batch_s=samples[0]["s"],request_to_steady_batch_s=steady_batch(samples),
                observation_s=elapsed,
                median_poll_ms=median(polls),sample_count=len(samples),gaps=sum(x["gap"] for x in samples),
                all_present=interval(stamps),last_20s=interval(tail))


def run(profile,seconds):
    directory=LOCAL/"logs"/time.strftime("tcg-"+profile+"-%Y%m%d-%H%M%S")
    directory.mkdir()
    jit=[]
    vm.TB_MIB = 2048 if profile=="cache2048" else 512
    if profile=="neon":
        vm.CPU+=",sve=off,sme=off"
    try:
        start=time.perf_counter()
        with machine(directory,gpu=True,window=True,size=(1496,672),audio=True,cores=6,jit_stats=jit,
                     panel_hz=60 if profile=="noedid" else 75):
            ready=round(time.perf_counter()-start,3)
            hz=display_rate()
            print("Guest display rate",hz,flush=True)
            print("JIT before:",jit[0].encode("ascii","replace").decode()[:660],flush=True)
            result=asyncio.run(observe(directory,seconds))
            print("Offline source:",result,flush=True)
    finally:
        (directory/"jit.json").write_text(json.dumps(jit,indent=2)+"\n")
    counters=[]
    for text in jit:
        counters.append([line.strip() for line in text.splitlines()
                         if re.search(r"flush|buffer size|generated code|tb count|TBs|blocks|code size",line,re.I)])
    print("JIT after:",jit[-1].encode("ascii","replace").decode()[:660],flush=True)
    result.update(cpu=vm.CPU,cores=6,cache_mib=vm.TB_MIB,size=[1496,672],boot_to_ready_s=ready,
                  profile=profile,offline=True,streaming=False,jit=counters,edid=vm.EDID,display_hz=hz)
    (directory/"report.json").write_text(json.dumps(result,indent=2)+"\n")


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--profile",choices=["baseline","neon","cache2048","noedid"],default="baseline")
    cli.add_argument("--seconds",type=int,choices=range(42,121),default=72)
    args=cli.parse_args()
    run(args.profile,args.seconds)
