"""Verify the supplied APKM without rewriting any APK or running an APKM installer."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
from zipfile import ZipFile

from sdk import ROOT, SDK, LOCAL

PACKAGE = "com.supercell.brawlstars"
# Published certificate fingerprint, APKMirror release 70.888 (see docs).
SIGNER = "731a29e80b7ca89c7e9b39d381821ee8dccd1b0456782f788650945e7d60d8d3"
BUILD = SDK / "build-tools/36.0.0"
FILES = ["base.apk", "split_config.arm64_v8a.apk", "split_config.xhdpi.apk",
         "split_config.en.apk", "split_config.ru.apk", "split_install_time_asset_pack.apk"]
PIXEL_FILES = ["base.apk", "split_config.arm64_v8a.apk", "split_config.ru.apk",
               "split_config.xxhdpi.apk", "split_install_time_asset_pack.apk"]
ABI_CONFIG = {
    "arm64-v8a": ("split_config.arm64_v8a.apk", 2, 183, "aarch64_elf_count"),
    "armeabi-v7a": ("split_config.armeabi_v7a.apk", 1, 40, "arm_elf_count"),
}


def run(*cmd):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
    output = p.stdout.decode("utf-8", "replace")
    if p.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {output[:2000]}")
    return output


def sha256(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify(abi="arm64-v8a", *, pixel=False):
    split_name, elf_class, machine, count_key = ABI_CONFIG[abi]
    files = [split_name if name == FILES[1] else name for name in FILES]
    if pixel:
        if abi != "arm64-v8a":
            raise ValueError("The reference Pixel package is ARM64 only")
        files = PIXEL_FILES
    bundle, = ROOT.glob("*.apkm")
    digest = sha256(bundle)
    out = LOCAL / "apk" / digest
    out.mkdir(parents=True, exist_ok=True)
    report = {"apkm_sha256": digest, "signer_sha256": SIGNER, "files": {}}
    with ZipFile(bundle) as z:
        if any(z.namelist().count(name) != 1 for name in files):
            raise RuntimeError("Missing or duplicate required APK")
        if sum(z.getinfo(n).file_size for n in files) > 4 * 1024**3:
            raise RuntimeError("Unexpected package size")
        for name in files:
            dest = out / name
            print(f"Checking {name}", flush=True)
            if not dest.is_file() or dest.stat().st_size != z.getinfo(name).file_size:
                with z.open(name) as src, dest.open("wb") as target:
                    shutil.copyfileobj(src, target, 1024**2)
            signatures = run("java", "-jar", BUILD / "lib/apksigner.jar", "verify",
                             "--print-certs", "--verbose", dest)
            certs = re.findall(r"Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]+)", signatures)
            if [x.lower() for x in certs] != [SIGNER]:
                raise RuntimeError(f"Unknown signer(s): {name}, {certs}")
            report["files"][name] = {"size": dest.stat().st_size, "sha256": sha256(dest)}
    manifest = run(BUILD / "aapt2.exe", "dump", "badging", out / "base.apk")
    (out / "badging.txt").write_text(manifest, encoding="utf-8")
    if f"package: name='{PACKAGE}'" not in manifest:
        raise RuntimeError("Unexpected package ID")
    report["manifest"] = [s.strip() for s in manifest.splitlines() if s.strip().startswith(
        ("package:", "sdkVersion:", "minSdkVersion:", "targetSdkVersion:", "launchable-activity:", "uses-gl-es:"))]
    with ZipFile(out / split_name) as split:
        libs = [n for n in split.namelist() if n.startswith(f"lib/{abi}/") and n.endswith(".so")]
        if not libs:
            raise RuntimeError(f"No {abi} native libraries in split")
        for lib in libs:
            with split.open(lib) as f:
                header = f.read(20)
            if header[:6] != b"\x7fELF" + bytes([elf_class, 1]) or int.from_bytes(header[18:20], "little") != machine:
                raise RuntimeError(f"Invalid {abi} ELF header: {lib}")
        report[count_key] = len(libs)
    print(*report["manifest"], sep="\n")
    print("Verified signer and", abi, "headers:", SIGNER, len(libs), flush=True)
    (ROOT / "results").mkdir(exist_ok=True)
    name = "package.json" if abi == "arm64-v8a" else f"package-{abi}.json"
    if pixel:
        reference = json.loads((ROOT / "results/pixel-hashes.json").read_text())
        if reference != {n: v["sha256"] for n, v in report["files"].items()}:
            raise RuntimeError("The five APKs do not match the USB reference")
        name = "package-pixel.json"
    (ROOT / "results" / name).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return [out / n for n in files]


if __name__ == "__main__":
    verify()
