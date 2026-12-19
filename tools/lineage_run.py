"""Cold boot of the ARM64 VirtIO image. Isolated unless a stream session supplies its network filter."""
import argparse
from contextlib import contextmanager, suppress
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import time
import zipfile

import compat
from boot_timing import mark
from guest import adb, private_endpoint, shell
from sdk import LOCAL

BASE = LOCAL / "lineage"
QDIR = LOCAL / "bliss/qemu"
EXE = QDIR / "qemu-system-aarch64.exe"
FW = QDIR / "share/edk2-aarch64-code.fd"
IMAGE = "lineage24-arm64"
WIDTH, HEIGHT = 1280, 720
GPU = "virtio"
VIRGL = False
VENUS = False
OPENGL = False
SDL = None
CORES = 4
TB_MIB = 512
EDID = True
CPU = "max,pauth-impdef=on"
PROFILE = None
SNAPSHOT = False
SERVER, PORT = 5053, 5656
SERIAL = f"127.0.0.1:{PORT}"
ZIP = BASE / "arm64.zip"
DIGEST = "a3f70a6fb2b354fe15a18daeaaeae55617d0436c5e4a1e40b710adf51fcc2480"
FILES = {
    "vda.qcow2": "f65e2a3b878b211d6dacec4a18398cc791d8a411c9a82446c9a61f6f9c3627ef",
    "vdb.qcow2": "de001102cbc8ff7aa8eb6c69d750cf22b94104935a0de6277ec5f24509927745",
    "efi_vars.fd": "f5b7f83db14d73152824a5d79f8f42050c4ed196705a0e759730f43a2ec13f23",
}


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare():
    if sha(ZIP) != DIGEST:
        raise ValueError("Unexpected LineageOS archive")
    meta = BASE / "disks.json"
    if meta.exists():
        raise FileExistsError("Already prepared")
    hashes = {}
    with zipfile.ZipFile(ZIP) as archive:
        for name in FILES:
            path = "LineageOS_on_arm64.utm/Data/" + name
            item = archive.getinfo(path)
            if archive.namelist().count(path) != 1 or item.file_size > 12 * 1024**3:
                raise ValueError("Unexpected size or duplicate disk")
            dest = BASE / name
            with archive.open(item) as source, dest.open("xb") as target:
                shutil.copyfileobj(source, target, 1024**2)
            hashes[name] = sha(dest)
            print(name, item.file_size, hashes[name])
    if hashes != FILES:
        raise ValueError("Unexpected content in UTM image")
    meta.write_text(json.dumps(hashes, indent=2) + "\n")


def disk_format(path):
    with path.open("rb") as stream:
        header = stream.read(104)
    if len(header) != 104:
        raise ValueError("Truncated image")
    if path.name == "efi_vars.fd" and header[:4] != b"QFI\xfb":
        if path.stat().st_size != FW.stat().st_size:
            raise ValueError("Incorrect EFI flash size")
        return "raw"
    magic, version, offset, length = struct.unpack_from(">4sIQI", header)
    if magic != b"QFI\xfb" or version not in (2, 3) or offset or length:
        raise ValueError("Expected standalone QCOW2 disk")
    if version == 3 and struct.unpack_from(">Q", header, 72)[0] & 4:
        raise ValueError("External data files not allowed")
    return "qcow2"


def overlay(name):
    base = BASE / name
    if PROFILE is None:
        return f"file={base},format={disk_format(base)},snapshot=on"
    if PROFILE not in ("virgl", "cpu", "play"):
        raise ValueError("Invalid local overlay profile")
    if PROFILE=="play":
        base=BASE/"profile-cpu"/(name+".overlay")
        if not base.is_file() or SNAPSHOT:
            raise RuntimeError("The saved profile needs the prepared base and an explicit writable session")
    target = BASE / ("profile-" + PROFILE) / (name + ".overlay")
    target.parent.mkdir(exist_ok=True)
    if not target.exists():
        if SNAPSHOT:
            raise FileNotFoundError("Prepare profile before using read-only snapshots")
        img = QDIR / "qemu-img.exe"
        if sha(img) != "ffcf67d362d9c740b0b72847240ac2d724d58a21053b5c850ee906bce85e5cd9":
            raise ValueError("Unexpected qemu-img")
        fmt="qcow2" if PROFILE=="play" else disk_format(base)
        subprocess.run([img, "create", "-q", "-f", "qcow2", "-b", base, "-F", fmt, target],
                       check=True, timeout=20)
    return f"file={target},format=qcow2" + (",snapshot=on" if SNAPSHOT else "")


