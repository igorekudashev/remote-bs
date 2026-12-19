"""Passive power-rail sample on the paired Pixel. Retain only energy deltas and temperatures."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from stream.pixel_present import active, attach, pixel_sample, read


def fields(data):
    """Walk the wire fields of an uncompressed Perfetto packet."""
    i=0
    def varint():
        nonlocal i
        n=0
        for shift in range(0,70,7):
            if i>=len(data):
                break
            byte=data[i]
            i+=1
            n|=(byte&127)<<shift
            if byte<128:
                return n
        raise ValueError("Invalid trace integer")
    while i<len(data):
        tag=varint()
        kind=tag&7
        if tag<8 or kind not in (0,1,2,5):
            raise ValueError("Unsupported trace field")
        if kind==0:
            yield tag>>3,varint()
        else:
            n=varint() if kind==2 else 4 if kind==5 else 8
            if n>len(data)-i:
                raise ValueError("Short trace packet")
            yield tag>>3,data[i:i+n]
            i+=n


def summarize(trace):
    # Trace.packet = 1, TracePacket.power_rails = 40. Only the android.power source is enabled.
    names={}
    points={}
    for tag,packet in fields(trace):
        if tag!=1:
            continue
        for field,payload in fields(packet):
            if field!=40:
                continue
            for kind,body in fields(payload):
                if kind not in (1,2):
                    continue
                v=dict(fields(body))
                idx=v[1]
                if kind==1:
                    name=(v[2].decode("ascii"),v[3].decode("ascii"))
                    if name!=names.setdefault(idx,name):
                        raise ValueError("Power rail changed")
                else:
                    samples=points.setdefault(idx,[])
                    if samples and (v[2]<samples[-1][0] or v[3]<samples[-1][1]):
                        raise ValueError("Power meter reset")
                    samples.append((v[2],v[3]))
    if not names or points.keys()!=names.keys():
        raise ValueError("Incomplete power rail measurement")
    rows=[]
    total=0.
    for idx,(channel,subsystem) in sorted(names.items()):
        first,last=points[idx][0],points[idx][-1]
        ms=last[0]-first[0]
        energy=last[1]-first[1]
        if ms<=0:
            raise ValueError("Missing time interval")
        total+=energy/ms
        rows.append(dict(channel=channel,subsystem=subsystem,uws=energy,duration_ms=ms,mw=round(energy/ms,3)))
    return dict(rails=rows,sum_mw=round(total,1))


def temperatures():
    raw=pixel_sample.read("dumpsys thermalservice | grep -E 'mName=(battery|VIRTUAL-SKIN|soc_therm),'")
    return {k:round(float(n),2) for n,k in re.findall(r'Temperature\{mValue=([.0-9]+), mType=-?\d+, mName=(\S+?),',raw)}


def sample(seconds):
    if type(seconds) is not int or not 5<=seconds<=120:
        raise ValueError("Use 5..120 seconds")
    folder=active()
    digest=attach()
    config=('buffers { size_kb: 1024 fill_policy: RING_BUFFER } duration_ms: '+str(seconds*1000)+
            ' data_sources { config { name: "android.power" android_power_config { '
            'battery_poll_ms: 500 collect_power_rails: true } } }')
    start=temperatures()
    log=folder/"stream.jsonl"
    first=len(read(log))+1
    cmd="echo '"+config+"' | perfetto --txt -c - -o - 2>/dev/null"
    data=subprocess.run([pixel_sample.ADB,"-P",str(pixel_sample.PORT),"-d","exec-out",cmd],
                        capture_output=True,env=pixel_sample.environment(),check=True,
                        timeout=seconds+12,creationflags=subprocess.CREATE_NO_WINDOW)
    rows=read(log)
    end=temperatures()
    window=rows[first-1:]
    if active()!=folder or len(window)<seconds*.8 or len({r["epoch"] for r in window})!=1:
        raise RuntimeError("Pixel Stream connection changed")
    stats=summarize(data.stdout)
    if min(r["duration_ms"] for r in stats["rails"])<seconds*800:
        raise RuntimeError("Insufficient power meter coverage")
    out=dict(session=folder.name,app_sha256=digest,first=first,last=len(rows),temp_c=[start,end],**stats)
    path=folder/time.strftime("power-%H%M%S.json")
    with path.open("x",encoding="utf-8") as file:
        json.dump(out,file)
    print(path.relative_to(folder.parent.parent.parent),stats["sum_mw"],"mW on measured rails")


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--seconds",type=int,default=34)
    sample(cli.parse_args().seconds)
