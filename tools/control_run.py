"""Verify AArch64 execution and measure presentation in the guest, independently of the game."""
import argparse
import csv
import json
import re
import shlex
import time

from build_control import APK
from guest import adb, boot, shell
from compat import layer_name, present_times, summary
from sdk import ROOT, LOCAL, IMAGES

APP = "dev.local.armprobe"


def native_messages(log):
    return [s.split("): ", 1)[1] for s in log.splitlines()
            if re.match(r"^I/ArmProbe\s*\(\s*\d+\): ", s)]


def save_failure(logdir, dest):
    raw = logdir / "logcat.txt"
    renderer = logdir / "renderer.txt"
    report = {"apk": "native arm64-v8a only", "result": "no_native_frames",
              "log": native_messages(raw.read_text(encoding="utf-8")),
              "surfaceflinger_gles": renderer.read_text(encoding="utf-8").strip() if renderer.exists() else None}
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def sample(seconds, logdir, output, *, expected="2244x1008", poll_interval=.55):
    adb("logcat", "-b", "all", "-c", check=False)
    print(shell(f"am start -W -n {APP}/android.app.NativeActivity"), flush=True)
    time.sleep(3)
    names = map(layer_name, shell("dumpsys SurfaceFlinger --list").splitlines())
    layers = [name for name in names if name.startswith((APP + "/android.app.NativeActivity#",
                                                        "VRI-" + APP + "/android.app.NativeActivity#"))]
    print(layers, flush=True)
    shell("dumpsys SurfaceFlinger --timestats -clear -enable")
    shell("dumpsys SurfaceFlinger --latency-clear", check=False)
    begin = time.monotonic()
    stamps = {layer: set() for layer in layers}
    gaps = {layer: 0 for layer in layers}
    while time.monotonic() - begin < seconds and shell(f"pidof {APP}", check=False):
        time.sleep(poll_interval)
        for layer in layers:
            data = shell("dumpsys SurfaceFlinger --latency " + shlex.quote(layer), check=False)
            new = present_times(data)
            if new and stamps[layer] and not new.intersection(stamps[layer]):
                gaps[layer] += 1
            stamps[layer].update(new)
    stats = shell("dumpsys SurfaceFlinger --timestats -dump")
    shell("dumpsys SurfaceFlinger --timestats -disable")
    (logdir / "timestats.txt").write_text(stats, encoding="utf-8")
    log = adb("logcat", "-d", "-v", "brief")
    (logdir / "logcat.txt").write_text(log, encoding="utf-8")
    messages = native_messages(log)
    print(*messages[:6], sep="\n")
    print(*messages[-2:], sep="\n")
    if not any("AArch64 GLES" in m for m in messages) or not any("swapCount=" in m for m in messages):
        save_failure(logdir, output.with_name("failed-" + output.name))
        raise RuntimeError(f"No native frames, see {logdir}")
    sizes = [m.split("size=")[-1] for m in messages if "swapCount=" in m]
    steady = expected or (sizes[-1] if sizes else None)
    if len(sizes) < 2 or steady == "1x1" or any(s != steady for s in sizes[1:]):
        raise RuntimeError(f"Unexpected active surface dimensions: {sizes}")
    if not shell(f"pidof {APP}", check=False):
        raise RuntimeError("Control exited early")
    sf = []
    for block in stats.split("layerName = ")[1:]:
        if APP not in block.splitlines()[0]:
            continue
        sf.append({k: v.strip() for k, v in re.findall(
            r"^(layerName|totalFrames|droppedFrames|averageFPS|lateAcquireFrames) = (.+)$",
            "layerName = " + block, re.M)})
    metrics = {k: {**summary(v), "poll_gaps": gaps[k]} for k, v in stamps.items() if len(v) > 1}
    if not metrics or any(v["poll_gaps"] for v in metrics.values()):
        print("Discontinuous measurement:",metrics,sf,flush=True)
        raise RuntimeError("No continuous SurfaceFlinger presentation timestamps")
    print("SurfaceFlinger:", sf, metrics, flush=True)
    report = {"apk": "native arm64-v8a only", "log": messages, "timestats": sf, "latency": metrics}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    with output.with_suffix(".csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["layer", "actual_present_ns"])
        for layer, times in stamps.items():
            writer.writerows((layer, t) for t in sorted(times))


def main(image, seconds, *, boot_guest=boot, expected="2244x1008"):
    if not APK.exists():
        raise FileNotFoundError("Run tools/build_control.py first")
    key = f"control-{image}"
    logdir = LOCAL / "logs" / (key + "-" + time.strftime("%Y%m%d-%H%M%S"))
    with boot_guest(image, logdir):
        print(adb("install", "-r", "--no-incremental", APK))
        try:
            sample(seconds, logdir, ROOT / "results" / (key + ".json"), expected=expected,
                   poll_interval=.20 if image in ("digitalis17", "teto17") else .55)
        finally:
            adb("uninstall", APP, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", choices=IMAGES, default="34")
    parser.add_argument("--seconds", type=int, default=15)
    args = parser.parse_args()
    if not 5 <= args.seconds <= 180:
        parser.error("--seconds must be 5..180")
    main(args.image, args.seconds)
