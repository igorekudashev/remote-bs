"""Assemble the x86-64 VirtIO system offline, on a separate disk in .local.

Run on the PC with --extract, in WSL with --system, then on the PC with --pack.
The upstream Lineage build has a plain ext4 logical system partition with spare
space. Keep its vendor, boot, SELinux policy, EFI and partition table unchanged.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

from build_digitalis import TETO, add_bridge, run, teto_files, verify
from sdk import ROOT

BASE = ROOT / ".local/virtio-x64"
IMAGE = BASE / "lineage-teto.img"
SOURCE = BASE / "source.img"
DISKS = {
    "vda.qcow2": "403bbd4fcdcc595015cacb10a020330e100ad770ff39745ba412fcc03e454771",
    "vdb.qcow2": "de001102cbc8ff7aa8eb6c69d750cf22b94104935a0de6277ec5f24509927745",
    "efi_vars.fd": "be0b35d7b31ca9b66bd634c6145480debf59502692d2a99144002d4d43be4b65",
}
ORIGINAL = "9f7c4ff56003fc5183e321e1ff6289444854825da23d1fc9b7856915e6c23c3b"
OFFSET = 1018167296
LENGTH = 1099493376
SYS_HASH = "dce68cb85d620b60688beaabd3d4b41790b64295f8189550ed534b2af5ca81e4"
PROP_HASH = "4b0638a77dbb02e226cb2ecebe3ef8a5788f4d2620a69660172b6223ff5cac8b"
TETO_HASH = "9892265c0b8df1f2f7f2fc572f46584907c1240816286dd6e9709a5ef4fcef77"
WORK = BASE / "work"


def extract():
    archive = BASE / "lineage24-x64.zip"
    verify(archive, "b15676f176ae75c6fd01bc187b1aec13fd55ff34ba79c9b2d13d684fd8883e4d")
    with zipfile.ZipFile(archive) as z:
        for name, digest in DISKS.items():
            dest = BASE / name
            if not dest.exists():
                with z.open("LineageOS_on_x86_64.utm/Data/" + name) as src, dest.open("xb") as f:
                    shutil.copyfileobj(src, f, 4*1024**2)
            verify(dest, digest)
    if not SOURCE.exists():
        tool = ROOT / ".local/bliss/qemu/qemu-img.exe"
        verify(tool, "ffcf67d362d9c740b0b72847240ac2d724d58a21053b5c850ee906bce85e5cd9")
        subprocess.run([tool, "convert", "-f", "qcow2", "-O", "raw", BASE / "vda.qcow2", SOURCE], check=True)
    verify(SOURCE, ORIGINAL)
    original_system = BASE / "system.img"
    if not original_system.exists():
        with SOURCE.open("rb") as src, original_system.open("xb") as f:
            src.seek(OFFSET)
            remaining = LENGTH
            while remaining:
                b = src.read(min(remaining, 4*1024**2))
                if not b:
                    raise EOFError("Missing partition")
                f.write(b)
                remaining -= len(b)
    verify(original_system, SYS_HASH)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def system():
    os.chdir(BASE)
    archive = ROOT / ".local/teto" / (TETO + ".tar.zst")
    verify(archive, TETO_HASH)
    original = BASE / "system.img"
    verify(original, SYS_HASH)
    WORK.mkdir(exist_ok=True)
    part = WORK / "system.img"
    shutil.copyfile(original, part)
    run("debugfs", "-R", "dump /system/build.prop work/stock.prop", part)
    verify(WORK / "stock.prop", PROP_HASH)
    props = (WORK / "stock.prop").read_text()
    if "ro.build.id=CP2A.260605.016\n" not in props:
        raise ValueError("Unexpected Android build")
    add_bridge(teto_files(archive), props, WORK, BASE / "stage")
    if part.stat().st_size != LENGTH:
        raise ValueError("Unexpected system partition size")
    (WORK / "system.sha256").write_text(digest(part) + "\n")


def pack():
    verify(SOURCE, ORIGINAL)
    part = WORK / "system.img"
    verify(part, (WORK / "system.sha256").read_text().strip())
    if part.stat().st_size != LENGTH or IMAGE.exists():
        raise ValueError("Invalid partition or destination already exists")
    h = hashlib.sha256()
    with SOURCE.open("rb") as src, IMAGE.open("xb") as out, part.open("rb") as system:
        for stream, size in [(src, OFFSET), (system, LENGTH), (src, SOURCE.stat().st_size-OFFSET-LENGTH)]:
            if stream == src and src.tell():
                src.seek(OFFSET + LENGTH)
            while size:
                buf = stream.read(min(size, 4*1024**2))
                if not buf:
                    raise EOFError("Incomplete source")
                out.write(buf)
                h.update(buf)
                size -= len(buf)
    verify(IMAGE, h.hexdigest())
    meta = dict(source=ORIGINAL, system=digest(part), bridge=TETO_HASH, disk=h.hexdigest())
    (BASE / "disk.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(meta, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--extract", action="store_true")
    mode.add_argument("--system", action="store_true")
    mode.add_argument("--pack", action="store_true")
    args = cli.parse_args()
    (extract if args.extract else system if args.system else pack)()
