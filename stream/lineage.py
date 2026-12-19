"""Local VirtIO guests. The game has external connectivity only with an explicit filtered network."""
import json
import re
import socket
import time
from contextlib import contextmanager, closing, suppress
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT)]
from sdk import LOCAL
from boot_timing import mark
import guest
import lineage_run as vm
import compat
from stream.rfb import Display
from stream.window import Window


def display_rate():
    info=guest.shell("dumpsys display | grep -m1 DisplayDeviceInfo",check=False)
    rate=re.search(r"renderFrameRate ([\d.]+)",info)
    return float(rate[1]) if rate else None


def check_mid_display(info):
    if ("mCurrentLayerStackRect=Rect(0, 0 - 2244, 1008)" not in info or
            "mCurrentDisplayRect=Rect(2, 0 - 2246, 1008)" not in info):
        raise RuntimeError("ВМ изменила границы кадра 2244 × 1008. Выберите 1496 или 2992.")


def wait_display(expected,padded,panel_hz,whpx,stop):
    deadline=time.monotonic()+4
    while True:
        if stop and stop.is_set():
            raise InterruptedError("Stopped by operator")
        dimensions=guest.shell("wm size")
        try:
            if (f"Physical size: {expected[0]}x{expected[1]}" not in dimensions or
                    padded and "Override size: 2244x1008" not in dimensions or
                    not padded and "Override size:" in dimensions):
                raise RuntimeError("Unexpected Android guest resolution: "+dimensions)
            if padded:
                check_mid_display(guest.shell("dumpsys display | grep -E 'mCurrent(Display|LayerStack)Rect'"))
            if panel_hz!=60 and not whpx:
                return None
            actual=display_rate()
            if not actual or abs(actual-panel_hz)>1:
                raise RuntimeError(f"Гостевая система не перешла на {panel_hz} Гц. Фактически {actual}.")
            return actual
        except RuntimeError:
            if not whpx or time.monotonic()>=deadline:
                raise
            time.sleep(.08)


@contextmanager
def machine(logdir, setup=False, stop=None, *, gpu=False, size=(1280,720), window=False, audio=True,
            cores=4, performance=False, gate=None, saved=False, jit_stats=None, panel_hz=75, whpx=False):
    if whpx and (not gpu or window is not True or setup or jit_stats is not None):
        raise ValueError("WHPX streaming requires the SDL VirGL window and a prepared guest")
    if panel_hz not in (60,75) and not (whpx and panel_hz in (120,240)):
        raise ValueError("Unsupported guest display mode")
    if setup and (saved or gate):
        raise ValueError("Setup cannot change the play profile")
    if jit_stats is not None and (saved or setup or gate):
        raise ValueError("JIT measurement requires a temporary offline guest")
    vm.PROFILE = "play" if saved else "cpu"
    vm.SNAPSHOT = not (setup or saved)
    vm.WIDTH,vm.HEIGHT = size
    vm.VIRGL = gpu
    vm.EDID = panel_hz==75
    vm.SDL = "gtk" if window=="gtk" else "on" if window else None
    vm.CORES = cores
    with (Window(audio) if window else closing(Display())) as screen, socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(20)
        if whpx:
            import virtio_x64
            session=virtio_x64.launch(listener,logdir,capture=screen,stop=stop,gate=gate,
                                       profile="play" if saved else "temporary",
                                       cores=cores,size=size,panel_hz=panel_hz)
        else:
            session=vm.launch(listener,logdir,capture=screen,setup=True if setup else "prepared",
                              stop=stop,angle="gl" if gpu else None,gate=gate)
        with session as (proc, monitor):
            if performance:
                from stream.affinity import pin, pin_whpx
                mask=pin_whpx(proc,cores) if whpx else pin(proc,cores)
                if mask is not None:
                    print("QEMU affinity:",mask,flush=True)
                    (logdir/"affinity.txt").write_text(mask)
            if window:
                screen.window_pid=proc.pid
            if screen.error:
                raise screen.error
            if window:
                padded=whpx and size==(2244,1008) and panel_hz>=120
                expected=(2248,1008) if padded else size
                actual=wait_display(expected,padded,panel_hz,whpx,stop)
                if panel_hz==60 or whpx:
                    print("Guest display rate",actual,flush=True)
                    (logdir/"display.json").write_text(json.dumps(dict(hz=actual,physical=expected,
                                                                      logical=size,pad_x=2 if padded else 0)))
            elif screen.size != size:
                raise RuntimeError(f"Unexpected display size {screen.size}")
            print(f"{'GTK' if window=='gtk' else 'SDL' if window else 'RFB'} ready {size}, audio active={screen.audio_capable}", flush=True)
            mark("display_checked")
            try:
                if jit_stats is not None:
                    jit_stats.append(monitor.send("human-monitor-command", **{"command-line":"info jit"}))
                yield screen
                if jit_stats is not None:
                    jit_stats.append(monitor.send("human-monitor-command", **{"command-line":"info jit"}))
            finally:
                if not whpx and proc.poll() is None:
                    screen.close()
                    with suppress(Exception):
                        guest.shell("sync; reboot -p", timeout=12, check=False)
                        proc.wait(timeout=35)


