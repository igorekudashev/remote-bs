"""Verify the bundled Windows app over pinned local TLS. No gestures and no media files."""
import argparse
import base64
from collections import Counter
import hashlib
import hmac
import json
from pathlib import Path
import socket
import ssl
import struct
import subprocess as sp
import time

ROOT=Path(__file__).resolve().parents[1]
LOCAL=ROOT/".local"
EXE=ROOT/"dist/PixelStream/PixelStream.exe"
ADDRESS=("127.0.0.1",48136)


def connect(proc,offset):
    start=time.monotonic()
    log=LOCAL/"logs/desktop.log"
    while proc.poll() is None and time.monotonic()-start<550:
        if not log.exists() or b"TLS 1.3 listening on 127.0.0.1:48136" not in log.read_bytes()[offset:]:
            time.sleep(.5)
            continue
        try:
            sock=socket.create_connection(ADDRESS,timeout=1)
        except OSError:
            time.sleep(.5)
            continue
        return sock
    raise RuntimeError("Bundled host unavailable. See .local/logs/desktop.log")


def read(f,size):
    data=f.read(size)
    if len(data)!=size:
        raise EOFError("Server closed the connection")
    return data


def verify(proc,seconds,offset,*,ack_delay_ms=0):
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_3
    ctx.check_hostname=False
    ctx.verify_mode=ssl.CERT_NONE
    with connect(proc,offset) as sock:
        sock.settimeout(8)
        pair=base64.urlsafe_b64decode((LOCAL/"stream/pair.txt").read_bytes()+b"=")
        with ctx.wrap_socket(sock,server_hostname="localhost") as tls,tls.makefile("rb") as f:
            if len(pair)!=32 or not hmac.compare_digest(hashlib.sha256(tls.getpeercert(binary_form=True)).digest()[:16],pair[:16]):
                raise RuntimeError("Unexpected local server")
            tls.sendall(b"PS02"+pair[16:])
            kind,length=struct.unpack("!cI",read(f,5))
            if kind!=b"C" or length>2048:
                raise RuntimeError("Missing video configuration")
            cfg=json.loads(read(f,length))
            tls.sendall(b"B\0\0\0\0M\0\0\0\0")
            print("Authenticated",cfg,flush=True)
            start=time.monotonic()
            counts=Counter()
            stats=[]
            lengths=set()
            keys=0
            held=[]
            delayed=0
            while time.monotonic()-start<seconds:
                kind,length=struct.unpack("!cI",read(f,5))
                if length>4194313:
                    raise RuntimeError("Oversize")
                data=read(f,length)
                counts[kind]+=1
                if kind==b"V":
                    seq,encode,key=struct.unpack("!IIB",data[:9])
                    if seq!=counts[kind] or not encode or length<=9 or seq==1 and not key:
                        raise ValueError("Invalid frame")
                    ack=b"R\0\0\0\4"+data[:4]
                    if 2 <= time.monotonic()-start < 2+ack_delay_ms/1000:
                        held.append(ack)
                        delayed+=1
                    else:
                        tls.sendall(b"".join(held)+ack)
                        held.clear()
                    keys+=key
                    lengths.add(length)
                elif kind==b"S":
                    stats.append(json.loads(data))
                elif kind!=b"A" or not length or length%4:
                    raise ValueError("Unexpected audio or packet")
                if held and time.monotonic()-start>=2+ack_delay_ms/1000:
                    tls.sendall(b"".join(held))
                    held.clear()
            if counts[b"V"]<20 or counts[b"S"]<4 or len(lengths)<4:
                raise RuntimeError("Insufficient media")
            return dict(tls=tls.version(),seconds=round(time.monotonic()-start,3),config=cfg,
                        delayed_acks=delayed,ack_delay_ms=ack_delay_ms,
                        host=stats,frames=counts[b"V"],keyframes=keys,pcm_blocks=counts[b"A"])