def command(qmp_port, rfb_port=None, pcm=None, *, gate=None):
    if TB_MIB not in (512,1024,1536,2048):
        raise ValueError("Invalid TCG translation cache size")
    if gate is not None and ((PROFILE,SNAPSHOT) not in (("cpu",True),("play",False)) or not gate.args):
        raise ValueError("A filtered network requires a prepared ARM64 guest")
    if sha(EXE) != "399ac9b06da6f18c88759b8bd7cb92e25af2f10f65cea6be2e9856f361726de4":
        raise ValueError("Unexpected QEMU build")
    if sha(FW) != "67b319d14dc0d20333950b22df5732c8f1a5d39de22208783341be2f9052d3c0":
        raise ValueError("Unexpected EFI code")
    for name, digest in FILES.items():
        if sha(BASE / name) != digest:
            raise ValueError("Disk changed: " + name)
    display, device = ("egl-headless,gl=es", "virtio-gpu-gl-pci") if VIRGL else ("none", "virtio-gpu-pci")
    if OPENGL:
        display = "egl-headless,gl=on"
    if SDL:
        display = ("gtk,gl=on,show-menubar=off,show-tabs=off,zoom-to-fit=off,window-close=off"
                   if SDL=="gtk" else f"sdl,gl={SDL},window-close=off")
    if VENUS:
        device += ",blob=on,hostmem=1G,venus=on"
    if not EDID:
        if not (VIRGL and SDL=="on" and (WIDTH,HEIGHT)==(1496,672) and
                (PROFILE,SNAPSHOT) in (("cpu",True),("play",False))):
            raise ValueError("Fallback timing only verified on 1496 x 672 VirGL")
        device += ",edid=off"
    cmd = [EXE, "-L", QDIR / "share", "-nodefaults", "-no-user-config",
           "-machine", "virt,gic-version=3", "-cpu", CPU,
           "-accel", f"tcg,thread=multi,tb-size={TB_MIB}", "-m", "6144", "-smp", str(CORES),
           "-display", display, "-device", f"{device},xres={WIDTH},yres={HEIGHT}",
           "-drive", f"if=pflash,unit=0,file={FW},format=raw,readonly=on",
           "-drive", "if=pflash,unit=1," + overlay("efi_vars.fd")]
    if rfb_port is not None:
        cmd += ["-vnc", f"127.0.0.1:{rfb_port},reverse=on,audiodev=audio0"]
    if SDL:
        cmd += ["-name","PixelStreamARM"]
    for index, name in enumerate(("vda", "vdb")):
        cmd += ["-drive", f"if=none,id={name}," + overlay(name + ".qcow2"),
                "-device", f"virtio-blk-pci,drive={name},bootindex={index}"]
    sound = (f"wav,id=audio0,out.frequency=48000,out.channels=2,out.format=s16,path={pcm}"
             if pcm else "none,id=audio0")
    # Only the setup wizard uses QMP pointer/keyboard events. Streaming uses TouchRelay.
    inputs=[] if PROFILE=="play" or PROFILE=="cpu" and SNAPSHOT else [
        "-device","qemu-xhci,id=usb-bus","-device","usb-tablet,bus=usb-bus.0",
        "-device","usb-kbd,bus=usb-bus.0"]
    return cmd + ["-device", "virtio-net-pci,netdev=lan",
                  "-netdev", f"user,id=lan,restrict={'off' if gate else 'on'},ipv6=off,hostfwd=tcp:{SERIAL}-:5555",
                  *(gate.args if gate else []),
            *inputs, "-device", "virtio-serial-pci",
                  "-device", "virtio-rng-pci", "-audiodev", sound,
                  "-device", "intel-hda", "-device", "hda-output,audiodev=audio0",
                  "-serial", "file:serial.txt", "-qmp", f"tcp:127.0.0.1:{qmp_port}", "-no-reboot"]


