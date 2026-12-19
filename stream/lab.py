"""Two local Android guests, the second is only a receiver. Test gestures target TouchScope only."""
import argparse
import asyncio
from contextlib import contextmanager, suppress
import json
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT/".local/streamdeps"), str(ROOT)]
from sdk import LOCAL
import guest
from stream.server import Server, Mode, PORT
from stream.pair import credentials
from stream.relay import open_relay
from stream.avd import Capture, SOURCE, PORT as GRPC_PORT

DEVICE = (5056, "emulator-5586")
PACKAGE = "dev.local.pixelstream.lab"
SCREEN = "dev.local.scope"
ACTIVITY = PACKAGE + "/dev.local.pixelstream.TestPlayer"


class Marker:
    """Observe TouchScope only. Use one host clock from TLS receive to capture and input ACK."""
    def __init__(self):
        self.rows = []
        self.request = None
        self.seq = 0
        self.pending = {}

    def touch(self, action):
        if action in (0, 1):
            row = {"down":action==0}
            self.rows.append(row)
            self.request = (row, time.perf_counter())
        elif action == 3:
            self.request = None

    def pixel(self, pixels, now, enc):
        self.seq += 1
        req = self.request
        if req is None or now <= req[1]:
            return
        row, start = req
        # Inverse of the 90-degree rotation applied by the encoder.
        green = enc.green() if pixels is None else pixels[4*(round(.04*SOURCE[1])*SOURCE[0]+round(.085*SOURCE[0]))+1]
        if (green>192 if row["down"] else green<25):
            row.update(green=green, seq=self.seq, capture_ms=round((now-start)*1000,4))
            self.pending[self.seq] = req
            self.request = None

    def ack(self, seq):
        req = self.pending.pop(seq,None)
        if req:
            row,start = req
            row["ack_ms"] = round((time.perf_counter()-start)*1000,4)


@contextmanager
def source(logdir, tone):
    with guest.boot("34", logdir/"source", grpc_port=GRPC_PORT, audio=True):
        guest.shell("settings put secure immersive_mode_confirmations confirmed")
        print(guest.adb("install", "-r", "--no-incremental", LOCAL/"stream/scope.apk"))
        try:
            guest.adb("logcat", "-c")
            print(guest.shell("am start -W -n dev.local.scope/.Scope --ez tone " + str(tone).lower()),flush=True)
            time.sleep(2)
            focus = guest.shell("dumpsys window | grep -m1 mCurrentFocus")
            orientation = guest.shell("dumpsys display | grep -m1 mCurrentOrientation")
            print("Source:", focus, orientation, flush=True)
            if SCREEN not in focus or "mCurrentOrientation=1" not in orientation:
                print(guest.adb("logcat","-d","-v","raw","-s","AndroidRuntime:E")[-2200:],flush=True)
                raise RuntimeError("Scope must be visible in landscape")
            yield
        finally:
            guest.adb("uninstall", SCREEN, check=False)


@contextmanager
def receiver(logdir):
    with guest.private_endpoint(*DEVICE), guest.boot("play34", logdir/"receiver"):
        guest.shell("settings put secure immersive_mode_confirmations confirmed")
        print(guest.adb("install","-r","--no-incremental",LOCAL/"stream/client-lab.apk"))
        endpoint="tcp:"+str(PORT)
        try:
            guest.adb("reverse",endpoint,endpoint)
            yield
        finally:
            guest.adb("reverse","--remove",endpoint,check=False)
            guest.adb("uninstall",PACKAGE,check=False)


def client(cmd):
    with guest.private_endpoint(*DEVICE):
        return cmd()


