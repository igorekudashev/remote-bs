"""Reproduce the Pixel receive measurements in a single offline ARM64 TouchScope boot."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import queue
import shlex
import sys
import threading
import time
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tools"),str(ROOT),str(ROOT/".local/streamdeps")]
from sdk import LOCAL
import compat
import guest
from pixel_sample import connection,read
from stream.lineage import machine,scope
from stream.pair import credentials, LOCAL as PAIR_DIR
from stream.pixel import PACKAGE,provision,reverse,unlocked,verify,wifi_pair,parse_metrics
from stream.relay import open_relay
from stream.server import Server,Mode,PORT
from stream.session_report import report


class Lease:
    """Release one consumer of the audio pipe without stopping QEMU between runs."""
    def __init__(self,window):
        self.window=window
        self.window_pid=window.window_pid
        self.done=threading.Event()

    def audio(self):
        while not self.done.is_set():
            if self.window.error:
                raise self.window.error
            try:
                yield SimpleNamespace(audio=self.window.sound.get(timeout=.1))
            except queue.Empty:
                continue

    def close(self):
        self.done.set()


def foreground(activity):
    # A transient USB system window can hold focus while Player is the resumed activity.
    line=read("dumpsys activity activities | grep -m1 'topResumedActivity='",check=False)
    if not line:
        line=read("dumpsys window | grep -m1 mCurrentFocus",check=False)
    return unlocked() and any(PACKAGE+"/"+prefix+"."+activity+" " in line for prefix in ("",PACKAGE))


def ensure_source():
    if (guest._target.get()!=(5053,"127.0.0.1:5656") or
            "dev.local.scope/" not in guest.shell("dumpsys window | grep -m1 mCurrentFocus") or
            guest.shell("pidof "+compat.PACKAGE,check=False)):
        raise RuntimeError("The test requires only the temporary TouchScope scene")


def screen():
    names=read("dumpsys SurfaceFlinger --list | grep -F "+PACKAGE,check=False)
    values=[]
    for line in names.splitlines():
        if PACKAGE in line and "SurfaceView" in line:
            name=shlex.quote(compat.layer_name(line))
            raw=read("dumpsys SurfaceFlinger --latency "+name,check=False)
            stamps=compat.present_times(raw)
            if len(stamps)>1:
                values.append(compat.summary(sorted(stamps)))
    return values[0] if len(values)==1 else None


async def test(window,pipe,folder,mode,cfg,address,seconds,activity):
    host=Server(Lease(window),pipe,mode,cfg,folder)
    await host.start(address)
    result=dict(mode=mode.__dict__,transport="USB" if activity=="UsbSetup" else "Wi-Fi")
    try:
        if activity=="UsbSetup":
            # ADB can accept the TCP connection even if the PC isn't listening yet.
            # Complete the local bind first so the TLS handshake reaches this server.
            await asyncio.to_thread(provision,address,cfg[2],save=False)
        deadline=time.monotonic()+14
        while host.link is None and not host.failure and time.monotonic()<deadline:
            await asyncio.sleep(.1)
        if host.link is None:
            result["error"]="No active receiver"
            if await asyncio.to_thread(foreground,activity):
                lines=await asyncio.to_thread(read,"dumpsys activity "+PACKAGE+"/."+activity+
                                              " | grep PSERROR | tail -n 1",check=False)
                error=lines.strip().removeprefix("PSERROR ")
                if error.isidentifier() and len(error)<64:
                    result["client_error"]=error
        else:
            until=time.monotonic()+seconds
            while time.monotonic()<until and not host.failure:
                await asyncio.sleep(.1)
            if host.link and await asyncio.to_thread(foreground,activity):
                result["surface_tail"]=await asyncio.to_thread(screen)
                lines=await asyncio.to_thread(read,"dumpsys activity "+PACKAGE+"/."+activity+
                                              " | grep PSTIME | tail -n 1",check=False)
                metrics,_=parse_metrics(lines.strip())
                if metrics:
                    result["decoder"]=metrics[-1]["decoder"]
    finally:
        await host.close()
    result["sessions"]=report(folder/"stream.jsonl",warm=3)
    return result


def run(seconds,usb,links_only=False):
    base=LOCAL/"logs"/time.strftime("pixel-codecs-%Y%m%d-%H%M%S")
    base.mkdir()
    print("Measurements:",base.name,flush=True)
    with connection():
        digest=verify()
        if not foreground("Player") or not all((PAIR_DIR/n).is_file() for n in ("server.pem","device.key")):
            raise RuntimeError("Open the previously paired Pixel Stream app with metrics enabled")
        ip=wifi_pair()[0]
        cfg=credentials()
        size=(1496,672)
        data=dict(app_sha256=digest,device="Pixel 8 Pro",source="TouchScope",guest_internet=False,
                  cores=6,seconds_requested=seconds,stream_dll_sha256=hashlib.sha256(
                      (LOCAL/"bin/stream.dll").read_bytes()).hexdigest(),runs=[])
        with machine(base,gpu=True,window=True,size=size,audio=True,cores=6) as window:
            scope(False)
            with open_relay(*size,base) as pipe:
                trials=[("hevc",False),("hevc",True),("h264",False),("av1",False),("hevc",False)]
                if links_only:
                    trials=[("hevc",False)]
                def measure(codec,changes,via_usb):
                    ensure_source()
                    activity="UsbSetup" if via_usb else "Player"
                    if not foreground("Player"):
                        raise RuntimeError("Test receiver no longer active")
                    mode=Mode(size,size,0,120,12,codec,True,scope=True,changes=changes)
                    folder=base/str(len(data["runs"])+1)
                    folder.mkdir()
                    dest="127.0.0.1" if via_usb else ip
                    result=asyncio.run(test(window,pipe,folder,mode,cfg,dest,seconds,activity))
                    data["runs"].append(result)
                    (base/"report.json").write_text(json.dumps(data,indent=2)+"\n")
                    groups=result["sessions"]
                    print(codec,changes,result["transport"],len(groups),"sessions",
                          groups[-1].get("encode_fps") if groups else None,result.get("surface_tail"),flush=True)
                    if not groups and foreground(activity):
                        if via_usb:
                            return
                        read("am start -S -n "+PACKAGE+"/.Player")
                        time.sleep(1)
                for codec,changes in trials:
                    measure(codec,changes,False)
                if usb and foreground("Player") and verify()==digest:
                    with reverse(PORT):
                        try:
                            measure("hevc",False,True)
                        finally:
                            if foreground("UsbSetup"):
                                read("am start -S -n "+PACKAGE+"/.Player")


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--seconds",type=int,choices=range(16,91),default=24)
    cli.add_argument("--usb",action="store_true",help="Include ADB reverse, restore saved Wi-Fi session afterwards")
    cli.add_argument("--links-only",action="store_true",help="Compare HEVC over Wi-Fi and ADB reverse only")
    args=cli.parse_args()
    run(args.seconds,args.usb or args.links_only,args.links_only)
