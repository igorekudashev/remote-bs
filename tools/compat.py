"""Reproduce startup, with no login, taps, app patching or online access."""
import argparse
from datetime import datetime, timedelta
import json
import re
import shlex
import time

from guest import adb, boot, shell
from measure import quantiles
from package_check import PACKAGE, verify
from sdk import ROOT, LOCAL, IMAGES


def describe():
    commands = {
        "android": "getprop ro.build.version.release",
        "api": "getprop ro.build.version.sdk",
        "build_type": "getprop ro.build.type",
        "build_tags": "getprop ro.build.tags",
        "play_store": "pm list packages com.android.vending",
        "page_bytes": "getconf PAGE_SIZE",
        "abis": "getprop ro.product.cpu.abilist",
        "zygote": "getprop ro.zygote",
        "bridge": "getprop ro.dalvik.vm.native.bridge",
        "translation": "getprop ro.ndk_translation.version",
        "gles": "dumpsys SurfaceFlinger | grep -i 'GLES:'",
        "vulkan": "cmd gpu vkjson | grep -E 'deviceName|apiVersion' | head -6",
        "features": "pm list features | grep -E 'vulkan|multitouch'",
        "display": "dumpsys display | grep -m1 DisplayDeviceInfo",
        "pixels": "wm size; wm density",
        "network": "dumpsys connectivity | grep -m 1 'Active default network'",
    }
    return {k: shell(cmd, check=False) for k, cmd in commands.items()}


def layer_name(line):
    # Android 16 --list wraps the layer name in a RequestedLayerState description.
    found = re.match(r"RequestedLayerState\{(.+?#\d+)(?:\s|})", line.strip())
    return found[1] if found else line.strip()


def present_times(data):
    rows = (line.split() for line in data.splitlines())
    return {int(row[1]) for row in rows if len(row) == 3 and row[1].isdigit()
            and 0 < int(row[1]) < 2**63 - 1}


def summary(times):
    ts = sorted(set(times))
    durations = [(b-a)/1e6 for a, b in zip(ts, ts[1:])]
    if not durations:
        return None
    return dict(presents=len(ts), span_s=round(sum(durations)/1000, 3),
                fps=round(len(durations)*1000/sum(durations), 2),
                **quantiles(durations), max_ms=round(max(durations), 4))


def diagnosis(logs, exit_info):
    """Keep only package-specific timing and error types. No opaque payloads."""
    events = []
    start = pid = None
    seen = set()
    # Some live builds omit the events buffer. Do not mix the two clocks for
    # a process that has both am_proc_start and ActivityManager's later line.
    proc_start = re.compile(r"am_proc_start: \[\d+,(\d+),\d+," + re.escape(PACKAGE) + ",")
    fallback = re.compile(r"ActivityManager: Start proc (\d+):" + re.escape(PACKAGE) + r"/")
    known = set(proc_start.findall(logs))
    missing_events = False
    fatal = False
    for line in logs.splitlines():
        if not re.match(r"\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} +\d+ ", line):
            continue
        proc = proc_start.search(line)
        backup = fallback.search(line) if not proc else None
        if proc or (backup and backup[1] not in known):
            missing_events = not proc
            proc = proc or backup
            pid = proc[1]
            fatal = False
            seen.add(pid)
            start = datetime.strptime("2000-" + line[:18], "%Y-%m-%d %H:%M:%S.%f")
            label = "ActivityManager: Start proc" if missing_events else "am_proc_start"
        elif not pid:
            continue
        elif re.search("am_crash: \\[" + pid + r",\d+," + re.escape(PACKAGE) + ",", line):
            label = "am_crash: " + line.split("am_crash: ")[1].split(",")[4]
        elif re.search(r"am_proc_died: \[\d+," + pid + ",", line):
            label = "am_proc_died"
        elif line.split()[2] == pid and re.search(r"\b(ndk_translation|berberis): ", line):
            label = re.split(r"\b(?:ndk_translation|berberis): ", line)[1].split(" at 0x")[0]
            if not re.fullmatch(r"Initialized (?:Berberis|NDK translation) \((?:aarch64|armv7l|\(null\))\)"
                                r"(?:, version [\d.]+)?|Undefined instruction 0x[a-fA-F0-9]+", label):
                continue
        elif line.split()[2] == pid and "FATAL EXCEPTION:" in line:
            label = "FATAL EXCEPTION"
            fatal = True
        elif missing_events and fatal and line.split()[2] == pid and "AndroidRuntime: tlb.O:" in line:
            label = "AndroidRuntime: tlb.O"
        elif line.split()[2] == pid and (sig := re.search(
                r"Fatal signal \d+ \((SIG\w+)\)(?:, code (-?\d+) \((\w+)\))?", line)):
            label = "Fatal signal " + sig[1]
            if sig[3]:
                label += " " + sig[3]
        elif line.split()[2] == pid and (version := re.search(
                r"houdini\s*: .*Initialize library\(version: ([\w.]+) RELEASE\).*successfully", line)):
            label = "Initialized Houdini " + version[1]
        else:
            continue
        delta = datetime.strptime("2000-" + line[:18], "%Y-%m-%d %H:%M:%S.%f") - start
        if delta < timedelta(days=-365):
            delta += timedelta(days=366)
        events.append({"ms": round(delta.total_seconds()*1000), "event": label})
    # Do not let an old crash from another process contaminate a new sample.
    reason = None
    if pid:
        for block in exit_info.split("ApplicationExitInfo #")[1:]:
            match = re.search(r"\bpid=(\d+)\b", block)
            if not match or match[1] not in seen:
                continue
            # Android 12L writes each field to a separate line.
            info = re.search(r"\bprocess=" + re.escape(PACKAGE) +
                             r"\s+reason=\d+ \([^\r\n]*?\)\s+subreason=\d+ \([^\r\n]*?\)\s+status=-?\d+", block)
            if info:
                reason = " ".join(info[0].split())
                break
    return {"last_exit": reason, "events": events}


