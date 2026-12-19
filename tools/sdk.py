"""Fetch versioned, checksum-verified Windows SDK packages into .local only."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import zipfile

ROOT = (Path(sys.executable).resolve().parents[2] if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[1])
LOCAL = ROOT / ".local"
SDK = LOCAL / "sdk"
URL = "https://dl.google.com/android/repository/"
IMAGES = {
    "play32": ("32", "google_apis_playstore"),
    "33": ("33", "google_apis"),
    "34": ("34", "google_apis"),
    "35": ("35", "google_apis"),
    "36": ("36", "google_apis"),
    "36k16": ("36", "google_apis_ps16k"),
    "aosp34": ("34", "default"),
    "aosp37": ("37.0", "default"),
    "play34": ("34", "google_apis_playstore"),
    "play37": ("37.0", "google_apis_playstore"),
    "arm34": ("34", "google_apis"),
    "arm32api": ("32", "default"),
    "digitalis17": ("37.0", "digitalis17"),
    "teto17": ("37.0", "teto17"),
    "teto17first": ("37.0", "teto17first"),
}
LOCAL_IMAGES = {"digitalis17": LOCAL / "digitalis/image", "teto17": LOCAL / "teto/image",
                "teto17first": LOCAL / "teto-first/image"}


def image_abi(image):
    return "arm64-v8a" if image in ("arm34", "arm32api") else "x86_64"


def image_path(image):
    if image in LOCAL_IMAGES:
        return str(LOCAL_IMAGES[image])
    api, tag = IMAGES[image]
    return f"system-images/android-{api}/{tag}/{image_abi(image)}"


# SHA-1 and byte lengths from Google's repository2-3.xml and sys-img2-3.xml.
PACKAGES = {
    "platform-tools": ("platform-tools_r37.0.3-win.zip", 8188601, "7fea85bc18d0480bc81d3603952d666f49496e5a"),
    "build-tools/36.0.0": ("build-tools_r36_windows.zip", 58699878, "f16ccffd34de8790dede813a6c7d8e2c11a27b50"),
    "platforms/android-34": ("platform-34-ext7_r03.zip", 63180081, "1f2e9478d6a7601425ceaa553311dc43191f103d"),
    "ndk/30.0.16248370": ("android-ndk-r30-windows.zip", 727980788, "9bf167a1985fa7d4a036186b78f702eab9179408"),
    "emulator": ("emulator-windows_x64-16970787.zip", 456613348, "7599293267e61ce67423f87848ff8219da09258b"),
    "system-images/android-32/google_apis_playstore/x86_64": ("sys-img/google_apis_playstore/x86_64-32_r04-windows.zip", 1503885352, "33fd570f0c5f14fe82b6507eab87017715368df7"),
    "system-images/android-33/google_apis/x86_64": ("sys-img/google_apis/x86_64-33_r17.zip", 1707857511, "2b96f5bd5c79bfe1cc645e70b3e630b5755d9711"),
    "system-images/android-34/google_apis/x86_64": ("sys-img/google_apis/x86_64-34_r14.zip", 1563721130, "e0f6c9a0691aa27bd597d0deb1bcfdc943ac8ca7"),
    "system-images/android-34/google_apis/arm64-v8a": ("sys-img/google_apis/arm64-v8a-34_r14.zip", 1610393229, "2fe8b46d419a3400e30f31b0152b241b50c8b99f"),
    "system-images/android-32/default/arm64-v8a": ("sys-img/android/arm64-v8a-32_r02.zip", 643262633, "c57d92a4131590b2a3b62f2a728766aa6bbec57f"),
    "system-images/android-35/google_apis/x86_64": ("sys-img/google_apis/x86_64-35_r09.zip", 1738815903, "0103e6dab21290c4b9d16550a3ce99476f884eef"),
    "system-images/android-36/google_apis/x86_64": ("sys-img/google_apis/x86_64-36_r07.zip", 1895447397, "c6bf44bdcd885bb902b4ba752d111a073ad7a817"),
    "system-images/android-36/google_apis_ps16k/x86_64": ("sys-img/google_apis/x86_64-ps16k-36_r07.zip", 1849428145, "dd783282e84bf475a02eba6777c79fc5695e1583"),
    "system-images/android-34/default/x86_64": ("sys-img/android/x86_64-34_r04.zip", 720747116, "5f6a249f9bc3b1b4c459b13ce2eb646c9680bed1"),
    "system-images/android-37.0/default/x86_64": ("sys-img/android/x86_64-37.0_r06.zip", 907680404, "8842a57a6b146423debb46c1496a9c0986aa1b9e"),
    "system-images/android-34/google_apis_playstore/x86_64": ("sys-img/google_apis_playstore/x86_64-34_r14.zip", 1510752654, "01d32617fd1937e540faf8731d70cf50e35af854"),
    "system-images/android-37.0/google_apis_playstore/x86_64": ("sys-img/google_apis_playstore/x86_64-37.0_r08.zip", 2233472201, "7ba53fe131fad2cfc3de2b88e32fde5c529fc9c7"),
}


def install(name):
    dest = SDK / name
    src, size, expected = PACKAGES[name]
    stamp = dest / ".archive-sha1"
    if stamp.is_file() and stamp.read_text().strip() == expected:
        print("Already unpacked:", name, flush=True)
        return
    if dest.exists():
        raise RuntimeError(f"Unmanaged directory {dest}, refusing to replace")
    # Google APIs and Google Play often use the same ZIP filename.
    cache = LOCAL / "downloads" / src
    cache.parent.mkdir(parents=True, exist_ok=True)
    if not cache.exists() or cache.stat().st_size != size:
        print("Downloading:", src, size, flush=True)
        subprocess.run(["curl.exe", "-q", "--proto", "=https", "--proto-redir", "=https",
                        "-fsSL", "--retry", "4", "--connect-timeout", "20", "--speed-time", "50",
                        "--speed-limit", "1024", "-C", "-", "-o", str(cache), URL + src], check=True)
    with cache.open("rb") as f:
        if os.fstat(f.fileno()).st_size != size or hashlib.file_digest(f, "sha1").hexdigest() != expected:
            raise RuntimeError(f"Invalid archive {cache}, refusing to extract")
    print("Verified, unpacking:", name, flush=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=LOCAL) as tmp, zipfile.ZipFile(cache) as z:
        z.extractall(tmp)
        top, = [p for p in Path(tmp).iterdir() if p.is_dir()]
        (top / stamp.name).write_text(expected + "\n")
        top.rename(dest)
    print("Ready:", dest, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accept-sdk-license", action="store_true", required=True,
                        help="You agree to https://developer.android.com/studio/terms")
    parser.add_argument("--image", choices=IMAGES, default="34")
    parser.add_argument("--ndk", action="store_true", help="Include the NDK for the ARM64 control")
    args = parser.parse_args()
    if args.image in LOCAL_IMAGES and not (LOCAL_IMAGES[args.image] / "system.img").is_file():
        parser.error("Assemble the AOSP 17 image using tools/build_digitalis.py first")
    for package in PACKAGES:
        if package.startswith("ndk/") and not args.ndk:
            continue
        if not package.startswith("system-images/") or package == image_path(args.image):
            install(package)
