"""Use the SDK/NDK directly to make a local, native-only diagnostic APK."""
import os
from pathlib import Path
import secrets
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

from sdk import SDK, LOCAL

SRC = Path(__file__).parent.resolve() / "control"
OUT = LOCAL / "control"
NDK = SDK / "ndk/30.0.16248370"
BT = SDK / "build-tools/36.0.0"
APK = OUT / "armprobe.apk"


def build(*, fault_probe=False, cpu_probe=False):
    if cpu_probe and fault_probe:
        raise ValueError("Select exactly one diagnostic")
    OUT.mkdir(parents=True, exist_ok=True)
    glue = NDK / "sources/android/native_app_glue"
    clang = NDK / "toolchains/llvm/prebuilt/windows-x86_64/bin/clang.exe"
    if not clang.exists():
        raise FileNotFoundError("Run tools/sdk.py with --ndk, see README")
    key = OUT / "local-only.p12"
    env = os.environ.copy()
    password = OUT / "key.pass"
    if not key.exists():
        password.write_text(secrets.token_hex(24))
    env["PROBE_PASS"] = password.read_text()

    work = OUT / "cpu" if cpu_probe else OUT / "fault" if fault_probe else OUT
    work.mkdir(exist_ok=True)
    apk = work / "armwork.apk" if cpu_probe else work / "armfault.apk" if fault_probe else APK
    def run(*cmd):
        subprocess.run(cmd, check=True, cwd=work, env=env, timeout=90)

    native = ([SRC / "cpu/work.c", "-llog"] if cpu_probe else [SRC / "fault.c", "-llog"] if fault_probe else
              ["-I", glue, SRC / "probe.c", glue / "android_native_app_glue.c",
               "-landroid", "-lnativewindow", "-llog", "-lEGL", "-lGLESv3", "-lvulkan"])
    run(clang, "--target=aarch64-linux-android32", "-Wall", "-O2", "-fPIC", "-shared",
        "-Wl,-z,defs", "-Wl,-z,max-page-size=16384", "-Wl,-soname,libprobe.so",
        "-o", "libprobe.so", *native)
    manifest = SRC / ("cpu/AndroidManifest.xml" if cpu_probe else
                      "fault/AndroidManifest.xml" if fault_probe else "AndroidManifest.xml")
    run(BT / "aapt2.exe", "link", "-o", "unsigned.apk", "--manifest", manifest,
        "-I", SDK / "platforms/android-34/android.jar")
    with ZipFile(work / "unsigned.apk", "a", compression=ZIP_DEFLATED) as z:
        z.write(work / "libprobe.so", "lib/arm64-v8a/libprobe.so")
    run(BT / "zipalign.exe", "-f", "4", "unsigned.apk", "aligned.apk")
    if not key.exists():
        run("keytool", "-genkeypair", "-alias", "probe", "-keyalg", "RSA", "-keysize", "2048",
            "-validity", "3650", "-dname", "CN=Local ARM64 Test", "-keystore", key,
            "-storepass:env", "PROBE_PASS", "-storetype", "PKCS12")
    signer = ("java", "-jar", BT / "lib/apksigner.jar")
    run(*signer, "sign", "--ks", key, "--ks-pass", "env:PROBE_PASS", "--out", apk, "aligned.apk")
    run(*signer, "verify", apk)
    print(apk)
    return apk


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fault", action="store_true", help="Build the isolated AArch64 exception test")
    parser.add_argument("--cpu", action="store_true", help="Build fixed native AArch64 workloads")
    args=parser.parse_args()
    build(fault_probe=args.fault,cpu_probe=args.cpu)
