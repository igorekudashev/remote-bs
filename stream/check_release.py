"""Run the signed client via its normal pairing form in our private receiver AVD."""
import asyncio
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import shlex
import sys
import time
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"),str(ROOT/".local/streamdeps"),str(ROOT)]
from sdk import LOCAL
import compat
import guest
from stream.lab import source, client, DEVICE, SCREEN, Capture, SOURCE, Server, Mode, PORT, open_relay, credentials

APK = ROOT/"dist/PixelStream.apk"
PACKAGE = "dev.local.pixelstream"


@contextmanager
def receiver(logdir):
    with guest.private_endpoint(*DEVICE), guest.boot("play34",logdir/"receiver"):
        if guest.shell("pm path "+PACKAGE, check=False).startswith("package:"):
            raise RuntimeError("Test receiver already has a client, refusing to replace it")
        guest.shell("settings put secure immersive_mode_confirmations confirmed")
        if "Success" not in guest.adb("install","--no-incremental",APK):
            raise RuntimeError("Release install failed")
        name="tcp:"+str(PORT)
        try:
            guest.adb("reverse","--no-rebind",name,name)
            yield
        finally:
            guest.adb("reverse","--remove",name,check=False)
            guest.adb("uninstall",PACKAGE,check=False)


def launch():
    guest.shell("am start -W -n "+PACKAGE+"/.Player")
    time.sleep(1)
    if PACKAGE not in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
        raise RuntimeError("Release client is not in the foreground")


def pair(code):
    launch()
    xml=""
    for _ in range(3):
        state=guest.shell("uiautomator dump /data/local/tmp/release-form.xml",timeout=30,check=False)
        xml=guest.shell("cat /data/local/tmp/release-form.xml",check=False)
        if "</hierarchy>" in xml:
            break
        print("Form dump:",state[:150],flush=True)
        time.sleep(1)
    if "</hierarchy>" not in xml:
        raise RuntimeError("Cannot read the pairing form")
    tree=ElementTree.fromstring(xml[xml.index("<hierarchy"):xml.index("</hierarchy>")+12])
    nodes=[e.attrib for e in tree.iter("node") if e.get("package")==PACKAGE]
    def fields(kind):
        return [e for e in nodes if e["class"]=="android.widget."+kind]
    def tap(node):
        x,y,r,b=map(int,re.findall(r"\d+",node["bounds"]))
        if r<=x or b<=y:
            raise RuntimeError("Empty form bounds")
        if PACKAGE not in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
            raise RuntimeError("Unexpected foreground window")
        guest.shell(f"input tap {(x+r)//2} {(y+b)//2}")
    address,key=fields("EditText")
    if key["password"]!="true" or address["password"]!="false":
        raise RuntimeError("Unexpected pairing form fields")
    metrics,auto,overlay=fields("CheckBox")
    tap(metrics)
    tap(auto)
    if overlay["checked"]!="true":
        tap(overlay)
    tap(address)
    guest.shell("input text 127.0.0.1; input keyevent TAB")
    if PACKAGE not in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
        raise RuntimeError("Pairing form lost focus")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}",code):
        raise ValueError("Malformed temporary token")
    guest.shell("input text "+code,check=False)
    if "mInputShown=true" in guest.shell("dumpsys input_method"):
        guest.shell("input keyevent BACK")
        time.sleep(.6)
    tap(fields("Button")[0])


def measure_manual(steps=5,swipe=True):
    if guest._target.get()!=DEVICE:
        raise RuntimeError("Not the private receiver")
    for _ in range(steps):
        if PACKAGE not in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
            raise RuntimeError("Client no longer focused")
        if swipe:
            guest.shell("input swipe 520 520 520 520 490")
        else:
            guest.shell("input motionevent DOWN 520 520 && sleep 0.55 && input motionevent UP 520 520")
        time.sleep(.65)
    time.sleep(1.8)
    pattern=r"Отклик до кадра · (\d+) +P50 (\d+) +P95 (\d+) мс +Пропуск (\d+)"
    label=guest.shell("dumpsys activity "+PACKAGE+"/.Player | grep 'PSMARK '",check=False)
    found=re.search(pattern,label)
    if found:
        return dict(zip(["completed","p50_ms","p95_ms","missed"],map(int,found.groups())))
    for _ in range(3):
        guest.shell("uiautomator dump /data/local/tmp/release-marker.xml",timeout=30,check=False)
        xml=guest.shell("cat /data/local/tmp/release-marker.xml",check=False)
        found=re.search(pattern,xml)
        if found:
            return dict(zip(["completed","p50_ms","p95_ms","missed"],map(int,found.groups())))
    raise RuntimeError("Missing visual marker statistics: "+label[:100])


def presents():
    layers=guest.shell("dumpsys SurfaceFlinger --list").splitlines()
    timestamps=set()
    for layer in map(compat.layer_name,layers):
        if "SurfaceView" in layer and PACKAGE in layer:
            data=guest.shell("dumpsys SurfaceFlinger --latency "+shlex.quote(layer))
            timestamps.update(compat.present_times(data))
    return sorted(timestamps)


async def verify(directory, pipe):
    cfg=credentials(lab=True)
    mode=Mode(SOURCE,(1496,672),1,120,16,"hevc",scope=True)
    host=Server(Capture(),pipe,mode,cfg,directory)
    await host.start("127.0.0.1")
    rows=[]
    try:
        for i in range(2):
            await asyncio.to_thread(client, launch if i else lambda:pair(cfg[2]))
            for _ in range(100):
                if host.link or host.failure:
                    break
                await asyncio.sleep(.1)
            if not host.link:
                raise RuntimeError("Player did not authenticate and initialize a decoder")
            await asyncio.sleep(7)
            stamps=await asyncio.to_thread(client,presents)
            if len(stamps)<10 or not host.link or host.link.sequence<20:
                raise RuntimeError("Missing video on client")
            rows.append(dict(start="automatic" if i else "form",frames_sent=host.link.sequence,
                             surface=compat.summary(stamps),actual_present_ns=stamps))
            print(rows[-1]["start"],rows[-1]["surface"],flush=True)
            if i:
                with guest.private_endpoint(5049,"emulator-5582"):
                    if (SCREEN not in guest.shell("dumpsys window | grep -m1 mCurrentFocus")
                            or guest.shell("pidof "+compat.PACKAGE,check=False)):
                        raise RuntimeError("Expected the dedicated TouchScope guest")
                rows[-1]["touchscope"]=await asyncio.to_thread(client,measure_manual)
                print("TouchScope:",rows[-1]["touchscope"],flush=True)
            await asyncio.to_thread(client,lambda: guest.shell("am force-stop "+PACKAGE))
            await asyncio.sleep(.7)
        data=dict(apk_sha256=hashlib.sha256(APK.read_bytes()).hexdigest(),
                  host=host.log,mode=mode.__dict__,sessions=rows)
        (directory/"release.json").write_text(json.dumps(data,indent=2)+"\n")
    finally:
        await host.close()


if __name__=="__main__":
    path=LOCAL/"logs"/time.strftime("stream-release-%Y%m%d-%H%M%S")
    with source(path,True),open_relay(2244,1008,path) as stream,receiver(path):
        asyncio.run(verify(path,stream))