def observe(logdir, duration, *, launcher=False):
    shell(f"am force-stop {PACKAGE}")
    adb("logcat", "-b", "all", "-c", check=False)
    shell("dumpsys SurfaceFlinger --timestats -clear -enable", check=False)
    start = time.monotonic()
    intent = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER " if launcher else ""
    launch = shell(f"am start -W {intent}-n {PACKAGE}/.GameApp", check=False, timeout=max(60, duration + 30))
    print(launch, flush=True)
    observation = {"am_start": launch, "samples": [], "present_windows": []}
    next_sample = 2
    while True:
        pid = shell(f"pidof {PACKAGE}", check=False)
        elapsed = round(time.monotonic()-start, 3)
        focus = shell("dumpsys window | grep -m1 'mCurrentFocus='", check=False)
        sample = dict(seconds=elapsed, pid=pid, focused=PACKAGE in focus)
        observation["samples"].append(sample)
        if not pid and elapsed >= (15 if duration >= 60 else 2):
            break
        if pid and elapsed >= next_sample:
            layers = shell("dumpsys SurfaceFlinger --list").splitlines()
            for layer in map(layer_name, layers):
                if PACKAGE in layer and "SurfaceView" in layer:
                    latency = shell("dumpsys SurfaceFlinger --latency " + shlex.quote(layer), check=False)
                    window = summary(present_times(latency))
                    if window:
                        observation["present_windows"].append(dict(seconds=elapsed, layer=layer, **window))
                        with (logdir / "presents.txt").open("a", encoding="utf-8") as f:
                            f.write(f"{elapsed} {layer}\n{latency}\n")
            next_sample += 2
        if elapsed >= duration:
            break
        time.sleep(0.35 if elapsed < 5 else 0.9)
    if pid:
        (logdir / "screen.png").write_bytes(adb("exec-out", "screencap", "-p", raw=True))
    time.sleep(1.0)
    exit_info = shell(f"dumpsys activity exit-info {PACKAGE}", check=False)
    times = shell("dumpsys SurfaceFlinger --timestats -dump", check=False)
    shell("dumpsys SurfaceFlinger --timestats -disable", check=False)
    logs = adb("logcat", "-d", "-v", "threadtime", "-b", "main", "-b", "system", "-b", "crash", "-b", "events")
    for name, value in [("exit", exit_info), ("logcat", logs), ("timestats", times)]:
        (logdir / f"{name}.txt").write_text(value, encoding="utf-8")
    observation.update(diagnosis(logs, exit_info))
    crashed = any(e["event"].startswith(("FATAL EXCEPTION", "am_crash:", "Fatal signal "))
                  for e in observation["events"])
    observation["last_state"] = ("process_absent" if not pid else
                                 "crash_detected" if crashed else "alive_needs_visual_check")
    if crashed:
        # Older Android releases may repeatedly relaunch an activity after a native crash.
        shell(f"am force-stop {PACKAGE}")
    print(observation["last_state"], observation["last_exit"], *observation["events"], sep="\n", flush=True)
    return observation


