"""An original offline launch on VirGL, streamed to a private Android decoder with no touch generation."""
import argparse
import asyncio
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tools"),str(ROOT/".local/streamdeps"),str(ROOT)]
import guest
from sdk import LOCAL
import compat
import lineage_run as vm
from stream.lab import receiver, open_relay, test, client, Mode
from stream.lineage import machine, game, scope as launch_scope


def capture(path):
    path.write_bytes(guest.adb("exec-out","screencap","-p",raw=True,timeout=45))


async def observe(screen,pipe,path,mode,seconds):
    task=asyncio.create_task(test(screen,pipe,path,mode,seconds,False,False))
    await asyncio.sleep(.8)
    try:
        if not task.done():
            await asyncio.to_thread(guest.shell,"dumpsys SurfaceFlinger --timestats -clear -enable")
            await asyncio.to_thread(game)
        start=time.monotonic()
        due=12
        while not task.done():
            elapsed=round(time.monotonic()-start,1)
            if elapsed>=due:
                focus=await asyncio.to_thread(guest.shell,"dumpsys window | grep -m1 mCurrentFocus",check=False)
                print(elapsed,focus,flush=True)
                name=str(due)+".png"
                await asyncio.to_thread(client,lambda: capture(path/("client"+name)))
                await asyncio.to_thread(capture,path/("source"+name))
                due+=19
            await asyncio.sleep(.4)
        result=await task
        stats=await asyncio.to_thread(guest.shell,"dumpsys SurfaceFlinger --timestats -dump")
        (path/"timestats.txt").write_text(stats,encoding="utf-8")
        report=await asyncio.to_thread(guest.adb,"logcat","-d","-v","brief","-s","ActivityManager:E","WindowManager:I")
        (path/"anr.txt").write_text("\n".join(x for x in report.splitlines() if compat.PACKAGE in x),encoding="utf-8")
        return result
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def probe(size,seconds,window,fps,scope=False,cores=4,performance=False,cpu="max"):
    kind="gtk" if window=="gtk" else "wgc" if window else "virgl"
    if scope:
        kind+="-scope"
    if performance:
        kind+="-fast"
    if cpu!="max":
        kind+="-"+cpu
    vm.CPU="max,pauth-impdef=on" if cpu=="max" else cpu
    path=LOCAL/"logs"/time.strftime(f"stream-{kind}-{size[0]}-%Y%m%d-%H%M%S")
    with machine(path,gpu=True,size=size,window=window,cores=cores,performance=performance) as screen:
        render=guest.shell("dumpsys SurfaceFlinger | grep -m1 GLES:")
        print(render,flush=True)
        (path/"driver.txt").write_text(render,encoding="utf-8")
        display=guest.shell("dumpsys display | grep -m1 'mBaseDisplayInfo='",check=False)
        (path/"display.txt").write_text(display,encoding="utf-8")
        if "virgl" not in render or "OpenGL ES 3" not in render:
            raise RuntimeError("Renderer mismatch")
        if scope:
            launch_scope(True)
        with open_relay(*size,path) as pipe,receiver(path):
            with guest.private_endpoint(vm.SERVER,vm.SERIAL):
                mode=Mode(size,size,0,fps,14,"hevc")
                if scope:
                    result=asyncio.run(test(screen,pipe,path,mode,seconds,True,False,True,
                                            source_device=(vm.SERVER,vm.SERIAL)))
                else:
                    result=asyncio.run(observe(screen,pipe,path,mode,seconds))
                print("Sent",sum(x["encoded"] for x in result["host"]),"frames",flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--width",type=int,choices=[640,1280,1496,2244],default=1280)
    parser.add_argument("--seconds",type=int,default=76)
    parser.add_argument("--window",action="store_true")
    parser.add_argument("--gtk",action="store_true",help="Test GTK monitor refresh propagation with VirGL")
    parser.add_argument("--scope",action="store_true",help="Run our marker scene instead of the game")
    parser.add_argument("--performance",action="store_true",help="Restrict this QEMU child to performance cores after boot")
    parser.add_argument("--fps",type=int,choices=[60,120],default=60)
    parser.add_argument("--cores",type=int,choices=[4,6,8],default=4)
    parser.add_argument("--cpu",choices=["max","cortex-a76"],default="max")
    args=parser.parse_args()
    size={640:(640,360),1280:(1280,720),1496:(1496,672),2244:(2244,1008)}[args.width]
    probe(size,args.seconds,"gtk" if args.gtk else args.window,args.fps,args.scope,args.cores,args.performance,args.cpu)
