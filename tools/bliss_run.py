"""Reproduce the offline Android 12L and 13 comparisons from unmodified live ISOs."""
from contextlib import contextmanager, suppress
import argparse
import hashlib
import json
import socket
import subprocess
import time

import compat
import control_run
import fault_run
from guest import adb, private_endpoint, shell
from sdk import LOCAL

BASE = LOCAL / "bliss"
QEMU = BASE / "qemu/qemu-system-x86_64.exe"
IMAGE = "bliss15"
SERVER, PORT = 5051, 5609
SERIAL = f"127.0.0.1:{PORT}"
HASHES = {
    "bliss15.iso": "686d53f5f270ac2924430a88f9fb94085936a45fcff849044fade792fa39739b",
    "kernel": "b45dd3f8cd8b7f1162da3aba6287f209912fccb22ff5918168e1c505add3c85d",
    "initrd.img": "7702a42c3de756f4382b9c8311e8b1ef55c2534ff38bd333510ee12f1e36639e",
    "qemu/qemu-system-x86_64.exe": "eb707cb52de285593b7c40f86276564520e238b492844e5ddd93b8b569f4240c",
}
V16 = "bliss16"
HASHES16 = {
    "v16/bliss16.iso": "735cb962ec6bd92b62eb82a812831a38d79a0dfdf12b7973d2d0f7ab001ba68e",
    "v16/kernel": "ea95ba0f54fd67754fd4402b1aef14282fd21b9773267bbb6629824d3c656f98",
    "v16/initrd.img": "f350030b9056d550daa9ea3a96ab0d91c7115c1052699fdfe0a500f0fc27ba23",
    "qemu/qemu-system-x86_64.exe": HASHES["qemu/qemu-system-x86_64.exe"],
}
BUILDS = {
    IMAGE: ("32", "Bliss-v15.9.2-x86_64-OFFICIAL-foss-20241011", "libhoudini.so", BASE, HASHES),
    V16: ("33", "Bliss-v16.9.7-x86_64-OFFICIAL-foss-20241011", "libndk_translation.so", BASE / "v16", HASHES16),
}


def command(virgl=False, release=IMAGE):
    # ISO isolinux.cfg, label livem. No disk, passthrough or shared directories.
    display, device = ("egl-headless,gl=es", "virtio-vga-gl") if virgl else ("none", "virtio-vga")
    media = BUILDS[release][3]
    return [QEMU, "-L", BASE / "qemu/share", "-nodefaults", "-no-user-config",
            "-machine", "q35", "-smp", "4", "-cpu", "max", "-accel", "whpx", "-m", "12288",
            "-netdev", f"user,id=lan,restrict=on,ipv6=off,hostfwd=tcp:{SERIAL}-:5555",
            "-device", "e1000,netdev=lan", "-display", display, "-device", device,
            "-kernel", media / "kernel", "-initrd", media / "initrd.img",
            "-append", "root=/dev/ram0 SRC= DATA= console=tty0 console=ttyS0,115200",
            "-cdrom", media / (release + ".iso"), "-no-reboot", "-qmp", "stdio", "-serial", "file:serial.txt"]


def qmp(process, cmd, **args):
    if process.poll() is None:
        process.stdin.write(json.dumps({"execute": cmd, "arguments": args}).encode() + b"\n")
        process.stdin.flush()


def wait_for_boot(process, release):
    expected = BUILDS[release][:3]
    start = time.monotonic()
    while time.monotonic() - start < 120:
        if process.poll() is not None:
            raise RuntimeError(f"QEMU stopped with code {process.returncode}")
        time.sleep(2)
        try:
            if adb("get-state", timeout=4, check=False) != "device":
                adb("connect", SERIAL, timeout=5, check=False)
            if shell("getprop sys.boot_completed", check=False, timeout=5) == "1":
                actual = tuple(shell("getprop " + prop) for prop in
                               ("ro.build.version.sdk", "ro.bliss.build", "ro.dalvik.vm.native.bridge"))
                if actual != expected:
                    raise RuntimeError(f"Unexpected live system or bridge: {actual!r}")
                print(f"Live system ready in {time.monotonic()-start:.1f}s, QEMU network restricted")
                return
        except subprocess.TimeoutExpired:
            pass
    raise TimeoutError("Live Android or local ADB never became ready")


@contextmanager
def boot(image, logdir, *, gpu=None, vulkan=None):
    release = image.removesuffix("-virgl")
    virgl = image.endswith("-virgl")
    expected_gpu = "virgl" if virgl else "virtio"
    if release not in BUILDS or gpu not in (None, expected_gpu) or vulkan is not None:
        raise ValueError("Only the measured live ISO configuration is supported")
    for path, digest in BUILDS[release][4].items():
        with (BASE / path).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise RuntimeError(f"Unexpected checksum for {path}")
    for port in (SERVER, PORT):
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            test.bind(("127.0.0.1", port))
    logdir.mkdir(parents=True, exist_ok=True)
    print("Starting Bliss Live, logs:", logdir, flush=True)
    with private_endpoint(SERVER, SERIAL), (logdir / "qemu.txt").open("wb") as log:
        adb("--one-device", SERIAL, "start-server")
        process = None
        try:
            process = subprocess.Popen(command(virgl, release), cwd=logdir, stdin=subprocess.PIPE, stdout=log,
                                       stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
            qmp(process, "qmp_capabilities")
            wait_for_boot(process, release)
            gles = shell("dumpsys SurfaceFlinger | grep -i 'GLES:'", check=False)
            print(gles)
            (logdir / "renderer.txt").write_text(gles + "\n", encoding="utf-8")
            if virgl and "virgl" not in gles.lower():
                raise RuntimeError("The VirGL boot did not expose a VirGL renderer")
            yield
        finally:
            try:
                if process is not None:
                    with suppress(OSError):
                        qmp(process, "quit")
                        process.stdin.close()
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait(timeout=10)
                    print("QEMU exit:", process.returncode)
            finally:
                adb("kill-server", check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", choices=BUILDS, default=IMAGE)
    parser.add_argument("--test", required=True, choices=["info", "fault", "game", "graphics"])
    parser.add_argument("--abi", choices=["arm64-v8a", "armeabi-v7a"], default="arm64-v8a")
    parser.add_argument("--pixel-splits", action="store_true")
    parser.add_argument("--virgl", action="store_true", help="Experimental headless EGL + VirGL")
    parser.add_argument("--runs", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--seconds", type=int, default=30)
    args = parser.parse_args()
    image = args.image + "-virgl" if args.virgl else args.image
    if args.test != "game" and args.abi != "arm64-v8a":
        parser.error("--abi is only for the game")
    if not 5 <= args.seconds <= 300:
        parser.error("--seconds must be 5..300")
    if args.test == "fault":
        fault_run.measure(image, boot)
    elif args.test == "graphics":
        control_run.main(image, args.seconds, boot_guest=boot, expected=None)
    elif args.test == "game":
        args.image, args.gpu, args.no_vulkan, args.launcher = image, "virgl" if args.virgl else "virtio", None, True
        raise SystemExit(compat.main(args, boot, abi=args.abi))
    else:
        with boot(image, LOCAL / "logs" / time.strftime("bliss-info-%Y%m%d-%H%M%S")):
            print(json.dumps(compat.describe(), indent=2))