class Monitor:
    """One local connection initiated by the VM. Never expose a QMP listener in QEMU."""
    def __init__(self, stream, directory):
        self.stream = stream
        self.directory = directory
        if "QMP" not in self.read():
            raise RuntimeError("Missing QEMU greeting")
        self.send("qmp_capabilities")

    def read(self):
        return json.loads(self.stream.readline(1024 * 1024))

    def send(self, cmd, **args):
        self.stream.write(json.dumps({"execute": cmd, "arguments": args}).encode() + b"\n")
        self.stream.flush()
        while True:
            response = self.read()
            if "return" in response:
                return response["return"]
            if "error" in response:
                raise RuntimeError(response["error"])

    def screen(self):
        self.send("screendump", filename="pending.png", format="png")
        with suppress(PermissionError):
            (self.directory / "pending.png").replace(self.directory / "boot.png")

    def point(self, x, y):
        events = [{"type": "abs", "data": {"axis": axis, "value": round(pos*32767/size)}}
                  for axis, pos, size in (("x", x, WIDTH-1), ("y", y, HEIGHT-1))]
        self.send("input-send-event", events=events)

    def button(self, down):
        self.send("input-send-event", events=[{"type": "btn", "data": {"button": "left", "down": down}}])

    def navigate(self, value):
        if value in ("tab", "ret", "up", "down", "left", "right", "esc", "spc"):
            self.send("send-key", keys=[{"type": "qcode", "data": value}])
            return
        parts = value.split()
        if len(parts) not in (2, 4) or not all(p.isdecimal() for p in parts):
            raise ValueError("Expected one tap or drag")
        coords = list(map(int, parts))
        if any(v < 0 or v >= (WIDTH, HEIGHT)[i % 2] for i, v in enumerate(coords)):
            raise ValueError("Outside guest display")
        x, y = coords[:2]
        self.point(x, y)
        time.sleep(0.08)
        self.button(True)
        try:
            if len(coords) == 4:
                for step in range(1, 13):
                    self.point(x+(coords[2]-x)*step/12, y+(coords[3]-y)*step/12)
                    time.sleep(0.04)
            time.sleep(0.09)
        finally:
            self.button(False)


def stalled_kernel(logdir, elapsed):
    if elapsed < 120:
        return False
    serial = logdir / "serial.txt"
    try:
        if time.time() - serial.stat().st_mtime < 90:
            return False
        with serial.open("rb") as src:
            buf = src.read(1024**2)
    except OSError:
        return False
    return ((b"QEMU USB Tablet" in buf or b"ALSA device list:" in buf) and b"Run /init" not in buf
            and b"] init: " not in buf and len(buf) < 1024**2)


