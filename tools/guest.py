"""Private, headless AVD for local compatibility checks. No global SDK settings."""
from contextlib import contextmanager, suppress
from contextvars import ContextVar
import hashlib
import os
import socket
import subprocess
import time

from sdk import SDK, LOCAL, IMAGES, LOCAL_IMAGES, image_abi, image_path

EMU = SDK / "emulator/emulator.exe"
ADB = SDK / "platform-tools/adb.exe"
SERVER, PORT = 5049, 5582
SERIAL = f"emulator-{PORT}"
TCG_ENDPOINT = (5053, "127.0.0.1:5656")
WHPX_ENDPOINT = (5057, "127.0.0.1:5662")
GAME_ENDPOINTS = (TCG_ENDPOINT, WHPX_ENDPOINT)
LOCAL_LAYERS = (*GAME_ENDPOINTS, (5054, "127.0.0.1:5657"))
_target = ContextVar("private_adb", default=(SERVER, SERIAL))
HOME = LOCAL / "android"
AVDS = HOME / "avd"


@contextmanager
def private_endpoint(server, serial):
    token = _target.set((server, serial))
    try:
        yield
    finally:
        _target.reset(token)


def environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ADB_", "ANDROID_"))}
    env.update(ANDROID_HOME=str(SDK), ANDROID_SDK_ROOT=str(SDK),
               ANDROID_USER_HOME=str(HOME), ANDROID_EMULATOR_HOME=str(HOME),
               ANDROID_AVD_HOME=str(AVDS), ANDROID_ADB_SERVER_PORT=str(_target.get()[0]),
               HOME=str(HOME), USERPROFILE=str(HOME), ADB_MDNS="0",
               ADB_VENDOR_KEYS=str(HOME / "adbkey"))
    return env