async def test(cap, pipe, directory, mode, seconds, scope, reconnect, latency=False, *,
               source_device=(5049,"emulator-5582")):
    cfg = credentials(lab=True)
    label = mode.codec + "-" + str(mode.output[0]) + "-" + str(mode.fps)
    dest = directory / label
    dest.mkdir(exist_ok=True)
    server = Server(cap,pipe,mode,cfg,dest)
    if scope and latency and (mode.turn==1 or getattr(cap,"window_pid",None)):
        server.probe = Marker()
    await server.start("127.0.0.1")
    try:
        def launch():
            guest.adb("logcat", "-c")
            opts = f" --ez latency true --ei videoWidth {mode.output[0]} --ei videoHeight {mode.output[1]}" if scope and latency else ""
            guest.shell("am start -n " + ACTIVITY + " --es lab " + cfg[2] + " --ez scope " + str(scope).lower()+opts,
                        check=False)
        if scope:
            if source_device not in ((5049,"emulator-5582"),(5053,"127.0.0.1:5656")):
                raise RuntimeError("Not a private TouchScope source")
            with guest.private_endpoint(*source_device):
                if SCREEN not in guest.shell("dumpsys window | grep -m1 mCurrentFocus"):
                    raise RuntimeError("Test source not in foreground")
                guest.adb("logcat","-c")
        await asyncio.to_thread(client, launch)
        deadline = time.monotonic() + 16
        while not server.link and not server.failure and time.monotonic()<deadline:
            await asyncio.sleep(.2)
        start = time.monotonic()
        resets = 0
        if server.link:
            while time.monotonic()-start < seconds and not server.failure:
                if reconnect and not resets and time.monotonic()-start >= seconds/2 and server.link:
                    server.link.end()
                    resets += 1
                await asyncio.sleep(.25)
            screen = await asyncio.to_thread(client,lambda: guest.adb("exec-out","screencap","-p",raw=True))
            (dest/"client.png").write_bytes(screen)
        lines = await asyncio.to_thread(client, lambda:guest.adb("logcat","-d","-v","raw","-s","PixelStream:I","AndroidRuntime:E"))
        lines = lines.replace(cfg[2],"<redacted>")
        (dest/"client.txt").write_text(lines,encoding="utf-8")
        print(lines[-600:])
        events=[]
        if scope:
            with guest.private_endpoint(*source_device):
                raw = await asyncio.to_thread(guest.adb,"logcat","-d","-v","raw","-s","TouchScope:I")
                events = [s for s in raw.splitlines() if s.startswith("event=")]
                print("TouchScope:", events[:7])
                (dest/"touch.txt").write_text(raw,encoding="utf-8")
        rows=[{k:float(v) for k,v in re.findall(r"(\w+)=([0-9.]+)",s)} for s in lines.splitlines() if s.startswith("dt=")]
        result = dict(mode=mode.__dict__, decoder=[s for s in lines.splitlines() if s.startswith("decoder=")],
                      lab=True, forced_disconnects=resets, input_events=events, client=rows, host=server.log.copy())
        if latency:
            samples=[{k:float(v) for k,v in re.findall(r"(\w+)=([0-9.]+)",s)}
                     for s in lines.splitlines() if s.startswith("sample=")]
            result["input_to_pixelcopy"]=samples
            if server.probe:
                result["host_marker"]=server.probe.rows
            from measure import quantiles
            print("Lab visual samples:",len(samples),quantiles([s["ms"] for s in samples if s["ok"]]))
        (dest/"result.json").write_text(json.dumps(result,indent=2)+"\n")
        if not rows or not sum(s["rendered"] for s in rows):
            raise RuntimeError(f"No rendered frames. Check {dest}")
        return result
    finally:
        await asyncio.to_thread(client,lambda: guest.shell("am force-stop "+PACKAGE, check=False))
        await server.close()


def test_arm(screen, directory):
    mode=Mode((1280,720),(1280,720),0,30,8,"h264")
    with open_relay(1280,720,directory) as pipe, receiver(directory):
        asyncio.run(test(screen,pipe,directory,mode,86,False,False))


def main(args):
    directory=LOCAL/"logs"/time.strftime("stream-lab-%Y%m%d-%H%M%S")
    failures=[]
    with source(directory,True), open_relay(2244,1008,directory) as pipe, receiver(directory):
        for codec in args.codec:
            mode=Mode(SOURCE,(args.width,args.width*84//187),1,args.fps,args.mbps,codec,window=args.window)
            print("Testing", mode, flush=True)
            try:
                asyncio.run(test(Capture(),pipe,directory,mode,args.seconds,True,args.reconnect,args.latency))
            except RuntimeError as err:
                failures.append(str(err))
                print("Failed",err,flush=True)
    if failures:
        raise RuntimeError(failures)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--codec",nargs="+",choices=["h264","hevc","av1"],default=["h264"])
    p.add_argument("--fps",type=int,choices=[30,60,90,120],default=60)
    p.add_argument("--width",type=int,choices=[748,1122,1496,2244,2992],default=1496)
    p.add_argument("--mbps",type=int,default=16)
    p.add_argument("--window",type=int,choices=[1,2,3,4],default=4)
    p.add_argument("--seconds",type=int,default=15)
    p.add_argument("--reconnect",action="store_true")
    p.add_argument("--latency",action="store_true")
    args=p.parse_args()
    if args.reconnect and args.latency:
        p.error("Measure each connected session separately")
    main(args)
