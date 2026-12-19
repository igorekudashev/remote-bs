"""Build the optional, isolated single-game LineageOS disk set for Pixel Stream."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
import time

import guest
import mode_probe as panel
import prepare_whpx_fast as fast
import virtio_x64 as vm
from boot_timing import record
from sdk import LOCAL

# The running data partition is never shared with fast-v1. Keep the system
# roles used by credentials, WebView, text entry, networking and permissions.
GAME = "com.supercell.brawlstars"
DISABLED = (
    "com.android.DeviceAsWebcam",
    "com.android.bips",
    "com.android.bluetoothmidiservice",
    "com.android.bookmarkprovider",
    "com.android.calculator2",
    "com.android.dreams.basic",
    "com.android.dreams.phototable",
    "com.android.egg",
    "com.android.eyedropper",
    "com.android.printservice.recommendation",
    "com.android.wallpaper.livepicker",
    "com.android.wallpaperbackup",
    "com.google.android.apps.googlecamera.fishfood",
    "org.lineageos.aperture",
    "org.lineageos.backgrounds",
    "org.lineageos.camelot",
    "org.lineageos.canvas",
    "org.lineageos.etar",
    "org.lineageos.glimpse",
    "org.lineageos.recorder",
    "org.lineageos.twelve",
)
SETTINGS = (
    ("secure", "screensaver_enabled", "0"),
    ("secure", "doze_always_on", "0"),
    ("secure", "doze_enabled", "0"),
    ("global", "wifi_scan_always_enabled", "0"),
    ("system", "sound_effects_enabled", "0"),
    ("system", "haptic_feedback_enabled", "0"),
)
# Android places SurfaceFlinger in system-background. Leave its CPU mask,
# the HALs, networking and foreground services alone.
POLICY = {
    "/dev/cpuset/background/cpus":"0-1",
    "/dev/cpuset/restricted/cpus":"0-1",
    "/dev/cpuctl/background/cpu.shares":"256",
    "/dev/cpuctl/dex2oat/cpu.shares":"256",
    "/dev/cpuctl/top-app/cpu.shares":"2048",
}
INIT_OFFSET = 1389703168
INIT_HASH = "e5236622aa15a5405d670d1dbd678d7711f23ef298845e3689cb825c873f7f76"
FILES = (*fast.SOURCES,"vda-cvt.qcow2")


def boot_policy(data):
    # This block is in the middle of /system/etc/init/hw/init.rc. Keep
    # both partial lines at its boundaries intact. Reclaim comment space only.
    if len(data)!=4096 or hashlib.sha256(data).hexdigest()!=INIT_HASH:
        raise ValueError("This profile needs the verified LineageOS 24 init block")
    trigger=b"on property:sys.boot_completed=1\n"
    edits=b"".join(f"    write {key} {value}\n".encode() for key,value in POLICY.items())
    compact=re.sub(rb"(?m)^ *#[^\n]*\n",b"",data)
    spare=len(data)-len(compact)-len(edits)
    if spare<2:
        raise ValueError("No room for Arena policy")
    return fast.replace_once(compact,trigger,b"#".ljust(spare-1)+b"\n"+trigger+edits)


def patch(disk):
    if disk!=vm.ARENA/"play/vda-cvt.qcow2" or disk.resolve()!=disk:
        raise ValueError("Only a new Arena display overlay can be configured")
    if any((vm.ARENA/f).exists() for f in ("active.json","ready.json")):
        raise ValueError("Refusing to edit a completed Arena profile")
    vm.verify(panel.IO,panel.IO_HASH)
    data=boot_policy(panel.read_sector(disk,INIT_OFFSET,4096))
    with TemporaryDirectory(dir=disk.parent) as temp:
        (Path(temp)/"init.bin").write_bytes(data)
        panel.io_command(disk,f"write -q -s init.bin {INIT_OFFSET} 4096",readonly=False,cwd=temp)
    if panel.read_sector(disk,INIT_OFFSET,4096)!=data:
        raise RuntimeError("Arena init block verification failed")


def stopped():
    if subprocess.run(["powershell.exe","-NoProfile","-Command",
                       "if (Get-Process -Name 'qemu-system*','PixelStream' -ErrorAction SilentlyContinue) {exit 1}"],
                      creationflags=subprocess.CREATE_NO_WINDOW,timeout=10).returncode:
        raise RuntimeError("Close Pixel Stream and wait for QEMU to exit")
    for port in (vm.SERVER,vm.PORT):
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            test.bind(("127.0.0.1",port))


def clone():
    source=vm.FAST/"play"
    if vm.disk_set("play")!=source or vm.ARENA.exists():
        raise ValueError("Expected fast-v1/play and no previous Arena copy")
    vm.verify(fast.IMG,"ffcf67d362d9c740b0b72847240ac2d724d58a21053b5c850ee906bce85e5cd9")
    dest=vm.ARENA/"play"
    for name in FILES:
        disk=source/name
        expected=source/"vda.qcow2" if name=="vda-cvt.qcow2" else vm.PREPARED/name
        if disk.resolve()!=disk or Path(json.loads(fast.image_tool("info","--output=json",disk))["full-backing-filename"])!=expected:
            raise ValueError("Unexpected fast-v1 disk chain")
    dest.mkdir(parents=True)
    for name in FILES:
        disk=source/name
        copy=dest/name
        shutil.copyfile(disk,copy)
        if name=="vda-cvt.qcow2":
            fast.image_tool("rebase","-f","qcow2","-F","qcow2","-b",dest/"vda.qcow2",copy)
        fast.image_tool("compare","-q",disk,copy)
    patch(dest/"vda-cvt.qcow2")

@contextmanager
def offline(*,refresh=False):
    if refresh and vm.disk_set("play")!=vm.ARENA/"play":
        raise RuntimeError("Only the selected Arena profile may be updated")
    log=LOCAL/"logs"/time.strftime("arena-build-%Y%m%d-%H%M%S")
    log.mkdir()
    with socket.socket() as listener, record(log,time.perf_counter()):
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        listener.bind(("127.0.0.1",0))
        listener.listen(1)
        listener.settimeout(20)
        with vm.launch(listener,log,profile="play",stage=None if refresh else "arena",cores=6,
                       size=(1496,672),panel_hz=240) as (proc,_):
            if guest._target.get()!=guest.WHPX_ENDPOINT or guest.shell("getprop ro.product.device")!="virtio_x86_64":
                raise RuntimeError("Not the isolated Lineage guest")
            fast.check_settings()
            if "virgl" not in guest.shell("dumpsys SurfaceFlinger | grep -m1 GLES:"):
                raise RuntimeError("Missing VirGL")
            yield
            guest.shell("sync")
        serial=(log/"serial.txt").read_bytes()
        if proc.returncode or serial.count(b"starting service 'surfaceflinger'")!=1 or b"received SIGABRT" in serial:
            raise RuntimeError("Unexpected native service restart or guest exit")


def install_home():
    if "Success" not in guest.adb("install","--no-incremental","-r",fast.HOME):
        raise RuntimeError("Could not update the guest home with its original signing key")
    guest.shell("cmd package set-home-activity --user 0 "+fast.HOME_ACTIVITY)


def check():
    fast.check_settings()
    if "versionCode=2 " not in guest.shell("dumpsys package dev.local.streamhome | grep 'versionCode='"):
        raise RuntimeError("Build the single-game home APK first")
    disabled=set(guest.shell("pm list packages --user 0 -d").splitlines())
    missing=[pkg for pkg in DISABLED if "package:"+pkg not in disabled]
    if missing:
        raise RuntimeError(f"Unexpected active packages: {missing}")
    for scope,key,value in SETTINGS:
        if guest.shell(f"settings get {scope} {key}")!=value:
            raise RuntimeError(f"Settings mismatch: {key}")
    for key,value in POLICY.items():
        seen=guest.shell(f"cat {key}")
        if seen!=value:
            raise RuntimeError(f"Unexpected {key}: {seen!r}")
    if guest.shell("getenforce")!="Enforcing" or len(guest.shell(f"pm path {GAME}").splitlines())!=5:
        raise RuntimeError("Unexpected game installation or guest security settings")
    print("Arena verified:",len(DISABLED),"disabled packages,",len(POLICY),"CPU controls",flush=True)


def build():
    clone()
    with offline():
        install_home()
        for pkg in DISABLED:
            guest.shell("pm disable-user --user 0 "+pkg)
        for scope,key,value in SETTINGS:
            guest.shell(f"settings put {scope} {key} {value}")
        # Allow the package manager to persist the per-user state.
        time.sleep(18)
        check()
    with offline():
        check()
    with (vm.ARENA/"ready.json").open("x") as out:
        json.dump({"version":1,"profile":"arena","base":json.loads(vm.READY.read_text())},out,indent=2)


def update_home():
    with offline(refresh=True):
        install_home()
        time.sleep(5)
        check()
    with offline(refresh=True):
        check()


def select(enable):
    ready=vm.ARENA/"ready.json"
    active=vm.ARENA/"active.json"
    src,dest=(ready,active) if enable else (active,ready)
    if dest.exists() or not vm.ACTIVE.is_file():
        raise ValueError("Check current Arena and fast-v1 selections first")
    vm.arena_disk(src)
    if enable and vm.disk_set("play")!=vm.FAST/"play":
        raise RuntimeError("Missing fast-v1 fallback")
    src.rename(dest)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("build","enable","fast","update-home","status"))
    action=parser.parse_args().action
    if action!="status":
        stopped()
        if action in ("build","update-home") and not fast.HOME.is_file():
            raise FileNotFoundError("Run python stream/build_android.py --only home")
        if action=="build":
            build()
        elif action=="update-home":
            update_home()
        else:
            select(action=="enable")
    print("WHPX saved profile:",vm.disk_set("play") or vm.SAVED)


if __name__=="__main__":
    main()
