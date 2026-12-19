"""Sample virtual Android uptime against local monotonic time during a VirtIO stream."""
import argparse
import json
from pathlib import Path
import socket
import subprocess as sp
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import guest
from sdk import LOCAL
from phone_report import clocks


def sample(count, whpx=False):
    pattern = "stream-whpx-*/stream.jsonl" if whpx else "stream-arm*/stream.jsonl"
    folders=[p for p in (LOCAL/"logs").glob(pattern) if p.stat().st_size]
    log=max(folders,key=lambda path:path.stat().st_mtime,default=None)
    if not log or abs(time.time()-log.stat().st_mtime)>6:
        raise RuntimeError("Start the selected VirtIO stream first")
    port,serial=guest.WHPX_ENDPOINT if whpx else guest.TCG_ENDPOINT
    with socket.create_connection(("127.0.0.1",port),timeout=2):
        pass
    with guest.private_endpoint(port,serial):
        if guest.shell("getprop ro.product.device")!=("virtio_x86_64" if whpx else "virtio_arm64only"):
            raise RuntimeError("Unexpected guest")
        cmd=f"for n in $(seq 1 {count}); do read u idle < /proc/uptime; echo $u $idle; sleep 0.25; done"
        begin=time.perf_counter()
        points=[]
        args=[guest.ADB,"-P",str(port),"-s",serial,"shell","-T","-e","none",cmd]
        with log.open() as timeline,log.with_name(time.strftime("clock-%H%M%S.jsonl")).open("x") as out:
            index=0
            with sp.Popen(args,stdout=sp.PIPE,env=guest.environment(),creationflags=sp.CREATE_NO_WINDOW) as child:
                try:
                    for line in child.stdout:
                        now=time.perf_counter()-begin
                        u,idle=map(float,line.split())
                        index+=sum(1 for row in timeline if row.endswith("\n"))
                        point=[round(now,5),u,idle,index]
                        out.write(json.dumps(point)+"\n")
                        out.flush()
                        points.append(point)
                finally:
                    if child.poll() is None:
                        child.terminate()
        return clocks(points)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--count",type=int,default=200)
    cli.add_argument("--whpx",action="store_true")
    args=cli.parse_args()
    if not 4<=args.count<=1800:
        cli.error("--count must be between 4 and 1800")
    print(json.dumps(sample(args.count,args.whpx),indent=2))
