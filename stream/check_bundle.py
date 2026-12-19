"""Connect the two shipped binaries on a private PC with a disposable key. No phone or game account."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess as sp
import time

from check_release import APK, ROOT, LOCAL, SCREEN, PORT, DEVICE, PACKAGE, receiver, pair, presents, measure_manual, guest, compat
from check_desktop import EXE


def session(proc,log,offset,target):
    limit=time.monotonic()+500
    while proc.poll() is None and time.monotonic()<limit:
        data=log.read_bytes()[offset:].decode("utf-8","replace") if log.exists() else ""
        folder=re.search(r"^Logs: (.+)$",data,re.M)
        if folder and "TLS 1.3 listening on 127.0.0.1:" + str(PORT) in data:
            result=Path(folder[1].strip()).resolve()
            if result.parent!=(LOCAL/"logs").resolve() or not re.fullmatch("stream-"+target+r"-\d{8}-\d{6}",result.name):
                raise ValueError("Unexpected session directory")
            return result
        time.sleep(.5)
    raise RuntimeError("Server startup failed. See desktop.log")


def read_intervals(folder):
    lines=(folder/"stream.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
    return [json.loads(row) for row in lines if row.endswith("\n")]


def verify_scene(target):
    if target not in ("scope","armscope","whpxscope"):
        raise ValueError("Only our marker scene accepts test touches")
    dev={"scope":(5049,"emulator-5582"),"armscope":guest.TCG_ENDPOINT,"whpxscope":guest.WHPX_ENDPOINT}[target]
    with guest.private_endpoint(*dev):
        if SCREEN not in guest.shell("dumpsys window | grep -m1 mCurrentFocus") or guest.shell(
                "pidof "+compat.PACKAGE,check=False):
            raise RuntimeError("TouchScope is not foreground or the game is running")
        raw=guest.adb("logcat","-d","-v","raw","-s","TouchScope:I")
        return [s for s in raw.splitlines() if s.startswith("event=")]


def diagnose_marker(target):
    """Sample marker positions only in the two disposable TouchScope test VMs."""
    import io
    from PIL import Image
    if target!="armscope" or guest._target.get()!=DEVICE:
        raise RuntimeError("Not the local test")
    verify_scene(target)
    if PACKAGE not in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
        raise RuntimeError("Expected the test receiver")
    def column(expected):
        if expected not in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
            raise RuntimeError("Unexpected foreground")
        with Image.open(io.BytesIO(guest.adb("exec-out","screencap","-p",raw=True))) as im:
            return dict(size=im.size,green=[im.getpixel((round(im.width*.04),round(im.height*y/100)))[1]
                                           for y in range(75,100)])
    result={}
    for action in ("DOWN","UP"):
        try:
            guest.shell("input motionevent "+action+" 520 520")
            time.sleep(.65)
            result[action]={"receiver":column(PACKAGE)}
            with guest.private_endpoint(5053,"127.0.0.1:5656"):
                result[action]["source"]=column(SCREEN)
        except Exception:
            if action=="DOWN" and PACKAGE in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
                guest.shell("input motionevent UP 520 520",check=False)
            raise
    return result


def check_window(proc,folder,target):
    """Only minimize the server's own disposable TouchScope VM."""
    import ctypes as c
    verify_scene(target)
    binary="qemu-system-x86_64.exe" if target=="whpxscope" else "qemu-system-aarch64.exe"
    query=f"""$ErrorActionPreference='Stop'
$v=@(Get-CimInstance -ClassName Win32_Process -Filter "ParentProcessId={proc.pid} AND Name='{binary}'")
if ($v.Count -ne 1) {{throw 'Expected one test guest'}}
$p=Get-Process -Id $v[0].ProcessId
if($p.MainWindowTitle -notlike '*PixelStreamARM*' -or
   $p.Path -ne (Resolve-Path .local/bliss/qemu/{binary}).Path) {{throw 'Unexpected window'}}
Write-Output "$($p.Id) $($p.MainWindowHandle.ToInt64())"
"""
    pid,handle=map(int,sp.check_output(["powershell.exe","-NoProfile","-Command",query],cwd=ROOT,
                                      creationflags=sp.CREATE_NO_WINDOW,timeout=20).split())
    win=c.WinDLL("user32")
    hwnd=c.c_void_p(handle)
    def show(mode):
        owner=c.c_uint()
        win.GetWindowThreadProcessId(hwnd,c.byref(owner))
        if proc.poll() is not None or owner.value!=pid:
            raise RuntimeError("Test source disappeared")
        win.ShowWindowAsync(hwnd,mode)
    count=len(read_intervals(folder))
    if not handle or win.IsIconic(hwnd) or not count:
        raise RuntimeError("Expected visible guest")
    try:
        show(6)
        time.sleep(3)
    finally:
        show(9)
    time.sleep(4)
    rows=read_intervals(folder)[count-1:]
    paused=[i for i,r in enumerate(rows) if r.get("window_paused")]
    if not paused or len({r["epoch"] for r in rows})!=1 or not any(
            r["encoded"] and r["idr"] for r in rows[paused[-1]+1:]) or rows[-1]["encoded"]<10:
        raise RuntimeError("Capture did not resume on the same connection")
    verify_scene(target)
    return dict(first=count,last=count+len(rows)-1,paused_intervals=len(paused),
                last_fps=rows[-1]["encode_fps"],same_session=True)