def ready(proc, monitor, logdir, *, prepared=False, stop=None):
    start = time.monotonic()
    previous = None
    screen = 0
    inbox = logdir / "setup.txt"
    connect = prepared
    if not prepared:
        print("Navigate first boot using boot.png and setup.txt. Send adb when ready.", flush=True)
    while time.monotonic() - start < 2700:
        if stop is not None and stop.is_set():
            raise InterruptedError("Stopped by user")
        if proc.poll() is not None:
            raise RuntimeError(f"QEMU exited during boot: {proc.returncode}")
        if inbox.is_file():
            try:
                value = inbox.read_text(encoding="utf-8-sig").strip()
                inbox.unlink()
            except PermissionError:
                time.sleep(0.1)
                continue
            if value == "adb":
                connect = True
            elif value == "quit":
                raise InterruptedError("Stopped during setup")
            elif value and value != "screen":
                try:
                    monitor.navigate(value)
                except ValueError as exc:
                    print(exc, flush=True)
                time.sleep(0.7)
            screen = 0
        elapsed = time.monotonic() - start
        if prepared and SNAPSHOT and previous != "device" and stalled_kernel(logdir, elapsed):
            raise TimeoutError("Temporary ARM guest stalled before Android init. Retry with 6 vCPUs.")
        if elapsed > screen and not (prepared and VIRGL):
            try:
                monitor.screen()
            except RuntimeError as err:
                if not VIRGL or "no surface" not in str(err):
                    raise
            screen = elapsed + (2 if elapsed > 180 else 10)
        if not connect or (prepared and elapsed < 65):
            time.sleep(0.15)
            continue
        try:
            if adb("get-state", timeout=4, check=False) != "device":
                adb("connect", SERIAL, timeout=6, check=False)
            state = "absent"
            for line in adb("devices", check=False).splitlines():
                fields = line.split()
                if len(fields) == 2 and fields[0] == SERIAL:
                    state = fields[1]
            if state != previous:
                print("Local ADB:", state, round(elapsed, 1), flush=True)
                previous = state
            if state == "device" and shell("getprop sys.boot_completed", check=False, timeout=10) == "1":
                build = verify_device()
                if shell("settings get secure user_setup_complete") != "1":
                    print("Complete Setup in the guest before sending adb.", flush=True)
                    connect = False
                    continue
                if prepared and shell("getprop init.svc.bootanim", check=False) == "running":
                    time.sleep(2)
                    continue
                shell("settings put system screen_off_timeout 1800000")
                if prepared:
                    shell("input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard", timeout=40, check=False)
                    time.sleep(2)
                    focus = shell("dumpsys window | grep -m1 'mCurrentFocus='", check=False, timeout=30)
                    if not focus or "null" in focus or "NotificationShade" in focus or "Keyguard" in focus:
                        time.sleep(2)
                        continue
                    print("Guest window ready", round(time.monotonic()-start,1), flush=True)
                if not VIRGL:
                    monitor.screen()
                print("Booted", build, round(time.monotonic()-start, 1), flush=True)
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(0.7)
    raise TimeoutError("No complete boot or ADB authorization")


def verify_device():
    build = shell("getprop ro.lineage.version")
    product = shell("getprop ro.product.device")
    if not build or product != "virtio_arm64only" or shell("getprop ro.product.cpu.abi") != "arm64-v8a":
        raise RuntimeError("Unexpected ARM64 image: " + build)
    return build


@contextmanager
def attach(image, logdir):
    """Reuse the temporary guest during the diagnostic interval only."""
    if image != IMAGE:
        raise ValueError("Wrong target for controls")
    with socket.create_connection(("127.0.0.1", SERVER), timeout=2):
        pass
    with private_endpoint(SERVER, SERIAL):
        verify_device()
        if shell("pidof " + compat.PACKAGE, check=False):
            raise RuntimeError("Game still running. Finish observations first.")
        logdir.mkdir(parents=True, exist_ok=False)
        yield


@contextmanager
def boot(image, logdir, *, gpu="virtio", vulkan=None, diagnostics=False):
    if (image, gpu, vulkan) != (IMAGE, GPU, None):
        raise ValueError("Unexpected VM options")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(20)
        with launch(listener, logdir):
            try:
                yield
            except Exception as exc:
                print("Verification error:", exc, flush=True)
                raise
            finally:
                if diagnostics:
                    print("Available for local ADB diagnostics for 10 minutes or until stop.txt", flush=True)
                    end = time.monotonic() + 600
                    while time.monotonic() < end and not (logdir / "stop.txt").exists():
                        time.sleep(1)


@contextmanager
def launch(listener, logdir, *, capture=None, setup=True, stop=None, angle=None, gate=None):
    cmd = command(listener.getsockname()[1], capture.port if capture else None, getattr(capture,"pipe",None), gate=gate)
    with qemu_guest(listener, logdir, cmd, SERVER, PORT, "LineageOS ARM64 via TCG",
                    capture=capture, angle=angle, gate=gate) as (proc, monitor):
        if setup:
            ready(proc, monitor, logdir, prepared=setup == "prepared", stop=stop)
        yield proc, monitor


