"""Isolated LineageOS 24 for x86_64 on WHPX with a system-wide ARM64 native bridge."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
import hashlib
import json
import mmap
import re
import socket
import subprocess
import time

from bliss_run import QEMU, HASHES
from boot_timing import mark
from build_lineage_teto import BASE, IMAGE, DISKS, ORIGINAL, TETO_HASH, verify
from guest import adb, shell
from lineage_run import QDIR, disk_format, qemu_guest
from sdk import LOCAL
import compat

FW = BASE / "share/edk2-x86_64-code.fd"
SERVER, PORT = 5057, 5662
SERIAL = f"127.0.0.1:{PORT}"
PROFILE = BASE / "setup"
PREPARED = BASE / "game"
SAVED = BASE / "profile-play"
FAST = BASE / "fast-v1"
ACTIVE = FAST / "active.json"
ARENA = BASE / "arena-v1"
READY = PREPARED / "installed.json"
MID = (2244,1008)
PADDED = (2248,1008)
IMAGE_SHA256 = "72d692d8ba655ec3725337e652ebfee230bcd77bb93150667cfd144dd5c38fdd"
BLOCKS_SHA256 = "697fd3df2953a7701e29879afcc978aed43f9d6d0ad33f7a7960bbc978138ee4"


def block_digest(path, block=16*1024**2):
    # SHA-256 of the ordered, binary SHA-256 digests of all blocks, including the tail.
    with path.open("rb") as stream, mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as data:
        def part(offset):
            return hashlib.sha256(memoryview(data)[offset:offset+block]).digest()
        with ThreadPoolExecutor(max_workers=8) as pool:
            return hashlib.sha256(b"".join(pool.map(part,range(0,len(data),block)))).hexdigest()


def verify_image(path, expected):
    if expected!=IMAGE_SHA256:
        verify(path,expected)
    elif path.stat().st_size!=5*1024**3 or block_digest(path)!=BLOCKS_SHA256:
        raise ValueError(f"Unexpected input {path.name}")


def overlay(folder, name, path, fmt, create):
    target = folder / (name + ".qcow2")
    if not target.is_file():
        if not create:
            raise FileNotFoundError(f"Missing guest disk: {target}")
        folder.mkdir(exist_ok=True)
        tool = QDIR / "qemu-img.exe"
        verify(tool, "ffcf67d362d9c740b0b72847240ac2d724d58a21053b5c850ee906bce85e5cd9")
        subprocess.run([tool, "create", "-q", "-f", "qcow2", "-b", path, "-F", fmt, target],
                       check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    return target


def arena_disk(marker):
    """Resolve the single-game disks as a unit. Never recreate a missing member."""
    location=ARENA/"play"
    if marker not in (ARENA/"ready.json",ARENA/"active.json") or marker.resolve()!=marker:
        raise ValueError("Invalid Arena profile marker")
    if json.loads(marker.read_text())!={"version":1,"profile":"arena","base":json.loads(READY.read_text())}:
        raise ValueError("Unexpected Arena profile manifest")
    for name in ("vda","vda-cvt","vdb","efi"):
        disk=location/(name+".qcow2")
        if not disk.is_file() or disk.resolve()!=disk:
            raise FileNotFoundError("Missing or redirected Arena disk")
    return location


def disk_set(profile, stage=None):
    if profile=="play" and stage=="arena":
        if (ARENA/"active.json").exists() or (ARENA/"ready.json").exists():
            raise ValueError("Cannot stage a completed Arena profile")
        return ARENA/"play"
    if stage is not None:
        if stage not in ("temporary","play") or stage!=profile or ACTIVE.exists():
            raise ValueError("Invalid offline staging profile")
        return FAST / stage
    if profile=="play" and (ARENA/"active.json").exists():
        return arena_disk(ARENA/"active.json")
    if profile in ("temporary","play") and ACTIVE.exists():
        if json.loads(ACTIVE.read_text())!={"version":1,"base":json.loads(READY.read_text())}:
            raise ValueError("Unexpected WHPX profile manifest")
        # The saved display child may contain both system fixes and persistent metadata.
        # Recreating it from the parent would silently discard those changes.
        if profile=="play" and not (FAST/profile/"vda-cvt.qcow2").is_file():
            raise FileNotFoundError("Missing fast WHPX display disk")
        return FAST / profile
    return None


def drive(name, *, setup, stock, profile=None, panel_hz=75, size=(1280,720), selected=None, staging=False):
    if name == "vda" and not stock:
        path, fmt = IMAGE, "raw"
        meta = json.loads((BASE/"disk.json").read_text())
        if (meta["source"], meta["bridge"]) != (ORIGINAL, TETO_HASH):
            raise ValueError("Unexpected system manifest")
        verify_image(path, meta["disk"])
        mark("image_checked")
    else:
        path = BASE / (name + ".qcow2" if name != "efi" else "efi_vars.fd")
        verify(path, DISKS[path.name])
        fmt = disk_format(path)
    if stock:
        return f"file={path},format={fmt},snapshot=on"
    target = overlay(PROFILE, name, path, fmt, setup)
    if profile:
        target = overlay(PREPARED, name, target, "qcow2", profile=="prepare")
        if selected is not None:
            target = overlay(selected, name, target, "qcow2", False)
            if target.resolve()!=target:
                raise ValueError("Unexpected WHPX profile path")
        elif profile=="play":
            target = overlay(SAVED, name, target, "qcow2", True)
        if name=="vda" and (profile=="play" or panel_hz>=120 or selected and not staging):
            from mode_probe import panel_disk
            target=panel_disk(target,panel_hz>=120,size,panel_hz)
    writable = setup or profile in ("prepare","play") or staging
    return f"file={target},format=qcow2" + ("" if writable else ",snapshot=on")


def command(qmp_port, *, setup=False, stock=False, gpu="virtio", cores=6, profile=None,
            size=(1280,720), panel_hz=75, gate=None, pcm=None, stage=None):
    if cores not in (4, 5, 6, 8) or gpu not in ("sdl", "virtio"):
        raise ValueError("Invalid machine configuration")
    if profile not in (None,"prepare","play","temporary") or profile and (setup or stock or gpu!="sdl"):
        raise ValueError("Invalid x64 profile")
    if gate is not None and (profile not in ("play","temporary") or not gate.args):
        raise ValueError("A filtered network requires a prepared guest")
    if stage is not None and (gate is not None or stage=="temporary" and panel_hz>=120):
        raise ValueError("Staging requires offline base disks")
    if setup and not stock and PREPARED.exists() or profile=="prepare" and (READY.exists() or SAVED.exists()):
        raise ValueError("Refusing to write a backing disk with dependent profiles")
    if profile in ("play","temporary") and (not READY.is_file() or
            json.loads(READY.read_text()) != json.loads((BASE/"disk.json").read_text())):
        raise ValueError("Сначала выполните python tools/virtio_x64.py --test prepare")
    if size not in ((1280,720),(1496,672),(1122,504),MID,PADDED,(2992,1344)) or panel_hz not in (60,75,120,240) or (
            panel_hz!=75 and size not in ((1496,672),MID,PADDED,(2992,1344))) or panel_hz>=120 and profile not in ("play","temporary"):
        raise ValueError("Unsupported display mode")
    if panel_hz==240 and size not in ((1496,672),MID):
        raise ValueError("240 Hz requires 1496x672 or 2244x1008")
    padded=size==MID and panel_hz>=120
    title="PixelStreamARM64-WHPX" + ("-Pad2" if padded else "")
    if padded:
        size=PADDED
    verify(QEMU, HASHES["qemu/qemu-system-x86_64.exe"])
    verify(FW, "3c50ff1f61152d1d859c091714b2eb491fcaba53aefdb6449714de12cc31dfae")
    selected=disk_set(profile,stage)
    disks = {name: drive(name, setup=setup, stock=stock, profile=profile, panel_hz=panel_hz,size=size,
                         selected=selected,staging=stage is not None)
             for name in ("vda","vdb","efi")}
    display, device = ("sdl,gl=on,window-close=off", "virtio-gpu-gl-pci") if gpu=="sdl" else ("none","virtio-gpu-pci")
    if panel_hz==60:
        device += ",edid=off"
    sound = (f"wav,id=audio0,out.frequency=48000,out.channels=2,out.format=s16,path={pcm}"
             if pcm else "none,id=audio0")
    cmd = [QEMU, "-L", QDIR / "share", "-nodefaults", "-no-user-config",
           "-machine", "q35", "-cpu", "max", "-accel", "whpx", "-smp", str(cores), "-m", "6144",
           "-name", title, "-display", display, "-device", f"{device},xres={size[0]},yres={size[1]}",
           "-drive", f"if=pflash,unit=0,file={FW},format=raw,readonly=on",
           "-drive", "if=pflash,unit=1," + disks["efi"]]
    for i, name in enumerate(("vda","vdb")):
        cmd += ["-drive", f"if=none,id={name},"+disks[name],
                "-device", f"virtio-blk-pci,drive={name},bootindex={i}"]
    if setup:
        cmd += ["-device","qemu-xhci,id=usb-bus","-device","usb-tablet,bus=usb-bus.0",
                "-device","usb-kbd,bus=usb-bus.0"]
    return cmd + ["-device", "virtio-net-pci,netdev=lan",
                  "-netdev", f"user,id=lan,restrict={'off' if gate is not None else 'on'},ipv6=off,hostfwd=tcp:{SERIAL}-:5555",
                  *(gate.args if gate is not None else []),
                  "-device","virtio-serial-pci","-device","virtio-rng-pci",
                  "-audiodev",sound,"-device","intel-hda","-device","hda-output,audiodev=audio0",
                  "-serial","file:serial.txt","-qmp",f"tcp:127.0.0.1:{qmp_port}","-no-reboot"]


def default_menu_visible(data):
    # Accept only the first countdown of the normal boot option in the current serial log.
    plain=re.sub(rb"\x1b\[[0-9;?=]*[a-zA-Z]",b"",data)
    if b"Booting `" in plain or b"Loading parameters" in plain or b"Linux version" in plain:
        return False
    highlighted=re.findall(rb"\x1b\[\d+;3H\*([^\x1b\r\n]{1,120})",data)
    return (len(highlighted)==1 and highlighted[0].strip()==b"LineageOS 24.0"
            and b"The highlighted entry will be executed automatically in 10s." in plain)


def boot_default(monitor,logdir,stop):
    path=logdir/"serial.txt"
    begin=time.monotonic()
    while time.monotonic()-begin<4:
        if (logdir/"stop.txt").exists() or stop and stop.is_set():
            return
        try:
            with path.open("rb") as f:
                data=f.read(16384)
        except OSError:
            data=b""
        if default_menu_visible(data):
            with suppress(RuntimeError):
                monitor.navigate("ret")
                mark("grub_accepted")
                print("WHPX normal boot menu accepted",round(time.monotonic()-begin,3),flush=True)
            return
        if b"Booting `" in data or b"Linux version" in data:
            return
        time.sleep(.04)


def boot_signal(logdir):
    # Connecting through slirp before DHCP can leave an offline ADB transport for 15 s.
    # The serial event is only a hint. Always confirm readiness over the private channel.
    try:
        with (logdir / "serial.txt").open("rb") as stream:
            stream.seek(max(0, stream.seek(0, 2) - 131072))
            return b"processing action (sys.boot_completed=1)" in stream.read()
    except OSError:
        return False


def check_guest(response, stock):
    props = response.splitlines()
    if (len(props)!=5 or props[0]!="virtio_x86_64" or props[3:]!=["CP2A.260605.016","Enforcing"]
            or not stock and props[1:3]!=["x86_64,arm64-v8a","libberberis_arm64.so"]):
        raise RuntimeError("Unexpected OS or translator")
    print("Guest",props[:4],props[4],flush=True)


def ready(proc, monitor, logdir, *, setup, stock, stop=None, prepared=False):
    origin = time.monotonic()
    action = logdir / "setup.txt"
    next_screen = next_connect = 0
    connect = not setup
    signaled = not prepared
    previous = None
    while (elapsed:=time.monotonic()-origin) < (1500 if setup else 240):
        if proc.poll() is not None:
            raise RuntimeError(f"VM stopped, code {proc.returncode}")
        if (logdir / "stop.txt").exists() or stop and stop.is_set():
            raise InterruptedError("Stopped by operator")
        if setup and action.is_file():
            value = action.read_text(encoding="utf-8-sig").strip()
            action.unlink()
            if value=="adb":
                connect=True
            elif value!="screen":
                monitor.navigate(value)
                time.sleep(.65)
            next_screen=0
        if setup and elapsed>=next_screen:
            with suppress(RuntimeError):
                monitor.screen()
            next_screen=elapsed+4
        if not signaled and (boot_signal(logdir) or elapsed>=15):
            mark("android_signal" if elapsed<15 else "serial_fallback")
            signaled=True
        if connect and signaled and (prepared or elapsed>6) and elapsed>=next_connect:
            next_connect=elapsed+(.25 if prepared else 2)
            with suppress(subprocess.TimeoutExpired):
                state=adb("get-state",check=False,timeout=3)
                if state!="device":
                    adb("connect", SERIAL, check=False, timeout=4)
                    if prepared:
                        state=adb("get-state",check=False,timeout=3)
                if state!=previous:
                    print("Guest ADB", state, round(elapsed,1), flush=True)
                    previous=state
                if state=="device":
                    mark("adb_ready")
                if state=="device" and shell("getprop sys.boot_completed",check=False)=="1":
                    mark("boot_completed")
                    check_guest(shell("getprop ro.product.device; getprop ro.product.cpu.abilist; "
                                      "getprop ro.dalvik.vm.native.bridge; getprop ro.build.id; getenforce"),stock)
                    if shell("settings get secure user_setup_complete")!="1":
                        if not setup:
                            raise RuntimeError("Complete VM setup first")
                        connect=False
                        continue
                    if not setup and shell("getprop init.svc.bootanim",check=False)=="running":
                        continue
                    if not setup:
                        shell("input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard",check=False)
                    shell("settings put system screen_off_timeout 1800000")
                    if not prepared:
                        time.sleep(2)
                    mark("guest_checked")
                    return
        time.sleep(.08 if prepared else .2)
    raise TimeoutError("Boot or local ADB authorization timed out")


@contextmanager
def launch(listener, logdir, *, capture=None, stop=None, gate=None, profile="temporary", **config):
    cmd = command(listener.getsockname()[1], gpu="sdl", profile=profile, gate=gate,
                  pcm=getattr(capture, "pipe", None), **config)
    with qemu_guest(listener, logdir, cmd, SERVER, PORT, "LineageOS x86_64 WHPX",
                    capture=capture, gate=gate,
                    before_adb=(lambda monitor:boot_default(monitor,logdir,stop))
                    if profile in ("temporary","play") else None) as (proc, mon):
        hz=config.get("panel_hz",75)
        padded=hz>=120 and config.get("size")==MID
        try:
            ready(proc, mon, logdir, setup=False, stock=False, stop=stop,prepared=profile in ("temporary","play"))
            if "Override size: 2244x1008" in shell("wm size"):
                shell("wm size reset")
            if hz>=120:
                from mode_probe import select_rate
                select_rate(PADDED if padded else config["size"],hz)
            if padded:
                shell("wm size 2244x1008")
            yield proc, mon
        finally:
            if proc.poll() is None:
                if capture:
                    capture.close()
                if padded:
                    with suppress(Exception):
                        shell("wm size reset",timeout=8)
                with suppress(Exception):
                    shell("sync; reboot -p", timeout=12, check=False)
                    proc.wait(timeout=35)


def prepare(logdir):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        listener.bind(("127.0.0.1",0))
        listener.listen(1)
        listener.settimeout(30)
        with launch(listener, logdir, profile="prepare", size=(1496,672)) as (proc,_):
            print(shell("wm size; dumpsys SurfaceFlinger | grep -m1 GLES:"),flush=True)
            paths = compat.verify(pixel=True)
            print("Installing the verified five splits locally...",flush=True)
            status=adb("install-multiple","-r","--no-incremental",*paths,timeout=900)
            if "Success" not in status:
                raise RuntimeError(status)
            pkg=compat.PACKAGE
            info=shell(f"dumpsys package {pkg} | grep -E 'primaryCpuAbi=|versionCode=|splits='")
            print(info,flush=True)
            if "versionCode=70888 " not in info or "primaryCpuAbi=arm64-v8a" not in info:
                raise RuntimeError("Unexpected game version or ABI")
            shell(f"pm revoke {pkg} android.permission.POST_NOTIFICATIONS; "
                  f"pm set-permission-flags {pkg} android.permission.POST_NOTIFICATIONS user-set user-fixed")
            shell("sync")
        if proc.returncode:
            raise RuntimeError("VM did not exit cleanly")
        READY.write_bytes((BASE / "disk.json").read_bytes())
        print("Offline WHPX base ready",flush=True)


@contextmanager
def boot(image, logdir, *, gpu="virtio", vulkan=None, setup=False, stock=False):
    if image!="lineage24-x64" or vulkan is not None:
        raise ValueError("Unexpected machine")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        listener.bind(("127.0.0.1",0))
        listener.listen(1)
        listener.settimeout(30)
        cmd = command(listener.getsockname()[1], setup=setup, stock=stock, gpu=gpu)
        with qemu_guest(listener,logdir,cmd,SERVER,PORT,"LineageOS x86_64 WHPX") as (proc, mon):
            ready(proc,mon,logdir,setup=setup,stock=stock)
            yield


if __name__=="__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--test",choices=["setup","stock","info","game","graphics","fault","prepare"],required=True)
    cli.add_argument("--gpu",choices=["sdl","virtio"],default="virtio")
    cli.add_argument("--runs",type=int,choices=range(1,4),default=2)
    cli.add_argument("--seconds",type=int,default=35)
    args=cli.parse_args()
    args.image="lineage24-x64"
    if args.test=="game":
        args.pixel_splits,args.no_vulkan,args.launcher=True,None,True
        raise SystemExit(compat.main(args,boot))
    if args.test=="prepare":
        prepare(LOCAL/"logs"/time.strftime("virtio-x64-prepare-%Y%m%d-%H%M%S"))
    elif args.test=="fault":
        import fault_run
        fault_run.measure(args.image,boot)
    elif args.test=="graphics":
        import control_run
        from functools import partial
        control_run.main(args.image,args.seconds,boot_guest=partial(boot,gpu=args.gpu),expected=None)
    else:
        logdir=LOCAL/"logs"/time.strftime("virtio-x64-"+args.test+"-%Y%m%d-%H%M%S")
        with boot(args.image,logdir,gpu=args.gpu,setup=args.test in ("setup","stock"),stock=args.test=="stock"):
            info=compat.describe()
            (logdir/"system.json").write_text(json.dumps(info,indent=2))
            print({k:info[k] for k in ("abis","gles","android","bridge","pixels")},flush=True)
            if args.test=="setup":
                shell("sync")
