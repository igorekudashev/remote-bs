"""Test the already provisioned profile with disposable overlays. No setup, reinstallation or game input."""
import argparse
import json
import os
import socket
import time
from contextlib import contextmanager, suppress

import compat
import control_run
import guest
import lineage_run as vm
from sdk import ROOT,LOCAL


@contextmanager
def control_device(image, logdir):
    vm.verify_device()
    if guest.shell("pidof " + compat.PACKAGE,check=False):
        raise RuntimeError("Still observing game")
    logdir.mkdir(parents=True,exist_ok=False)
    yield


def probe(virgl, seconds, small, graphics, variant=None):
    vm.PROFILE="cpu"
    vm.SNAPSHOT=True
    vm.VIRGL=virgl
    if variant:
        vm.VIRGL=True
        vm.VENUS = variant=="venus"
        vm.OPENGL = variant=="gl"
        if variant=="angle-gl":
            os.environ["ANGLE_DEFAULT_PLATFORM"]="gl"
        if variant in ("sdl","sdl-es"):
            vm.SDL="es" if variant=="sdl-es" else "on"
            os.environ["ANGLE_DEFAULT_PLATFORM"]="gl"
        if variant=="angle-vk":
            os.environ["ANGLE_DEFAULT_PLATFORM"]="vulkan"
            vm.SERVER,vm.PORT,vm.SERIAL=5054,5657,"127.0.0.1:5657"
    if small:
        vm.WIDTH,vm.HEIGHT=640,360
        vm.SERVER,vm.PORT,vm.SERIAL=5054,5657,"127.0.0.1:5657"
    key="lineage-profile-"+(variant or ("virgl" if virgl else "cpu"))+"-"+str(vm.HEIGHT)
    directory=LOCAL/"logs"/time.strftime(key+"-%Y%m%d-%H%M%S")
    directory.mkdir(parents=True)
    data={"virgl":vm.VIRGL,"variant":variant,"height":vm.HEIGHT,"runs":[]}
    def save():
        (directory/"report.json").write_text(json.dumps(data,indent=2)+"\n")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        listener.bind(("127.0.0.1",0))
        listener.listen(1)
        listener.settimeout(20)
        with vm.launch(listener,directory,setup="prepared"):
            time.sleep(8)
            data["device"]=compat.describe()
            data["graphics"]=guest.shell("getprop ro.vendor.graphics; getprop ro.hardware.egl; getprop ro.hardware.vulkan")
            print(data["device"]["gles"],data["graphics"],flush=True)
            data["package"]=guest.shell(f"dumpsys package {compat.PACKAGE} | grep -E 'primaryCpuAbi=|versionCode=|splits='")
            if "versionCode=70888 " not in data["package"] or "primaryCpuAbi=arm64-v8a" not in data["package"]:
                raise RuntimeError("Waiting for installed reference game")
            (directory/"home.png").write_bytes(guest.adb("exec-out","screencap","-p",raw=True,timeout=60))
            save()
            guest.shell("wm dismiss-keyguard",check=False)
            sub=directory/"1"
            sub.mkdir()
            try:
                data["runs"].append(compat.observe(sub,seconds,launcher=True))
                save()
            finally:
                guest.shell("am force-stop " + compat.PACKAGE,check=False)
            if graphics:
                try:
                    control_run.main(key,60,boot_guest=control_device,expected=None)
                except RuntimeError as err:
                    data["graphics_error"]=str(err).split(", see ")[0]
                    save()
                    print("Control error:",err)
    dest=ROOT/"results/latest"/(key+".json")
    dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps(data,indent=2)+"\n")
    print(dest,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--virgl",action="store_true")
    p.add_argument("--variant",choices=["venus","angle-vk","angle-gl","gl","sdl","sdl-es"])
    p.add_argument("--small",action="store_true")
    p.add_argument("--graphics",action="store_true")
    p.add_argument("--seconds",type=int,choices=range(5,301),default=100)
    args=p.parse_args()
    probe(args.virgl,args.seconds,args.small,args.graphics,args.variant)