def adb(*args, timeout=30, check=True, raw=False):
    server, serial = _target.get()
    p = subprocess.run([ADB, "-P", str(server), "-s", serial, *args], env=environment(),
                       capture_output=True, timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode and check:
        raise RuntimeError(f"adb {args[0]}: {(p.stdout+p.stderr).decode('utf-8', 'replace')[:1200]}")
    return p.stdout if raw else p.stdout.decode("utf-8", "replace").strip()


def shell(cmd, **kwargs):
    return adb("shell", cmd, **kwargs)


def avd(image):
    api, tag = IMAGES[image]
    arm = image_abi(image) == "arm64-v8a"
    name = f"LocalProbe_{tag}_{api}" + ("_arm64_virt" if arm else "")
    system = image_path(image)
    if not (SDK / system / "system.img").is_file():
        raise FileNotFoundError(f"Missing image {system}. See tools/sdk.py")
    if image in LOCAL_IMAGES:
        # A rebuilt system has its own boot metadata, data disk and keystore.
        meta = (SDK / system / "VerifiedBootParams.textproto").read_bytes()
        name += "_" + hashlib.sha256(meta).hexdigest()[:10]
    directory = AVDS / (name + ".avd")
    directory.mkdir(parents=True, exist_ok=True)
    (AVDS / (name + ".ini")).write_text(
        f"avd.ini.encoding=UTF-8\npath={directory}\ntarget=android-{api}\n", encoding="utf-8")
    config = {
        "AvdId": name, "avd.ini.displayname": name, "avd.ini.encoding": "UTF-8",
        "abi.type": image_abi(image), "tag.id": tag, "image.sysdir.1": str(system) + os.sep,
        "hw.cpu.arch": "arm64" if arm else "x86_64", "hw.cpu.ncore": 4 if arm else 6,
        "hw.ramSize": 2560 if arm else 6144, "vm.heapSize": 512,
        "hw.lcd.width": 1008, "hw.lcd.height": 2244, "hw.lcd.density": 320, "hw.lcd.vsync": 120,
        "hw.gpu.enabled": "yes", "hw.gpu.mode": "host", "hw.screen": "multi-touch",
        "hw.mainKeys": "no", "hw.dPad": "no", "hw.keyboard": "no", "hw.gsmModem": "no",
        "hw.audioInput": "no", "hw.camera.back": "none", "hw.camera.front": "none",
        "disk.dataPartition.size": "8G", "showDeviceFrame": "no",
        "PlayStore.enabled": str(tag == "google_apis_playstore").lower(),
    }
    (directory / "config.ini").write_text("".join(f"{k}={v}\n" for k, v in config.items()), encoding="utf-8")
    return name


@contextmanager
def boot(image, logdir, *, gpu="host", vulkan=True, grpc_port=None, audio=False):
    server, serial = _target.get()
    if (server, serial) not in ((SERVER, SERIAL), (5056, "emulator-5586")):
        raise ValueError("Unexpected SDK endpoint")
    console = int(serial.split("-")[1])
    ports = [server, console, console+1]
    if grpc_port is not None:
        ports.append(grpc_port)
    for port in ports:
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            test.bind(("127.0.0.1", port))
    name = avd(image)
    logdir.mkdir(parents=True, exist_ok=True)
    env = environment()
    arm = image_abi(image) == "arm64-v8a"
    exe = EMU
    if arm:
        # Software ARM64 test, using the SDK's own headless CPU backend.
        exe = EMU.parent / "qemu/windows-x86_64/qemu-system-aarch64-headless.exe"
        env["ANDROID_I_WANT_MY_TCG"] = "yes"
        env["PATH"] = os.pathsep.join([str(EMU.parent / "lib64"), str(EMU.parent / "lib64/qt/lib"),
                                      str(EMU.parent), env["PATH"]])
    # Provide an extra project key. Windows ADB may also select the user's default key.
    if not (HOME / "adbkey").exists():
        subprocess.run([ADB, "keygen", HOME / "adbkey"], env=env, check=True, timeout=15)
    cmd = [exe, "-avd", name, "-port", str(console), "-accel", "off" if arm else "on", "-gpu", gpu,
           "-vsync-rate", "120", "-no-window", "-no-audio", "-no-snapshot", "-no-boot-anim",
           "-no-metrics", "-crash-report-mode", "disabled", "-no-passive-gps",
           "-feature", "-QuickbootFileBacked,-WiFiPacketStream,-NetsimWebUi,-NetsimCliUi,"
           + ("Vulkan" if vulkan else "-Vulkan"),
           "-wifi-user-mode-options", "restrict=on,ipv6=off",
           "-network-user-mode-options", "restrict=on,ipv6=off"]
    if image in LOCAL_IMAGES:
        if not (LOCAL_IMAGES[image]/"data/empty_data_disk").is_file():
            raise RuntimeError("Missing AOSP data template. See tools/build_digitalis.py")
        cmd += ["-show-kernel"]
    if grpc_port is not None:
        cmd += ["-grpc", str(grpc_port), "-grpc-use-token"]
    if audio:
        cmd.remove("-no-audio")
        cmd += ["-audio", "none"]
    if arm:
        # The default "ranchu" board lacks a PCI bus for this SDK's audio device.
        cmd += ["-show-kernel", "-verbose", "-qemu", "-machine", "type=virt",
                "-cpu", "cortex-a57", "-smp", "4", "-no-reboot"]
    emulator = None
    with (logdir / "emulator.txt").open("wb") as log:
        print(f"Booting {name}, GPU={gpu}, Vulkan={vulkan}. Logs: {logdir}", flush=True)
        adb("--one-device", serial, "start-server")
        try:
            emulator = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                        creationflags=subprocess.CREATE_NO_WINDOW)
            start = time.monotonic()
            while time.monotonic() - start < (800 if arm else 180):
                if arm:
                    with (logdir / "emulator.txt").open("rb") as stream:
                        stream.seek(max(0, stream.seek(0, os.SEEK_END) - 512000))
                        tail = stream.read()
                    if b"Kernel panic - not syncing" in tail:
                        raise RuntimeError(f"ARM kernel panic during Android boot, see {logdir}")
                    if tail.count(b">>> /system/bin/keystore2 <<<") >= 5:
                        raise RuntimeError(f"Repeated system service crashes at boot, see {logdir}")
                if emulator.poll() is not None:
                    raise RuntimeError(f"Emulator stopped ({emulator.returncode}), see {logdir}")
                if shell("getprop sys.boot_completed", check=False, timeout=40 if arm else 12) == "1":
                    break
                if image in LOCAL_IMAGES and time.monotonic() - start > 20 and adb("get-state",check=False)=="device":
                    errors = adb("logcat", "-b", "crash", "-d", "-v", "brief", check=False, timeout=8)
                    if errors.count("Cmdline: /system/bin/surfaceflinger") >= 3:
                        (logdir / "display-crash.txt").write_text(errors, encoding="utf-8")
                        (logdir / "graphics.txt").write_text(adb("logcat", "-d", "-v", "brief",
                            check=False, timeout=15), encoding="utf-8")
                        raise RuntimeError(f"Display service repeatedly crashed, see {logdir}")
                    if errors.count("FATAL EXCEPTION IN SYSTEM PROCESS") >= 3:
                        (logdir / "android-crash.txt").write_text(errors, encoding="utf-8")
                        raise RuntimeError(f"Android system service repeatedly crashed, see {logdir}")
                time.sleep(2)
            else:
                raise TimeoutError("Android boot timeout")
            if adb("emu", "avd", "name").splitlines()[0] != name:
                raise RuntimeError("Unexpected AVD")
            # Some AOSP images start without the optional telephony service.
            shell("cmd connectivity airplane-mode enable && svc wifi disable", timeout=90 if arm else 30)
            if image not in LOCAL_IMAGES or shell("service check phone").endswith(": found"):
                shell("svc data disable",timeout=90 if arm else 30)
            for attempt in range(10):
                time.sleep(1)
                mode = shell("cmd connectivity airplane-mode")
                # Android retains its dummy0 sink in table 1002 even in airplane mode.
                routes = shell("ip route show table all")
                external = [r for r in routes.splitlines()
                            if r.startswith("default ") and not r.startswith("default dev dummy0 ")]
                active = shell("dumpsys connectivity | grep -m 1 'Active default network'", check=False)
                if mode == "enabled" and not external and active == "Active default network: none":
                    break
            else:
                details = shell("ip -br addr; dumpsys connectivity | grep -m 1 'Active default network'", check=False)
                raise RuntimeError(f"Guest is not offline: {mode!r} {external!r} {details!r}")
            print(f"Booted in {time.monotonic()-start:.1f}s, offline", flush=True)
            yield
        finally:
            if emulator is not None and emulator.poll() is None:
                with suppress(Exception):
                    if adb("emu", "avd", "name", timeout=5).splitlines()[0] == name:
                        adb("emu", "kill", timeout=8)
                try:
                    emulator.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    emulator.terminate()
                    emulator.wait(timeout=10)
            adb("kill-server", check=False)