@contextmanager
def qemu_guest(listener, logdir, cmd, server, adb_port, title, *, capture=None, angle=None, gate=None,
               before_adb=None):
    serial = f"127.0.0.1:{adb_port}"
    for port in (server, adb_port):
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            test.bind(("127.0.0.1", port))
    logdir.mkdir(parents=True, exist_ok=True)
    print(title + ". Logs:", logdir, flush=True)
    env = dict(os.environ, TEMP=str(logdir), TMP=str(logdir))
    if angle:
        env["ANGLE_DEFAULT_PLATFORM"] = angle
    with private_endpoint(server, serial), (logdir / "qemu.txt").open("wb") as log:
        adb_started=False
        if before_adb is None:
            adb("--one-device", serial, "start-server")
            adb_started=True
        proc = None
        try:
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            mark("qemu_start")
            proc = subprocess.Popen(cmd, cwd=logdir, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=log, creationflags=subprocess.CREATE_NO_WINDOW, startupinfo=startup)
            if gate:
                gate.attach()
            conn, _ = listener.accept()
            listener.close()
            with conn, conn.makefile("rwb") as stream:
                conn.settimeout(12)
                monitor = Monitor(stream, logdir)
                try:
                    if capture and capture.port:
                        capture.accept()
                    if before_adb is not None:
                        before_adb(monitor)
                        # The guest boots independently while the private ADB server starts.
                        with socket.socket() as test:
                            test.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
                            test.bind(("127.0.0.1",server))
                        adb("--one-device",serial,"start-server")
                        adb_started=True
                    yield proc, monitor
                finally:
                    if proc.poll() is None:
                        with suppress(OSError, ValueError, RuntimeError):
                            monitor.send("quit")
        finally:
            try:
                if proc is not None:
                    try:
                        proc.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        proc.wait(timeout=8)
                    print("QEMU exit:", proc.returncode)
            finally:
                if adb_started:
                    adb("kill-server", check=False)


if __name__ == "__main__":
    from functools import partial
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--virgl", action="store_true", help="Probe virtio-gpu-gl-pci via EGL")
    parser.add_argument("--profile", action="store_true", help="Retain guest setup in new local QCOW2 overlays")
    parser.add_argument("--small", action="store_true", help="640x360 for software rendering, ADB 5054/5657")
    parser.add_argument("--diagnostics", action="store_true", help="Leave the guest available briefly for diagnostics after the game test")
    parser.add_argument("--test", required=True, choices=["prepare", "info", "game", "graphics", "signals"])
    parser.add_argument("--runs", type=int, choices=range(1, 4), default=2)
    parser.add_argument("--seconds", type=int, default=60)
    args = parser.parse_args()
    if args.virgl:
        VIRGL, GPU = True, "virgl"
    if args.profile:
        PROFILE = "virgl" if VIRGL else "cpu"
    if args.small:
        WIDTH, HEIGHT, GPU = 640, 360, GPU + "-360"
        SERVER, PORT = 5054, 5657
        SERIAL = f"127.0.0.1:{PORT}"
    if not 5 <= args.seconds <= 300:
        parser.error("--seconds must be 5..300")
    if args.test == "prepare":
        prepare()
    elif args.test == "graphics":
        import control_run
        control_run.main(IMAGE, args.seconds, boot_guest=attach, expected=None)
    elif args.test == "signals":
        import fault_run
        fault_run.measure(IMAGE, boot_guest=attach)
    elif args.test == "game":
        args.image, args.gpu, args.no_vulkan = IMAGE, GPU, None
        args.launcher, args.pixel_splits = True, True
        raise SystemExit(compat.main(args, partial(boot, diagnostics=args.diagnostics)))
    else:
        with boot(IMAGE, LOCAL / "logs" / time.strftime("lineage-info-" + GPU + "-%Y%m%d-%H%M%S"), gpu=GPU):
            print(json.dumps(compat.describe(), indent=2))
