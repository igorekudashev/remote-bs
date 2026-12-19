"""Observe default signal delivery in our own ARM64 app, never in the game."""
import argparse
import json
import re
import time

from guest import adb, boot, shell
from sdk import LOCAL, ROOT, IMAGES

APP = "dev.local.armfault"
APK = LOCAL / "control/fault/armfault.apk"
CASES = {1: "raise(SIGTRAP)", 2: "AArch64 BRK #1"}


def parse_case(log, mode):
    markers = list(re.finditer(rf"^\S+ +\S+ +(\d+) +\d+ I ArmFault\s*: case={mode} abi=arm64-v8a", log, re.M))
    if not markers:
        raise ValueError(f"No ARM64 start marker for case {mode}")
    marker = markers[-1]
    pid = marker[1]
    own = [s for s in log[marker.start():].splitlines()
           if re.match(rf"^\S+ +\S+ +{pid} +\d+ ", s)]
    messages = "\n".join(own)
    fatal = re.search(r"Fatal signal (\d+) \((SIG\w+)\)(?:, code (-?\d+))?", messages)
    op = re.search(r"Undefined instruction (0x[\da-fA-F]+)", messages)
    report = {"case": CASES[mode], "diagnostic_opcode": op[1] if op else None,
              "returned": "operation returned" in messages,
              "fatal_signal": fatal[2] if fatal else None,
              "signal_code": int(fatal[3]) if fatal and fatal[3] else None}
    if not fatal and not report["returned"]:
        raise ValueError(f"Unresolved termination of ARM64 case {mode}")
    return report


def measure(image, boot_guest=boot):
    if not APK.exists():
        raise FileNotFoundError("Run python tools/build_control.py --fault first")
    key = "armfault-" + image
    logdir = LOCAL / "logs" / (key + "-" + time.strftime("%Y%m%d-%H%M%S"))
    report = {"image": image, "package": APP, "cases": []}
    with boot_guest(image, logdir):
        if shell(f"pm path {APP}", check=False):
            raise RuntimeError(f"Existing installation of {APP}, refusing to replace")
        print(adb("install", "--no-incremental", APK))
        try:
            report["abi"] = shell(f"dumpsys package {APP} | grep primaryCpuAbi")
            if "primaryCpuAbi=arm64-v8a" not in report["abi"]:
                raise RuntimeError("Probe did not select arm64-v8a")
            report["bridge"] = shell("getprop ro.dalvik.vm.native.bridge")
            report["build"] = shell("getprop ro.build.type")
            for mode in CASES:
                # The test app is designed to terminate. Do not send input or dismiss any dialogs.
                shell(f"am force-stop {APP}")
                adb("logcat", "-b", "all", "-c", check=False)
                print(shell(f"am start -n {APP}/android.app.NativeActivity --ei test_case {mode}"))
                case = None
                for _ in range(20):
                    time.sleep(0.5)
                    logs = adb("logcat", "-d", "-v", "threadtime", "-b", "main", "-b", "crash")
                    try:
                        case = parse_case(logs, mode)
                        break
                    except ValueError:
                        continue
                (logdir / f"case-{mode}.txt").write_text(logs, encoding="utf-8")
                if case is None:
                    raise RuntimeError(f"No conclusive result for case {mode}, see {logdir}")
                print(case, flush=True)
                report["cases"].append(case)
                time.sleep(2)
        finally:
            adb("uninstall", APP, check=False)
    (ROOT / "results").mkdir(exist_ok=True)
    data = json.dumps(report, indent=2) + "\n"
    (logdir / "report.json").write_text(data, encoding="utf-8")
    (ROOT / "results" / (key + ".json")).write_text(data, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", choices=IMAGES, default="34")
    measure(parser.parse_args().image)
