"""Sample the dedicated QEMU guest from one shell. No streaming or game settings are changed."""
import argparse
import json
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import guest
from sdk import LOCAL

SCRIPT="""g=$(pidof com.supercell.brawlstars)
s=$(pidof surfaceflinger)
sys=$(pidof system_server)
[ -f /proc/$g/stat ] || exit 1
i=0
while [ $i -lt %d ]; do
  read uptime rest < /proc/uptime
  echo t $uptime
  while read name values; do case $name in cpu*) echo "$name $values";; *) break;; esac; done < /proc/stat
  for x in $g $s $sys; do
    read x1 x2 x3 x4 x5 x6 x7 x8 x9 x10 x11 x12 x13 u k z < /proc/$x/stat || exit 1
    echo p $((u+k))
  done
  i=$((i+1))
  if [ $i -lt %d ]; then sleep 1; fi
done"""
PROCESSES=("game","surfaceflinger","system_server")


def parse(raw):
    points=[]
    for row in raw.splitlines():
        toks=row.split()
        if not toks:
            continue
        name=toks[0]
        if name=="t":
            points.append({"t":float(toks[1]),"process":[]})
        elif name=="p":
            points[-1]["process"].append(int(toks[1]))
        elif name.startswith("cpu"):
            points[-1][name]=list(map(int,toks[1:9]))
    if len(points)<2 or any(len(p["process"])!=3 or "cpu" not in p for p in points):
        raise ValueError("Missing VM counters")
    return points


def usage(first,last,hz):
    dt=last["t"]-first["t"]
    if dt<=0 or hz<=0 or set(first)!=set(last):
        raise ValueError("Incompatible VM snapshots")
    processes={}
    for name,start,end in zip(PROCESSES,first["process"],last["process"],strict=True):
        if end<start:
            raise ValueError("Process restarted")
        processes[name]=round(100*(end-start)/(dt*hz),2)
    busy={}
    for name in first:
        if name.startswith("cpu"):
            total=sum(last[name])-sum(first[name])
            idle=sum(last[name][3:5])-sum(first[name][3:5])
            if not 0<=idle<=total or not total:
                raise ValueError("Invalid CPU ticks")
            busy[name]=round(100*(1-idle/total),2)
    return dict(duration_s=round(dt,3),busy_percent=busy,process_percent_one_vcpu=processes)


def summarize(data):
    points=data["points"]
    hz=data.get("hz",100)
    return dict(first=data["first"],last=data["last"],count=len(points),hz=hz,
                **usage(points[0],points[-1],hz),
                windows=[usage(points[i],points[min(i+10,len(points)-1)],hz)
                         for i in range(0,len(points)-1,10)])


def probe(n, whpx=False):
    if not 3<=n<=300:
        raise ValueError("Choose 3 to 300 samples")
    pattern = "stream-whpx-*/stream.jsonl" if whpx else "stream-arm*/stream.jsonl"
    logs=[p for p in (LOCAL/"logs").glob(pattern) if p.stat().st_size]
    log=max(logs,key=lambda p:p.stat().st_mtime,default=None)
    if not log or abs(time.time()-log.stat().st_mtime)>6:
        raise RuntimeError("Start the selected VirtIO stream first")
    port,serial=guest.WHPX_ENDPOINT if whpx else guest.TCG_ENDPOINT
    with socket.create_connection(("127.0.0.1",port),timeout=2):
        pass
    with guest.private_endpoint(port,serial):
        if guest.shell("getprop ro.product.device")!=("virtio_x86_64" if whpx else "virtio_arm64only"):
            raise RuntimeError("Unexpected guest")
        hz=int(guest.shell("getconf CLK_TCK"))
        a=log.read_bytes().count(b"\n")
        raw=guest.shell(SCRIPT%(n,n),timeout=n*2+30)
        b=log.read_bytes().count(b"\n")
    data=dict(first=a,last=b,hz=hz,points=parse(raw))
    result=summarize(data)
    with log.with_name(f"cpu-{a}.json").open("x") as output:
        json.dump(data,output)
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--count",type=int,default=60)
    cli.add_argument("--whpx",action="store_true")
    args=cli.parse_args()
    print(json.dumps(probe(args.count,args.whpx),indent=2))