def check_rejoins(proc,folder,count):
    results=[]
    for _ in range(count):
        if guest._target.get()!=DEVICE or PACKAGE not in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
            raise RuntimeError("Not the disposable Pixel Stream client")
        previous=read_intervals(folder)[-1]["epoch"]
        start=time.perf_counter()
        guest.shell("am start -S -n "+PACKAGE+"/.Player")
        while proc.poll() is None and time.perf_counter()-start<15:
            log=folder/"client.jsonl"
            samples=log.read_text().splitlines(keepends=True) if log.exists() else []
            replies=[json.loads(line) for line in samples if line.endswith("\n")]
            good=[r for r in replies if r["epoch"]>previous and r["rendered"]>0]
            if good:
                report=good[0]
                result=dict(epoch=report["epoch"],sample=report["sample"],rendered=report["rendered"],
                            first_report_s=round(time.perf_counter()-start,3))
                time.sleep(2)
                frames=presents()
                if len(frames)<16:
                    raise RuntimeError("No receiver presents after restarting the client")
                result["surface"]=compat.summary(frames)
                results.append(result)
                print("Rejoined",result,flush=True)
                break
            time.sleep(.025)
        else:
            raise RuntimeError("Receiver did not reconnect")
    return results


def run(target,swipe=False,window_cycle=False,move_hz=0,reconnects=0,cores=6,changes=False,panel_hz=75,width=1496):
    if window_cycle and target not in ("armscope","whpxscope"):
        raise ValueError("Window recovery requires an isolated TouchScope guest")
    with socket.socket() as test:
        test.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        test.bind(("127.0.0.1",PORT))
    log=LOCAL/"logs/desktop.log"
    offset=log.stat().st_size if log.exists() else 0
    args=[EXE,"--headless","--temporary","--seconds","155","--target",target,"--rate","14"]
    if target!="scope":
        args+=["--cores",str(cores),"--panel-hz",str(panel_hz),"--width",str(width)]
    if move_hz:
        args+=["--move-hz",str(move_hz)]
    if changes:
        args+=["--changes"]
    startup=sp.STARTUPINFO()
    startup.dwFlags|=sp.STARTF_USESHOWWINDOW
    startup.wShowWindow=sp.SW_HIDE
    directory=LOCAL/"logs"/time.strftime("bundle-"+target+"-%Y%m%d-%H%M%S")
    directory.mkdir(parents=True)
    print("Bundle logs:",directory,flush=True)
    with sp.Popen(args,cwd=ROOT,startupinfo=startup,creationflags=sp.CREATE_NO_WINDOW) as proc:
        folder=session(proc,log,offset,target)
        print("Host ready:",folder.name,flush=True)
        secret=folder/"pair-once.txt"
        try:
            mode=json.loads((folder/"mode.json").read_text())
            if target in ("whpx","whpxscope") and mode["source"]!=[width,width*84//187]:
                raise RuntimeError("Unexpected WHPX resolution")
            scope=target in ("scope","armscope","whpxscope")
            if mode.get("scope") is not scope or bool(mode.get("changes"))!=changes:
                raise RuntimeError("Source mismatch")
            with receiver(directory):
                pair(secret.read_text(encoding="ascii"))
                time.sleep(8)
                times=presents()
                if len(times)<30 or not read_intervals(folder):
                    raise RuntimeError("No decoded frames from packaged app")
                data=dict(target=target,mode=mode,move_hz=move_hz,cores=cores if target!="scope" else None,
                          actual_present_ns=times,surface=compat.summary(times))
                print("Receiver:",data["surface"],flush=True)
                if reconnects and scope:
                    data["reconnects"]=check_rejoins(proc,folder,reconnects)
                if scope:
                    if window_cycle:
                        data["window_recovery"]=check_window(proc,folder,target)
                        print("Capture recovery:",data["window_recovery"],flush=True)
                    before=verify_scene(target)
                    n=5 if swipe else 20
                    data["input_kind"]="swipe" if swipe else "edges"
                    try:
                        data["touchscope"]=measure_manual(n,swipe)
                    except RuntimeError as err:
                        events=verify_scene(target)[len(before):]
                        data["source_actions"]=[int(line.split()[0].split("=")[1]) for line in events]
                        data["error"]=str(err)
                        data["host"]=read_intervals(folder)
                        (directory/"failed.json").write_text(json.dumps(data,indent=2)+"\n")
                        if target=="armscope" and str(err).startswith("Missing visual marker"):
                            diag=diagnose_marker(target)
                            print("Source events",data["source_actions"],"Marker levels",diag,flush=True)
                            (directory/"marker.json").write_text(json.dumps(diag,indent=2)+"\n")
                        raise
                    events=verify_scene(target)[len(before):]
                    data["source_actions"]=[int(line.split()[0].split("=")[1]) for line in events]
                    print("Manual marker:",data["touchscope"],flush=True)
                    print("Observed guest actions:",len(events),flush=True)
                    if data["source_actions"]!=[0,1]*n:
                        raise RuntimeError("Missing or repeated source actions")
                else:
                    time.sleep(42)
                    times=presents()
                    if len(times)<30 or times[-1]<=data["actual_present_ns"][-1]:
                        raise RuntimeError("Playback stalled")
                    data.update(final_present_ns=times,final_surface=compat.summary(times))
                if reconnects and not scope:
                    data["reconnects"]=check_rejoins(proc,folder,reconnects)
                data["host"]=read_intervals(folder)
                touches=sum(x["touches"] for x in data["host"])
                if (scope and touches<10) or (not scope and touches):
                    raise RuntimeError("Unexpected input count")
                print("Encoded frames:",data["host"][-1]["seq"],"touch events:",touches,flush=True)
        finally:
            (folder/"stop.txt").touch()
            if proc.wait(timeout=100)!=0:
                raise RuntimeError("Server failed to stop")
    if (folder/"display.json").is_file():
        data["display"]=json.loads((folder/"display.json").read_text())
    if secret.exists():
        raise RuntimeError("Session key retained")
    for name,file in (("exe",EXE),("apk",APK),("stream_dll",LOCAL/"bin/stream.dll")):
        data[name+"_sha256"]=hashlib.sha256(file.read_bytes()).hexdigest()
    (directory/"bundle.json").write_text(json.dumps(data,indent=2)+"\n")
    print("Verified",target,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--target",choices=["scope","armscope","armwide","whpx","whpxscope"],default="armscope")
    p.add_argument("--panel-hz",type=int,choices=(60,75,120),default=75)
    p.add_argument("--width",type=int,choices=(1496,2244,2992),default=1496)
    p.add_argument("--swipe",action="store_true",help="Include rapid MOVE events in TouchScope")
    p.add_argument("--window-cycle",action="store_true",help="Minimize and restore only the ARM TouchScope test VM")
    p.add_argument("--move-hz",type=int,choices=(0,75,90,120),default=0)
    p.add_argument("--reconnects",type=int,choices=range(6),default=0,help="Restart only the local test receiver")
    p.add_argument("--cores",type=int,choices=(4,6,8),default=6)
    p.add_argument("--changes",action="store_true",help="Verify GPU duplicate filtering")
    args=p.parse_args()
    if args.target=="scope" and args.changes:
        p.error("GPU filtering requires ARM window capture")
    if args.target in ("armwide","whpx") and args.swipe:
        p.error("Gestures are available in TouchScope only")
    run(args.target,args.swipe,args.window_cycle,args.move_hz,args.reconnects,args.cores,args.changes,args.panel_hz,args.width)