def main(args, boot_guest=boot, *, abi="arm64-v8a"):
    pixel = getattr(args, "pixel_splits", False)
    files = verify(abi, pixel=pixel)
    key = f"android-{args.image}"
    if not key.endswith("-" + args.gpu):
        key += "-" + args.gpu
    if args.no_vulkan is not None:
        key += "-gles" if args.no_vulkan else "-vk"
    if args.launcher:
        key += "-launcher"
    if abi != "arm64-v8a":
        key += "-" + abi
    if pixel:
        key += "-pixel"
    logdir = LOCAL / "logs" / (key + "-" + time.strftime("%Y%m%d-%H%M%S"))
    dest = ROOT / "results/latest" / (key + ".json")
    result = {"image": args.image, "gpu_mode": args.gpu,
              "vulkan_requested": None if args.no_vulkan is None else not args.no_vulkan,
              "intent": "MAIN/LAUNCHER" if args.launcher else "component", "runs": []}
    try:
        with boot_guest(args.image, logdir, gpu=args.gpu, vulkan=result["vulkan_requested"]):
            device = result["device"] = describe()
            print(json.dumps(device, indent=2), flush=True)
            if abi not in device["abis"].split(","):
                result["blocked"] = f"{abi} not supported by this image"
                raise RuntimeError(result["blocked"])
            print("Installing verified splits into private VM", flush=True)
            software_cpu = args.image in ("arm34", "arm32api", "lineage24-arm64")
            install = adb("install-multiple", "-r", "--no-incremental", *files,
                          timeout=900 if software_cpu else 240)
            result["installation"] = install
            print(install, flush=True)
            if "Success" not in install:
                raise RuntimeError(install)
            result["package"] = shell(f"dumpsys package {PACKAGE} | grep -E 'primaryCpuAbi=|versionCode=|splits='")
            print(result["package"], flush=True)
            if f"primaryCpuAbi={abi}" not in result["package"]:
                raise RuntimeError("Unexpected installed ABI")
            if pixel and "splits=[base, config.arm64_v8a, config.ru, config.xxhdpi, install_time_asset_pack]" not in result["package"]:
                raise RuntimeError("Guest split selection differs from the USB reference")
            for i in range(args.runs):
                subdir = logdir / str(i + 1)
                subdir.mkdir()
                result["runs"].append(observe(subdir, args.seconds, launcher=args.launcher))
    except Exception as e:
        result["error"] = str(e)
        raise
    finally:
        data = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        logdir.mkdir(parents=True, exist_ok=True)
        (logdir / "report.json").write_text(data, encoding="utf-8")
        if "error" not in result and result["runs"]:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(data, encoding="utf-8")
            print(f"Report: {dest}")
    return 2 if any(s["last_state"] != "alive_needs_visual_check" for s in result["runs"]) else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", choices=IMAGES, default="34")
    parser.add_argument("--launcher", action="store_true", help="Supply the standard Android MAIN/LAUNCHER intent")
    parser.add_argument("--abi", choices=["arm64-v8a", "armeabi-v7a"], default="arm64-v8a")
    parser.add_argument("--pixel-splits", action="store_true", help="Use the five APKs with SHA-256 confirmed on the Pixel")
    parser.add_argument("--gpu", choices=["host", "swiftshader"], default="host")
    parser.add_argument("--no-vulkan", action="store_true")
    parser.add_argument("--runs", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--seconds", type=int, default=30)
    args = parser.parse_args()
    if not 5 <= args.seconds <= 300:
        parser.error("--seconds must be 5..300")
    if args.pixel_splits and args.abi != "arm64-v8a":
        parser.error("The Pixel reference contains only the ARM64 split")
    raise SystemExit(main(args, abi=args.abi))
