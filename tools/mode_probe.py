"""Configure the VirtIO display in a dedicated QCOW2 child. CLI probes use a disposable VM."""
import argparse
import os
import socket
import subprocess as sp
import time
import hashlib
import json
import re
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
import virtio_x64 as vm
from guest import shell
from sdk import LOCAL

SECTOR = 0x22d4600
HASH = "7565421fed770bff304fc802897a8fabe2aaac008659565d24702537609b524e"
IO = vm.BASE / "qemu-io.exe"
IO_HASH = "f42f7edd1c7be4f71bb2a89897815ea88503d1dad8244ff206d17015321d81ba"
OPTIONS = {
    "cvt": "video=Virtual-1:1496x672M@120e",
    "cvt240": "video=Virtual-1:1496x672M@240e",
    "mid": "video=Virtual-1:2248x1008M@120e",
    "mid240": "video=Virtual-1:2248x1008M@240e",
    "full": "video=Virtual-1:2992x1344M@120e",
}

def sector(option, *, fast=False):
    with vm.IMAGE.open("rb") as f:
        f.seek(SECTOR)
        block = f.read(512)
    if hashlib.sha256(block).hexdigest()!=HASH:
        raise ValueError("Unexpected EFI boot menu")
    # Keep the existing FAT file size and all kernel parameters. Reclaim two progress messages.
    first = block.index(b"\techo 'Loading kernel")
    last = block.index(b"\teval initrd")
    line = next(s for s in block[first:last].splitlines() if s.startswith(b"\tlinux "))
    # WHPX has one framebuffer. Keep the serial console, avoid scrolling the
    # kernel log through the 240 Hz scanout before SurfaceFlinger takes over.
    video=b" "+OPTIONS[option].encode("ascii") if option is not None else b""
    line = line.rstrip() + video + (b" fbcon=map:9" if fast else b"") + b"\n"
    if len(line)>last-first:
        raise ValueError("Menu space exceeded")
    return block[:first]+line.ljust(last-first)+block[last:]

def io_command(disk,cmd,*,readonly,cwd=None):
    env=dict(os.environ,PATH=str(vm.QDIR)+os.pathsep+os.environ.get("PATH",""))
    args=[IO,"-f","qcow2"]+(["-r"] if readonly else [])+["-c",cmd,disk]
    return sp.check_output(args,cwd=cwd or disk.parent,env=env,creationflags=sp.CREATE_NO_WINDOW,
                           timeout=15,stderr=sp.STDOUT).decode("ascii","replace")


def read_sector(disk, offset=SECTOR, length=512):
    raw=io_command(disk,f"read -v {offset} {length}",readonly=True)
    rows=[line.split() for line in raw.splitlines() if re.match(r"^[0-9a-f]+:",line)]
    if length%512 or len(rows)!=length//16 or any(int(r[0][:-1],16)!=offset+i*16 for i,r in enumerate(rows)):
        raise ValueError("Unexpected disk sector layout")
    return bytes.fromhex(" ".join(" ".join(r[1:17]) for r in rows))


def make_overlay(logdir,option,backing=None,*,fast=False):
    vm.verify(IO,IO_HASH)
    if (logdir/"vda.qcow2").exists():
        raise FileExistsError("Display overlay must be new")
    tmp=vm.overlay(logdir,"vda",backing or vm.PREPARED/"vda.qcow2","qcow2",True)
    if hashlib.sha256(read_sector(tmp)).hexdigest()!=HASH:
        raise ValueError("The boot menu of this guest differs from the reference")
    expected=sector(option,fast=fast)
    (logdir/"video.bin").write_bytes(expected)
    io_command(tmp,f"write -q -s video.bin {SECTOR} 512",readonly=False)
    if read_sector(tmp)!=expected:
        raise ValueError("Display mode was not applied to the new overlay")
    return tmp


def panel_disk(parent, enabled, size, hz=120):
    # Keep one continuous chain for persistent metadata. Offline tests have separate layers.
    saved=parent in (vm.SAVED/"vda.qcow2",vm.FAST/"play/vda.qcow2",vm.ARENA/"play/vda.qcow2")
    if not saved and parent not in (vm.PREPARED/"vda.qcow2",vm.FAST/"temporary/vda.qcow2"):
        raise ValueError("Unexpected VirtIO disk")
    fast=parent.parent.parent in (vm.FAST,vm.ARENA)
    option={(1496,672):"cvt",(2248,1008):"mid",(2992,1344):"full"}.get(size)
    if hz==240 and option in ("mid","cvt"):
        option+="240"
    elif enabled and hz!=120:
        raise ValueError("Unsupported VirtIO display rate")
    if not enabled and not saved and not fast:
        return parent
    if enabled and option is None:
        raise ValueError("Unsupported VirtIO display")
    if not enabled:
        option=None
    dest=parent.with_name("vda-cvt.qcow2" if saved else f"vda-{option or 'default'}.qcow2")
    if dest.exists():
        if not dest.is_file() or dest.resolve()!=dest:
            raise ValueError("Invalid panel disk")
        if enabled or fast:
            vm.verify(IO,IO_HASH)
            before=read_sector(dest)
            expected=sector(option,fast=fast)
            if before!=expected:
                known=[sector(k) for k in OPTIONS]
                if fast:
                    known.extend(sector(k,fast=True) for k in (*OPTIONS,None))
                if not saved or before not in known:
                    raise ValueError("Unrecognized display configuration")
                # Only update the display child. A running guest holds the writer lock.
                with TemporaryDirectory(prefix="cvt-",dir=dest.parent) as temp:
                    (Path(temp)/"video.bin").write_bytes(expected)
                    io_command(dest,f"write -q -s video.bin {SECTOR} 512",readonly=False,cwd=temp)
                if read_sector(dest)!=expected:
                    raise ValueError("Failed to verify display configuration")
        return dest
    if not enabled and not fast:
        return parent
    with TemporaryDirectory(prefix="cvt-",dir=parent.parent) as temp:
        disk=make_overlay(Path(temp),option,parent,fast=fast)
        disk.rename(dest)
    return dest