def scope(audio):
    if not vm.SNAPSHOT or guest.shell("pidof "+compat.PACKAGE,check=False):
        raise RuntimeError("TouchScope needs its own temporary guest")
    if "Success" not in guest.adb("install","--no-incremental",LOCAL/"stream/scope.apk"):
        raise RuntimeError("TouchScope installation failed")
    guest.shell("settings put secure immersive_mode_confirmations confirmed")
    guest.shell("am start -W -n dev.local.scope/.Scope --ez tone "+str(audio).lower(),timeout=60)


def game(install=False):
    package = compat.PACKAGE
    if install:
        paths = compat.verify(pixel=True)
        print("Installing the verified five splits locally...", flush=True)
        status = guest.adb("install-multiple", "-r", "--no-incremental", *paths, timeout=900)
        if "Success" not in status:
            raise RuntimeError(status)
    installed = guest.shell(f"dumpsys package {package} | grep -E 'primaryCpuAbi=|versionCode=|splits='")
    if "versionCode=70888 " not in installed or "primaryCpuAbi=arm64-v8a" not in installed:
        raise RuntimeError("Run the local ARM64 setup with the original 70.888 APKM first")
    if vm.SNAPSHOT or vm.PROFILE=="play" and "USER_SET" not in guest.shell(
            "dumpsys package "+package+" | grep 'POST_NOTIFICATIONS: granted='",check=False):
        # Do not let a permission prompt cover the first frame in our guest.
        guest.shell(f"pm revoke {package} android.permission.POST_NOTIFICATIONS; "
                    f"pm set-permission-flags {package} android.permission.POST_NOTIFICATIONS user-set user-fixed")
    mark("am_start")
    print(guest.shell("am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
                      f"-n {package}/.GameApp", timeout=120), flush=True)


def prepare():
    directory = LOCAL/"logs"/time.strftime("stream-setup-%Y%m%d-%H%M%S")
    with machine(directory, setup=True) as screen:
        print(guest.shell("wm size; wm density"))
        (directory/"profile.json").write_text(json.dumps(compat.describe(), indent=2))
        game(install=True)
        print("Waiting for stream tests, stop.txt ends the session.", flush=True)
        until = time.monotonic() + 4200
        while time.monotonic() < until and not (directory/"stop.txt").exists():
            if screen.error:
                raise screen.error
            if (directory/"stream.txt").exists():
                (directory/"stream.txt").unlink()
                from stream.lab import test_arm
                test_arm(screen, directory)
                break
            time.sleep(.5)


if __name__ == "__main__":
    prepare()
