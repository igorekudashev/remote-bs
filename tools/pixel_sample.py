"""Passive USB frame timing for a manually opened game. No taps, app starts, changes or screenshots."""
import argparse
import csv
import json
import re
import shlex
import socket
import subprocess
import time
from contextlib import contextmanager

from compat import layer_name, present_times, summary
from guest import ADB, environment
from package_check import PACKAGE, PIXEL_FILES
from sdk import LOCAL, ROOT

HOME = LOCAL / "pixel"
PORT = 5052


def usb(*args, check=True, timeout=10, server=None, device=None):
    port=PORT if server is None else server
    selector=["-d"] if device is None else ["-s", device]
    env = environment()
    env.update(ANDROID_USER_HOME=str(HOME), HOME=str(HOME), USERPROFILE=str(HOME),
               ANDROID_ADB_SERVER_PORT=str(port), ADB_VENDOR_KEYS=str(HOME / "adbkey"))
    p = subprocess.run([ADB, "-P", str(port), *selector, *args], env=env, capture_output=True,
                       timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    if check and p.returncode:
        raise RuntimeError("Pixel USB command failed. Confirm USB debugging and cable.")
    return p.stdout.decode("utf-8", "replace").strip()


def read(cmd, **kwargs):
    return usb("shell", cmd, **kwargs)


@contextmanager
def connection(existing=False, *, stop=None):
    if not existing:
        HOME.mkdir(exist_ok=True, parents=True)
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            test.bind(("127.0.0.1", PORT))
        if not (HOME / "adbkey").exists():
            usb("keygen", HOME / "adbkey")
        usb("start-server")
    try:
        for _ in range(60):
            if stop is not None and stop.is_set():
                raise InterruptedError("Подключение отменено.")
            if usb("get-state", check=False) == "device":
                break
            time.sleep(1)
        else:
            raise RuntimeError("Pixel не найден. Проверьте USB и разрешение отладки.")
        if read("getprop ro.product.model") != "Pixel 8 Pro":
            raise RuntimeError("Not the expected Pixel")
        yield
    finally:
        if not existing:
            usb("kill-server", check=False)


def layers():
    cmd = f"dumpsys SurfaceFlinger --list | grep -F '{PACKAGE}'"
    return [layer_name(s) for s in read(cmd, check=False).splitlines()
            if PACKAGE in s and "SurfaceView" in s and len(s) < 400]


def thermal():
    return read("dumpsys thermalservice | grep -m1 'Thermal Status:'", check=False)


def parse_paths(output):
    paths = {}
    for line in output.splitlines():
        if not line.startswith("package:"):
            continue
        path = line[8:].strip()
        if not re.fullmatch(r"/data/app/(?:~~[A-Za-z0-9_=-]+/)?" + re.escape(PACKAGE) +
                            r"-[A-Za-z0-9_=-]+/[a-zA-Z0-9._-]+\.apk", path):
            raise ValueError("Unexpected installation path")
        name = path.rsplit("/", 1)[1]
        if name in paths:
            raise ValueError("Duplicate APK")
        paths[name] = path
    if set(paths) != set(PIXEL_FILES):
        raise ValueError("Installed split names differ from the reference")
    return paths


def check_apks():
    paths = parse_paths(read("pm path " + PACKAGE))
    expected = json.loads((ROOT / "results/pixel-hashes.json").read_text())
    actual = {}
    for name, path in paths.items():
        digest = read("sha256sum " + shlex.quote(path), timeout=90).split()[0]
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Missing APK SHA-256")
        actual[name] = digest
        print(name, "match" if digest == expected.get(name) else "different", flush=True)
    return 0 if expected == actual else 2


def sample(seconds, wait):
    print("Waiting for the game surface on Pixel 8 Pro", flush=True)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if read("pidof " + PACKAGE, check=False):
            names = layers()
            if names:
                break
        time.sleep(1)
    else:
        print("No game surface")
        return 2
    print("Surface found", names, flush=True)
    start = time.monotonic()
    thermal_before = thermal()
    sets, gaps = {}, {}
    next_query = 2
    while time.monotonic() - start < seconds:
        if time.monotonic() - start >= next_query:
            names = layers()
            next_query += 2
        for name in names:
            buf = read("dumpsys SurfaceFlinger --latency " + shlex.quote(name), check=False)
            batch = present_times(buf)
            if not batch:
                continue
            if name in sets and not batch.intersection(sets[name]):
                gaps[name] = gaps.get(name, 0) + 1
            sets.setdefault(name, set()).update(batch)
        time.sleep(0.35)
    report = {"device": "Pixel 8 Pro", "source": "SurfaceFlinger --latency, actualPresentTime",
              "duration_s": round(time.monotonic()-start, 3), "thermal_before": thermal_before,
              "thermal_after": thermal(), "layers": {}}
    out = ROOT / "results" / time.strftime("pixel-frames-%Y%m%d-%H%M%S")
    out.parent.mkdir(exist_ok=True)
    with out.with_suffix(".csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["layer", "actual_present_ns"])
        for name, ts in sets.items():
            metrics = summary(ts)
            if metrics:
                report["layers"][name] = dict(metrics, poll_gaps=gaps.get(name, 0))
                writer.writerows((name, t) for t in sorted(ts))
    data = json.dumps(report, indent=2)
    print(data)
    out.with_suffix(".json").write_text(data + "\n", encoding="utf-8")
    return 0 if report["layers"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--wait", type=int, default=120)
    parser.add_argument("--existing", action="store_true", help="Reuse a running lab USB server on port 5052")
    parser.add_argument("--check-apks", action="store_true", help="Only compare installed APK hashes to the USB reference")
    args = parser.parse_args()
    if not (1 <= args.seconds <= 1800 and 1 <= args.wait <= 600):
        parser.error("Expected --seconds 1..1800 and --wait 1..600")
    with connection(args.existing):
        raise SystemExit(check_apks() if args.check_apks else sample(args.seconds, args.wait))