def check(target,duration,width=1496,panel_hz=75,mbps=18,*,fps=120,cores=6,reconnect=False,performance_cores=False,
          virgl_poll=False,motion=False,native_frames=False,ack_delay_ms=0):
    if not 0<=ack_delay_ms<=240 or ack_delay_ms and target!="whpxscope":
        raise ValueError("Delayed ACK test requires WHPX TouchScope with at most 240 ms delay")
    with socket.socket() as test:
        test.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        test.bind(ADDRESS)
    args=[EXE,"--headless","--target",target,"--address",ADDRESS[0],"--codec","hevc",
          "--width",str(width),"--panel-hz",str(panel_hz),"--rate",str(mbps),
          "--fps",str(fps),"--cores",str(cores),"--seconds",str(duration*(2 if reconnect else 1)+6)]
    if performance_cores:
        args.append("--performance-cores")
    if virgl_poll:
        args.append("--virgl-poll")
    if motion:
        args.append("--motion")
    if native_frames:
        args.append("--native-frames")
    startup=sp.STARTUPINFO()
    startup.dwFlags|=sp.STARTF_USESHOWWINDOW
    startup.wShowWindow=sp.SW_HIDE
    log=LOCAL/"logs/desktop.log"
    offset=log.stat().st_size if log.exists() else 0
    pattern=f"stream-{target}-*/virgl.jsonl"
    prior=set(log.parent.glob(pattern)) if virgl_poll else set()
    with sp.Popen(args,cwd=ROOT,startupinfo=startup,creationflags=sp.CREATE_NO_WINDOW) as proc:
        data=verify(proc,duration,offset,ack_delay_ms=ack_delay_ms)
        if reconnect:
            time.sleep(.8)
            again=verify(proc,duration,offset)
            if again["config"]!=data["config"] or not again["pcm_blocks"]:
                raise RuntimeError("Unexpected media after reconnect")
            data["reconnect"]={key:again[key] for key in ("frames","keyframes","pcm_blocks")}
        if proc.wait(timeout=100)!=0:
            raise RuntimeError("Bundled app failed to exit cleanly")
    if (motion or native_frames) and target=="whpxscope":
        for sample in [data,again] if reconnect else [data]:
            if not any(r.get("motion_slots") for r in sample["host"]):
                raise RuntimeError("The GPU motion path was not exercised")
            if any(r.get("motion_slots",0)!=r["encoded"] for r in sample["host"]):
                raise RuntimeError("Motion and encoder sample counts differ")
            if native_frames and any(r.get("interpolated",0) for r in sample["host"]):
                raise RuntimeError("Generated frames in native mode")
    if virgl_poll:
        trace,=set(log.parent.glob(pattern))-prior
        states=[json.loads(line) for line in trace.read_text().splitlines()]
        if states[0]["state"]!="ready" or states[-1]!={"state":"closed","code":0}:
            raise RuntimeError("VirGL helper did not start or exit cleanly")
        active=[s["epoch"] for s in states if s.get("ms",0)]
        if target=="whpxscope" and active!=([1,2] if reconnect else [1]):
            raise RuntimeError("VirGL helper did not follow test scene connections")
        data["virgl"]=states
    if target=="whpx":
        if (data["config"]["width"],data["config"]["height"])!=(width,width*84//187):
            raise RuntimeError("Wrong video dimensions")
        if not any(r.get("game_fps",0)>0 for r in data["host"]) or any(r["touches"] for r in data["host"]):
            raise RuntimeError("Expected game frames without input")
    data.update(target=target,exe_sha256=hashlib.sha256(EXE.read_bytes()).hexdigest(),
                stream_dll_sha256=hashlib.sha256((LOCAL/"bin/stream.dll").read_bytes()).hexdigest())
    print({k:v for k,v in data.items() if k!="host"})
    out=LOCAL/"logs"/time.strftime("desktop-"+target+"-%Y%m%d-%H%M%S.json")
    out.write_text(json.dumps(data,indent=2)+"\n")
    print(out)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--target",choices=["scope","armscope","arm64","armwide","armcpu","whpx","whpxscope"],default="scope")
    p.add_argument("--seconds",type=int,default=10)
    p.add_argument("--width",type=int,choices=(1496,2244,2992),default=1496)
    p.add_argument("--panel-hz",type=int,choices=(60,75,120,240),default=75)
    p.add_argument("--cores",type=int,choices=(4,5,6,8),default=6)
    p.add_argument("--fps",type=int,choices=(30,60,90,120,144,180),default=120)
    p.add_argument("--reconnect",action="store_true")
    p.add_argument("--performance-cores",action="store_true")
    p.add_argument("--virgl-poll",action="store_true")
    frames=p.add_mutually_exclusive_group()
    frames.add_argument("--motion",action="store_true")
    frames.add_argument("--native-frames",action="store_true")
    p.add_argument("--ack-delay-ms",type=int,default=0)
    p.add_argument("--rate",type=int,default=18)
    args=p.parse_args()
    if not 6<=args.seconds<=300:
        p.error("Duration outside [6,300]")
    check(args.target,args.seconds,args.width,args.panel_hz,args.rate,
          fps=args.fps,cores=args.cores,reconnect=args.reconnect,performance_cores=args.performance_cores,
          virgl_poll=args.virgl_poll,motion=args.motion,native_frames=args.native_frames,ack_delay_ms=args.ack_delay_ms)
