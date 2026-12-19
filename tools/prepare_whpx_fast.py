"""Prepare independent, reversible WHPX overlays from a stopped local installation."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
import time

import guest
import mode_probe as panel
import virtio_x64 as vm
from boot_timing import record
from sdk import LOCAL


IMG = vm.QDIR / "qemu-img.exe"
SOURCES = ("vda.qcow2","vdb.qcow2","efi.qcow2")
PROFILES = ("temporary","play")
HOME = LOCAL/"stream/home.apk"
HOME_ACTIVITY = "dev.local.streamhome/.Home"
RESOLVE_HOME = "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME"
DISABLED = (
    "com.android.deskclock",
    "com.android.devicediagnostics",
    "com.android.dynsystem",
    "org.lineageos.updater",
    "com.stevesoltys.seedvault",
    "org.calyxos.backup.contacts",
    "com.android.providers.calendar",
    "org.lineageos.audiofx",
    "com.android.federatedcompute.services",
    "com.android.ondevicepersonalization.services",
    "com.android.launcher3",
)


def replace_once(data, before, after):
    if data.count(before)!=1:
        raise ValueError("Unexpected LineageOS configuration")
    return data.replace(before,after)


def early_egl(data):
    data=replace_once(data,b"on property:ro.vendor.graphics=mesa\n",
                      b"on early-boot && property:ro.vendor.graphics=mesa\n")
    return data.replace(b"#    setprop ro.surface_flinger.native_window_buffers_format 5\n",b"",1)


def early_allocator(data):
    # virtgpu_detect runs synchronously during late-fs. Apply its result before class_start hal.
    selector=b"property:ro.vendor.graphics.gpu=virtio_gpu && property:ro.vendor.graphics=mesa\n"
    data=replace_once(data,b"on "+selector,b"on post-fs-data && "+selector)
    data=replace_once(data,b"on property:ro.hardware.vulkan=*",b"on early-boot && property:ro.hardware.vulkan=*")
    return replace_once(data,b"    # Mount everything that does not require fsck\n",b"")


def no_animation(data):
    comment=b"# from variable PRODUCT_SYSTEM_PROPERTIES"
    return replace_once(data,comment,b"debug.sf.nobootanimation=1".ljust(len(comment)))


def on_demand(data):
    return replace_once(data,b"    class hal\n",b" disabled\n class hal\n").replace(b"\n    ",b"\n ")


# Existing, uncompressed ext4 file contents in this exact build. Keep each inode's size.
BLOCKS = (
    (2914828288,"c4ce7fc881e7bcd439ec6cf677366aff666a39c46a5f83a2303f0cbb3b1eb17b",early_egl),
    (2914832384,"06b669a3d1b32c277eea8ce3974d1786d938cd5579c6dc139e08b0eb5def6d36",early_allocator),
    (1387282432,"716c638dc0ed172e910844b40878c49229cd11e6ab3df7e9f9db1d60c4dda720",no_animation),
    (2914795520,"af439958591cffa147b0a2e9b85f54e8098697657ad6d4cb840862e15b8542d4",on_demand),
)


def edit_block(data, expected, transform):
    if len(data)!=4096 or hashlib.sha256(data).hexdigest()!=expected:
        raise ValueError("Refusing to edit a different LineageOS build")
    body=data.partition(b"\0")[0]
    changed=transform(body)
    if len(changed)>len(body) or changed==body:
        raise ValueError("Invalid change to an ext4 file")
    return changed.ljust(len(body))+data[len(body):]


def patch_system(disk):
    if (disk.parent not in (vm.FAST/"play",vm.FAST/"temporary") or disk.resolve()!=disk or
            disk.name not in ("vda.qcow2","vda-cvt.qcow2") or vm.ACTIVE.exists()):
        raise ValueError("Only a new system overlay may be edited")
    vm.verify(panel.IO,panel.IO_HASH)
    edits=[(offset,edit_block(panel.read_sector(disk,offset,4096),digest,fn))
           for offset,digest,fn in BLOCKS]
    with TemporaryDirectory(dir=disk.parent) as temp:
        for offset,block in edits:
            (Path(temp)/"block.bin").write_bytes(block)
            panel.io_command(disk,f"write -q -s block.bin {offset} 4096",readonly=False,cwd=temp)
            if panel.read_sector(disk,offset,4096)!=block:
                raise RuntimeError("System overlay verification failed")


def image_tool(*args):
    return subprocess.check_output([IMG,*args],creationflags=subprocess.CREATE_NO_WINDOW,timeout=180)


def clone(profile):
    if profile not in PROFILES:
        raise ValueError("Invalid WHPX profile")
    dest=vm.FAST/profile
    dest.mkdir()
    if profile=="play" and vm.SAVED.exists():
        # Copy every mutable layer, including the display child. Its absolute backing
        # path must point to the copied vda before we change any system blocks.
        names=list(SOURCES)
        if (vm.SAVED/"vda-cvt.qcow2").exists():
            names.append("vda-cvt.qcow2")
        for name in names:
            source=vm.SAVED/name
            child=dest/name
            info=json.loads(image_tool("info","--output=json",source))
            parent=vm.SAVED/"vda.qcow2" if name=="vda-cvt.qcow2" else vm.PREPARED/name
            if source.resolve()!=source or Path(info["full-backing-filename"])!=parent:
                raise ValueError("Unexpected WHPX disk chain")
            shutil.copyfile(source,child)
            if name=="vda-cvt.qcow2":
                image_tool("rebase","-f","qcow2","-F","qcow2","-b",dest/"vda.qcow2",child)
            image_tool("compare","-q",source,child)
    else:
        for name in SOURCES:
            vm.overlay(dest,Path(name).stem,vm.PREPARED/name,"qcow2",True)
    disk=dest/"vda-cvt.qcow2"
    patch_system(disk if disk.exists() else dest/"vda.qcow2")


@contextmanager
def offline(profile):
    log=LOCAL/"logs"/time.strftime("fast-"+profile+"-%Y%m%d-%H%M%S")
    log.mkdir()
    with socket.socket() as listener, record(log,time.perf_counter()):
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        listener.bind(("127.0.0.1",0))
        listener.listen(1)
        listener.settimeout(20)
        mode=dict(size=vm.MID,panel_hz=240) if profile=="play" else dict(size=(1496,672))
        with vm.launch(listener,log,profile=profile,stage=profile,cores=8,**mode) as (proc,_):
            if guest._target.get()!=guest.WHPX_ENDPOINT:
                raise RuntimeError("Unexpected private endpoint")
            if "virgl" not in guest.shell("dumpsys SurfaceFlinger | grep -m1 GLES:"):
                raise RuntimeError("Missing VirGL")
            yield
            guest.shell("sync")
        if proc.returncode!=0:
            raise RuntimeError("Unclean exit while preparing WHPX")
        serial=(log/"serial.txt").read_bytes()
        if serial.count(b"starting service 'surfaceflinger'")!=1 or b"received SIGABRT" in serial:
            raise RuntimeError("Unexpected native service restart")


def check_settings():
    if HOME_ACTIVITY not in guest.shell(RESOLVE_HOME).splitlines():
        raise RuntimeError("Pixel Stream home was not selected")
    disabled=set(guest.shell("pm list packages --user 0 -d").splitlines())
    missing=[pkg for pkg in DISABLED if "package:"+pkg not in disabled]
    if missing:
        raise RuntimeError(f"Android did not persist package settings: {missing}")
    if guest.shell("settings get global bluetooth_on")!="0":
        raise RuntimeError("Bluetooth is still enabled")
    if guest.shell("getprop debug.sf.nobootanimation")!="1":
        raise RuntimeError("Unexpected Android system properties")


def configure(profile):
    with offline(profile):
        if "Success" not in guest.adb("install","--no-incremental",HOME):
            raise RuntimeError("Unable to install Pixel Stream home")
        guest.shell("cmd package set-home-activity --user 0 "+HOME_ACTIVITY)
        if HOME_ACTIVITY not in guest.shell(RESOLVE_HOME).splitlines():
            raise RuntimeError("Refusing to disable the only home activity")
        guest.shell("svc bluetooth disable && settings put global ble_scan_always_enabled 0")
        for key in ("window_animation_scale","transition_animation_scale","animator_duration_scale"):
            guest.shell(f"settings put global {key} 0")
        for pkg in DISABLED:
            guest.shell(f"pm disable-user --user 0 {pkg}")
        # A shell reboot does not flush PackageManager's deferred writes. This
        # pause is only for building the image. Verify on a separate cold boot.
        time.sleep(18)
        check_settings()
    with offline(profile):
        check_settings()


def prepare():
    if not HOME.is_file():
        raise FileNotFoundError("Run python stream/build_android.py --only home")
    if vm.FAST.exists():
        raise FileExistsError("Refusing to overwrite an existing WHPX profile")
    vm.verify(IMG,"ffcf67d362d9c740b0b72847240ac2d724d58a21053b5c850ee906bce85e5cd9")
    meta=json.loads(vm.READY.read_text())
    if meta!=json.loads((vm.BASE/"disk.json").read_text()) or meta["disk"]!=vm.IMAGE_SHA256:
        raise ValueError("Unexpected source image")
    vm.verify(vm.IMAGE,vm.IMAGE_SHA256)
    vm.FAST.mkdir()
    for profile in PROFILES:
        clone(profile)
        configure(profile)
    (vm.FAST/"ready.json").write_text(json.dumps({"version":1,"base":meta},indent=2))


def select(fast):
    if (vm.ARENA/"active.json").exists():
        raise RuntimeError("Return to fast-v1 with prepare_whpx_arena.py fast first")
    ready=vm.FAST/"ready.json"
    if fast:
        if not ready.is_file() or vm.ACTIVE.exists():
            raise RuntimeError("No inactive, verified fast profile")
        if json.loads(ready.read_text())!={"version":1,"base":json.loads(vm.READY.read_text())}:
            raise ValueError("Unexpected WHPX profile manifest")
        for profile in PROFILES:
            for name in (*SOURCES,"vda-cvt.qcow2") if profile=="play" else SOURCES:
                disk=vm.FAST/profile/name
                if not disk.is_file() or disk.resolve()!=disk:
                    raise ValueError("Missing or redirected WHPX disk")
        ready.rename(vm.ACTIVE)
    else:
        if ready.exists() or not vm.ACTIVE.is_file():
            raise RuntimeError("The fast profile is not active")
        vm.ACTIVE.rename(ready)


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action",choices=("build","enable","original"))
    args=cli.parse_args()
    for port in (vm.SERVER,vm.PORT):
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            test.bind(("127.0.0.1",port))
    if args.action=="build":
        prepare()
    else:
        select(args.action=="enable")
    print("WHPX profile:",vm.disk_set("play") or vm.SAVED)


if __name__=="__main__":
    main()