def select_rate(size=(1496,672),hz=120):
    w,h=size
    info=shell("dumpsys display | grep -m1 DisplayDeviceInfo")
    rates=re.findall(rf"width={w}, height={h}, fps=([\d.]+)",info)
    rate=next((x for x in rates if abs(float(x)-hz)<.5),None)
    if not rate:
        raise RuntimeError(f"Режим {hz} Гц не найден. Доступны частоты {rates}.")
    shell(f"cmd display set-user-preferred-display-mode {w} {h} {rate} 0 false")
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        current=shell("dumpsys display | grep -m1 DisplayDeviceInfo")
        value=re.search(r"renderFrameRate ([\d.]+)",current)
        if value and abs(float(value[1])-hz)<.5:
            return
        time.sleep(.08)
    raise RuntimeError(f"Не удалось переключить дисплей ВМ на {hz} Гц.")

def probe(option,edid):
    logdir=LOCAL/"logs"/time.strftime("mode-"+option+"-%Y%m%d-%H%M%S")
    logdir.mkdir()
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        listener.bind(("127.0.0.1",0))
        listener.listen(1)
        listener.settimeout(30)
        w,h=map(int,re.search(r"(\d+)x(\d+)",OPTIONS[option]).groups())
        cmd=vm.command(listener.getsockname()[1],profile="temporary",size=(w,h),panel_hz=75 if edid else 60,gpu="sdl")
        pos=next(i for i,s in enumerate(cmd) if str(s).startswith("if=none,id=vda,"))
        cmd[pos]=f"if=none,id=vda,file={make_overlay(logdir,option)},format=qcow2"
        with vm.qemu_guest(listener,logdir,cmd,vm.SERVER,vm.PORT,"WHPX display test") as (proc,mon):
            vm.ready(proc,mon,logdir,setup=False,stock=False)
            def display():
                info=shell("dumpsys display | grep -m1 DisplayDeviceInfo")
                print(info[:370],flush=True)
                print(re.findall(rf"width={w}, height={h}, fps=([\d.]+)",info))
                print(re.findall(r"width=\d+, height=\d+, fps=1[12][09][.][\d]+",info))
                return info
            print(shell("wm size; cat /proc/cmdline | tr ' ' '\\n' | grep -E '^video=|^virtio_gpu.force_resolution='; cat /sys/class/drm/card0-Virtual-1/modes | head -5",check=False),flush=True)
            data={'config':option,'edid':edid,'display':display()}
            rate = max(map(float, re.findall(rf"width={w}, height={h}, fps=([\d.]+)",data["display"])))
            for idx,cmd in enumerate([
                f"cmd display set-user-preferred-display-mode {w} {h} {rate} 0 false",
                f"cmd display set-user-preferred-display-mode {w} {h} {rate} 0 true",
                f"settings put system peak_refresh_rate 120.0; settings put system min_refresh_rate {rate}",
                f"cmd display set-user-preferred-display-mode {w} {h} {rate}",
            ]):
                print(idx,cmd, shell(cmd+"; cmd display get-user-preferred-display-mode 0",check=False),flush=True)
                time.sleep(2)
                data["step"+str(idx)]=display()
                if re.search("renderFrameRate (119|120)[.]",data["step"+str(idx)]):
                    break
            print(shell("dumpsys display | grep -iE 'mModeSwitchingType|mAlwaysRespectAppRequestedMode|mDisplayModeDirector|mDefaultRefreshRate|mDefaultPeakRefreshRate|mUserPreferredMode|mDesiredDisplayModeSpecs|mActiveModeId' | head -15",check=False)[:1200])
            (logdir/"display.json").write_text(json.dumps(data,indent=2))
            with suppress(Exception):
                shell("reboot -p",timeout=10,check=False)
                proc.wait(timeout=12)

if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("option",choices=OPTIONS)
    cli.add_argument("--edid",action="store_true")
    args=cli.parse_args()
    probe(args.option,args.edid)
