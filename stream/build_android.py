"""Build the client, the diagnostics activity and the AVD-only shell relay with the SDK."""
from pathlib import Path
import argparse
import os
import secrets
import subprocess as sp
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
LOCAL = HERE.parent / ".local"
SDK = LOCAL / "sdk"
BT = SDK / "build-tools/36.0.0"
ANDROID = SDK / "platforms/android-34/android.jar"
OUT = LOCAL / "stream"
DIST = HERE.parent / "dist"


def build(name, lab=False):
    if name == "virgl":
        clang = SDK/"ndk/30.0.16248370/toolchains/llvm/prebuilt/windows-x86_64/bin/clang.exe"
        OUT.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=OUT) as directory:
            binary = Path(directory)/"virgl_poll"
            sp.run([clang, "--target=x86_64-linux-android32", "-O2", "-Wall", "-Werror",
                    "-o", binary, HERE/"guest/virgl_poll.c"], check=True, timeout=90)
            binary.replace(OUT/"virgl_poll")
        return
    keydir = OUT / "sign"
    keydir.mkdir(exist_ok=True, parents=True)
    label = name + ("-lab" if lab else "")
    target = DIST if label == "client" else OUT
    target.mkdir(exist_ok=True)
    key = keydir / ("lab.p12" if lab else "stream.p12")
    env = os.environ.copy()
    password = key.with_suffix(".pass")
    if not key.exists() and not password.exists():
        password.write_text(secrets.token_hex(28))
    env["STREAM_PASS"] = password.read_text()
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        work = Path(directory)
        def run(*cmd):
            sp.run(cmd, check=True, env=env, cwd=work, timeout=100)
        source = sorted((HERE/name).glob("*.java"))
        if lab:
            source.extend((HERE/"labclient").glob("*.java"))
        classes = work / "classes"
        classes.mkdir()
        run("javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options",
            "-bootclasspath", os.pathsep.join(map(str, [BT/"core-lambda-stubs.jar", ANDROID])), "-d", classes, *source)
        run("java", "-cp", BT/"lib/d8.jar", "com.android.tools.r8.D8", "--min-api", "31",
            "--lib", ANDROID, "--output", work, *classes.rglob("*.class"))
        if name == "guest":
            with zipfile.ZipFile(OUT/"touch.jar", "w") as archive:
                archive.write(work/"classes.dex", "classes.dex")
            return
        manifest = (HERE/name/"AndroidManifest.xml").read_text(encoding="utf-8")
        if lab:
            manifest = manifest.replace('android:debuggable="false"', 'android:debuggable="true"')
            manifest = manifest.replace('package="dev.local.pixelstream"', 'package="dev.local.pixelstream.lab"')
            manifest = manifest.replace('dev.local.pixelstream.Player', 'dev.local.pixelstream.TestPlayer')
        (work/"AndroidManifest.xml").write_text(manifest, encoding="utf-8")
        run(BT/"aapt2.exe", "link", "-o", "unsigned.apk", "--manifest", "AndroidManifest.xml", "-I", ANDROID)
        with zipfile.ZipFile(work/"unsigned.apk", "a", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(work/"classes.dex", "classes.dex")
        run(BT/"zipalign.exe", "-f", "4", "unsigned.apk", "aligned.apk")
        if not key.exists():
            run("keytool", "-genkeypair", "-alias", "local", "-keyalg", "RSA", "-keysize", "3072",
                "-validity", "3650", "-dname", "CN=Local Pixel Stream", "-keystore", key,
                "-storepass:env", "STREAM_PASS", "-storetype", "PKCS12")
        signer = ("java", "-jar", BT/"lib/apksigner.jar")
        apk = target / ("PixelStream.apk" if label == "client" else label+".apk")
        run(*signer, "sign", "--ks", key, "--ks-pass", "env:STREAM_PASS", "--v4-signing-enabled", "false",
            "--out", apk, "aligned.apk")
        run(*signer, "verify", apk)
        print(apk)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["client", "guest", "scope", "home", "virgl"])
    args = parser.parse_args()
    for component in [args.only] if args.only else ("guest", "scope", "home", "client"):
        build(component)
        if component == "client":
            build("client", True)
