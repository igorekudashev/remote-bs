"""Passively compare Pixel Stream's SurfaceView with the active WHPX session via USB."""
import argparse
import json
from pathlib import Path
import re
import shlex
import socket
from statistics import median
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tools"),str(ROOT),str(ROOT/".local/streamdeps")]
import compat
import guest
import pixel_sample
from stream import pixel
from stream.layer_timing import timestamps
from stream.session_report import read


def merge(batches):
    # The first ring mostly predates the probe. Do not count it or bridge a gap.
    previous=set()
    ticks=[]
    for batch in batches:
        if not batch or previous and not (batch & previous):
            raise RuntimeError("Pixel surface history lost. Repeat with the app in the foreground.")
        if not previous:
            ticks.append(max(batch))
        else:
            ticks.extend(sorted(t for t in batch if t>ticks[-1]))
        previous=batch
    if len(ticks)<2:
        raise RuntimeError("No new Pixel Stream buffers")
    return ticks


def display_stats(ticks, frames):
    """Measure latch timing on the phone independently of codec callbacks."""
    waits=sorted((t-frames[t][1])/1e6 for t in ticks[1:]
                 if t in frames and 0<frames[t][1]<=t)
    if not waits:
        return None
    return dict(count=len(waits),ready_to_present_p50_ms=round(median(waits),3),
                ready_to_present_p95_ms=round(waits[(95*len(waits)-1)//100],3),
                over_21ms=sum(b-a>21000000 for a,b in zip(ticks,ticks[1:])))


def active():
    logs=ROOT/".local/logs"
    folders=[p.parent for p in logs.glob("stream-whpx*/stream.jsonl")
             if re.fullmatch(r"stream-whpx(?:scope)?-\d{8}-\d{6}",p.parent.name)
             and p.parent.resolve()==p.parent and not (p.parent/"stop.txt").exists()
             and time.time()-p.stat().st_mtime<3]
    if len(folders)!=1:
        raise RuntimeError("Expected one connected WHPX session with diagnostics enabled")
    return folders[0]


def attach():
    for port in (guest.WHPX_ENDPOINT[0],5052):
        with socket.socket() as test:
            test.settimeout(.3)
            if test.connect_ex(("127.0.0.1",port)):
                continue
        if pixel_sample.usb("get-state",server=port,check=False)=="device":
            pixel_sample.PORT=port
            return pixel.verify()
    raise RuntimeError("Connect the paired Pixel 8 Pro to the existing project ADB server by USB")


def diagnostics():
    out=pixel_sample.read(f"dumpsys activity {pixel.PACKAGE} | grep -E 'PSPREF |PSTIME '",check=False)
    flags={k:v=="true" for k,v in re.findall(r"(hud|smooth|visible|sync120)=(true|false)",out)}
    return flags,pixel.parse_metrics(out)[0]


def receive_stats(before,after):
    if not before or not after:
        return None
    first=before[-1]
    samples=[r for r in after if r["epoch"]==first["epoch"] and r["sample"]>first["sample"]]
    if (not samples or after[-1]["epoch"]!=first["epoch"] or
            any(r["sample"]!=first["sample"]+i for i,r in enumerate(samples,1))):
        return None
    required={"recv50","recv95","recv99","videoBytes","videoAlloc"}
    if not all(required<=r.keys() for r in [first,*samples]):
        return None
    values={k:round(median(r[k] for r in samples),3) for k in ("recv50","recv95","recv99")}
    delta={k:int(samples[-1][k]-first[k]) for k in ("videoBytes","videoAlloc")}
    if min(delta.values())<0:
        return None
    return dict(intervals=len(samples),median_intervals_ms=values,payload_bytes=delta["videoBytes"],
                new_buffer_bytes=delta["videoAlloc"],allocated_since_connect=int(samples[-1]["videoAlloc"]))


def sample(seconds):
    folder=active()
    digest=attach()
    names=pixel_sample.read(f"dumpsys SurfaceFlinger --list | grep -F 'SurfaceView[{pixel.PACKAGE}/'",
                            check=False)
    layers=[compat.layer_name(s) for s in names.splitlines()
            if "(BLAST)" in s and "Background" not in s]
    if len(layers)!=1:
        raise RuntimeError("Expected one active Pixel Stream SurfaceView")
    command="dumpsys SurfaceFlinger --latency "+shlex.quote(layers[0])
    before,start_rx=diagnostics()
    start=len(read(folder/"stream.jsonl"))
    frames={}
    def batches():
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            raw=pixel_sample.read(command)
            frames.update(timestamps(raw))
            yield compat.present_times(raw)
            time.sleep(.22)
    ticks=merge(batches())
    rows=read(folder/"stream.jsonl")
    after,end_rx=diagnostics()
    if (active()!=folder or start==0 or len(rows)<=start or before!=after
            or rows[start-1]["epoch"]!=rows[-1]["epoch"]):
        raise RuntimeError("Connection or playback settings changed during measurement")
    stats=compat.summary(ticks)
    if stats["span_s"]<seconds*.8:
        raise RuntimeError("Insufficient SurfaceView coverage")
    data=dict(app_sha256=digest,client=[],gaps=0,actual_present_ns=ticks,
              first=start+1,last=len(rows),settings=before,surface=stats,display=display_stats(ticks,frames))
    rx=receive_stats(start_rx,end_rx)
    if rx is not None:
        data["receive"]=rx
    file=folder/time.strftime("pixel-%H%M%S.json")
    with file.open("x",encoding="utf-8") as out:
        json.dump(data,out)
    print(json.dumps(dict(surface=stats,settings=before,receive=rx,display=data["display"])))
    print("python stream/phone_report.py",folder.relative_to(ROOT),"--phone",file.name,
          "--start",start+1,"--end",len(rows))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--seconds",type=int,default=20)
    args=cli.parse_args()
    if not 5<=args.seconds<=300:
        cli.error("Use 5..300 seconds")
    sample(args.seconds)
