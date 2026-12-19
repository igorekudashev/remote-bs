import csv
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from compat import diagnosis, layer_name, present_times, summary, PACKAGE
from fault_run import parse_case
from control_run import native_messages
import bliss_run
import lineage_run
import guest
from pixel_sample import parse_paths
from package_check import PIXEL_FILES
from measure import quantiles
from sdk import ROOT, IMAGES, PACKAGES, image_path, image_abi


class Analysis(unittest.TestCase):
    def test_only_confirm_default_during_normal_boot_countdown(self):
        import virtio_x64 as vm
        normal=b"\x1b[5;3H*LineageOS 24.0    \x1b[m"
        timer=b"The highlighted entry will be executed automatically in 10s."
        self.assertTrue(vm.default_menu_visible(normal+timer))
        for data in (b"", normal, timer, normal+normal+timer,
                     normal.replace(b"24.0",b"24.0 Recovery")+timer,
                     normal+timer+b" Booting `LineageOS 24.0'",
                     normal+timer+b"Linux version",normal+timer+b"Loading parameters"):
            self.assertFalse(vm.default_menu_visible(data))

    def test_whpx_launch_evidence(self):
        j=json.loads((ROOT/"results/whpx/lineage24-x64.json").read_bytes())
        self.assertIn("virgl",j["device"]["gles"])
        self.assertEqual(j["device"]["bridge"],"libberberis_arm64.so")
        self.assertEqual(j["device"]["abis"],"x86_64,arm64-v8a")
        self.assertEqual(len(j["runs"]),2)
        for r in j["runs"]:
            self.assertIsNone(r["last_exit"])
            self.assertTrue(any("SurfaceView" in x["layer"] and x["presents"] for x in r["present_windows"]))
            self.assertGreaterEqual(r["samples"][-1]["seconds"],50)
            self.assertEqual(len({s["pid"] for s in r["samples"] if s["pid"]}),1)

    def test_dedicated_whpx_endpoint(self):
        import virtio_x64 as vm
        self.assertEqual(guest.WHPX_ENDPOINT,(vm.SERVER,vm.SERIAL))
        with patch.object(vm,"verify"),patch.object(vm,"drive",return_value="snapshot=on"):
            cmd=vm.command(51234,gpu="sdl")
            self.assertEqual(cmd[cmd.index("-accel")+1],"whpx")
            self.assertIn("restrict=on",cmd[cmd.index("-netdev")+1])
            self.assertIn("hostfwd=tcp:127.0.0.1:5662-",cmd[cmd.index("-netdev")+1])
            self.assertFalse(any("usb-" in str(x) for x in cmd))
            for kw in (dict(setup=True,profile="play"),dict(stock=True,gate=Mock()),
                       dict(profile="prepare",gate=Mock()),dict(profile="play",gate=Mock(args=[])),
                       dict(panel_hz=120,size=(1122,504)),dict(cores=3)):
                with self.assertRaises(ValueError):
                    vm.command(51234,gpu="sdl",**kw)
            with tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                (root/"disk.json").write_text("{}")
                with patch.object(vm,"BASE",root),patch.object(vm,"READY",root/"disk.json"), \
                        patch.object(vm,"ARENA",root/"arena"),patch.object(vm,"ACTIVE",root/"inactive.json"):
                    cmd=vm.command(51234,gpu="sdl",profile="play",size=(2992,1344),panel_hz=120,
                                   gate=Mock(args=["-object","filtered"]))
                    self.assertIn("filtered",cmd)
                    self.assertIn("restrict=off",cmd[cmd.index("-netdev")+1])
                    self.assertIn("virtio-gpu-gl-pci,xres=2992,yres=1344",cmd)
                    cmd=vm.command(51234,gpu="sdl",profile="temporary",size=(2244,1008),panel_hz=120)
                    self.assertIn("PixelStreamARM64-WHPX-Pad2",cmd)
                    self.assertIn("virtio-gpu-gl-pci,xres=2248,yres=1008",cmd)
                    fast=vm.command(51234,gpu="sdl",profile="temporary",size=(2244,1008),panel_hz=240)
                    self.assertIn("PixelStreamARM64-WHPX-Pad2",fast)
                    self.assertIn("virtio-gpu-gl-pci,xres=2248,yres=1008",fast)

    def test_whpx_boot_setting(self):
        import mode_probe as mode
        if not mode.vm.IMAGE.is_file():
            self.skipTest("Private x64 image not installed")
        for preset, text in mode.OPTIONS.items():
            block=mode.sector(preset)
            self.assertEqual(len(block),512)
            self.assertIn(b"$kernel_cmdline_dynamic $@ "+text.encode()+b"\n",block)
            self.assertEqual(block.count(b"video="),1)
            self.assertIn(b"eval initrd",block)
        with self.assertRaises(ValueError):
            mode.panel_disk(ROOT/"other.qcow2",True,(1496,672))

    def test_recorded_cpu_comparison(self):
        import hashlib
        import cpu_run
        variants=json.loads((ROOT/"results/arm64-work.json").read_bytes())
        self.assertEqual(set(variants),{"tcg","tcg-pcores","34","digitalis17"})
        self.assertEqual(len({v["apk_sha256"] for v in variants.values()}),1)
        for data in variants.values():
            self.assertEqual(data["cpus"],"0-5")
            self.assertEqual(len(data["runs"]),3)
            for r in data["runs"]:
                self.assertEqual(len(r["measured_ns"]),80)
                self.assertEqual(hashlib.sha256(struct.pack("<90I",*r["outputs"])).hexdigest(),cpu_run.REFERENCE)
            for i,k in enumerate(("scalar_ms","neon_ms")):
                self.assertEqual(quantiles([row[i]/1e6 for run in data["runs"] for row in run["measured_ns"]]),
                                 data["pooled"][k])

    def test_fixed_cpu_series(self):
        from cpu_run import parse
        rows=[f"{i} 2500000 9000000 2300000 8999000 {i+31}" for i in range(90)]
        s=parse("\n".join(rows))
        self.assertEqual(len(s["measured_ns"]),80)
        self.assertEqual(s["scalar_ms"]["p99_ms"],2.5)
        self.assertEqual(s["neon_thread_ms"]["p50_ms"],8.999)
        with self.assertRaises(ValueError):
            parse("\n".join(rows[:-1]))
        with self.assertRaises(ValueError):
            parse("\n".join(rows).replace("2500000","0",1))

    def test_checked_game_offline_preserves_early_gate(self):
        with patch.object(lineage_run,"PROFILE","cpu"),patch.object(lineage_run,"SNAPSHOT",True), \
                patch.object(lineage_run,"VIRGL",True),patch.object(lineage_run,"SDL","on"), \
                patch.object(lineage_run,"WIDTH",1496),patch.object(lineage_run,"HEIGHT",672), \
                patch.object(lineage_run,"EDID",False),patch.object(lineage_run,"overlay",return_value="test"), \
                patch.object(lineage_run,"sha",side_effect=lambda f:
                    "399ac9b06da6f18c88759b8bd7cb92e25af2f10f65cea6be2e9856f361726de4" if f==lineage_run.EXE else
                    "67b319d14dc0d20333950b22df5732c8f1a5d39de22208783341be2f9052d3c0" if f==lineage_run.FW else
                    lineage_run.FILES[f.name]):
            cmd=lineage_run.command(54320)
            self.assertIn("virtio-gpu-gl-pci,edid=off,xres=1496,yres=672",cmd)
            self.assertFalse(any("usb-" in str(arg) for arg in cmd))
            self.assertIn("restrict=on",cmd[cmd.index("-netdev")+1])
            with patch.object(lineage_run,"WIDTH",1122), self.assertRaises(ValueError):
                lineage_run.command(54320)

    def test_translator_log_redaction(self):
        logs = [
            f"01-01 10:00:04.010  42  45 I am_proc_start: [0,102,1111,{PACKAGE},activity,Test]",
            "01-01 10:00:04.030  102  102 I berberis: Initialized Berberis (aarch64)",
            "01-01 10:00:04.040  102  102 D berberis: ",
            "01-01 10:00:04.050  102  102 I berberis: createNamespace: name=a default_path=/data/test",
            "01-01 10:00:04.060  102  102 W berberis: Undefined instruction 0xd4200020 at 0xaaa",
        ]
        result = diagnosis("\n".join(logs), "")
        self.assertEqual([x["event"] for x in result["events"]],
                         ["am_proc_start","Initialized Berberis (aarch64)","Undefined instruction 0xd4200020"])

    def test_digitalis_control_and_original_starts(self):
        runs=json.loads((ROOT/"results/digitalis17-game.json").read_bytes())
        self.assertEqual(runs["device"]["abis"],"x86_64,arm64-v8a")
        self.assertIn("primaryCpuAbi=arm64-v8a",runs["package"])
        self.assertEqual(len(runs["runs"]),2)
        for sample in runs["runs"]:
            self.assertEqual(sample["last_state"],"process_absent")
            self.assertEqual(sample["present_windows"],[])
            self.assertIn("am_crash: tlb.O",[e["event"] for e in sample["events"]])
        control=json.loads((ROOT/"results/control-digitalis17.json").read_bytes())
        with (ROOT/"results/control-digitalis17.csv").open(newline="") as rows:
            times=[int(row["actual_present_ns"]) for row in csv.DictReader(rows)]
        expected,=control["latency"].values()
        self.assertEqual(expected,dict(**summary(times),poll_gaps=0))

    def test_guest_monitor_protocol(self):
        stream = Mock()
        stream.readline.side_effect = [b'{"QMP":{}}', b'{"event":"RESET"}', b'{"return":{}}',
                                       b'{"return":{}}', b'{"error":{"desc":"invalid command"}}']
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)
            (path / "pending.png").write_bytes(b"frame")
            monitor = lineage_run.Monitor(stream, path)
            monitor.screen()
            self.assertEqual((path / "boot.png").read_bytes(), b"frame")
        self.assertEqual(json.loads(stream.write.call_args.args[0]),
                         {"execute": "screendump", "arguments": {"filename": "pending.png", "format": "png"}})
        with self.assertRaises(RuntimeError):
            monitor.screen()

    @patch("lineage_run.time.sleep")
    def test_guest_setup_input_bounds(self, sleep):
        stream = Mock()
        stream.readline.side_effect = [b'{"QMP":{}}'] + [b'{"return":{}}'] * 4
        monitor = lineage_run.Monitor(stream, Path("."))
        for bad in ["quit", "0 -1", "1280 0", "16 720", "10 0 0", "1 1 4 720", "125 1; quit"]:
            with self.assertRaises(ValueError):
                monitor.navigate(bad)
        monitor.navigate("0 719")
        events = [json.loads(c.args[0])["arguments"]["events"] for c in stream.write.call_args_list[1:]]
        self.assertEqual([axis["data"]["value"] for axis in events[0]], [0, 32767])
        self.assertEqual([e[0]["data"]["down"] for e in events[1:]], [True, False])

    def test_guest_identity(self):
        for fields in [("", "virtio_arm64only"), ("lineage", "pixel"), ("lineage", "virtio_arm64only", "x86_64")]:
            with patch("lineage_run.shell", side_effect=fields), self.assertRaises(RuntimeError):
                lineage_run.verify_device()
        with patch("lineage_run.shell", side_effect=["lineage", "virtio_arm64only", "arm64-v8a"]):
            self.assertEqual(lineage_run.verify_device(), "lineage")

    def test_require_self_contained_disks(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "vdb.qcow2"
            for ver, ref, length, flags in [(3, 0, 0, 0), (3, 100, 1, 0), (3, 0, 0, 4), (0, 0, 0, 0)]:
                data = bytearray(104)
                struct.pack_into(">4sIQI", data, 0, b"QFI\xfb", ver, ref, length)
                struct.pack_into(">Q", data, 72, flags)
                path.write_bytes(data)
                if ver == 3 and not (ref or length or flags):
                    self.assertEqual(lineage_run.disk_format(path), "qcow2")
                else:
                    with self.assertRaises(ValueError):
                        lineage_run.disk_format(path)

    def test_sdk_variant_paths(self):
        self.assertEqual(Path(image_path("digitalis17")),ROOT/".local/digitalis/image")
        self.assertEqual(image_abi("digitalis17"),"x86_64")
        self.assertNotIn(image_path("digitalis17"),PACKAGES)
        self.assertEqual(Path(image_path("teto17")),ROOT/".local/teto/image")
        self.assertNotIn(image_path("teto17"),PACKAGES)
        packages = [PACKAGES[image_path(key)] for key in IMAGES if key not in guest.LOCAL_IMAGES]
        self.assertEqual(len(set(p[0] for p in packages)), len(packages))
        self.assertNotEqual(image_path("34"), image_path("play34"))
        self.assertNotEqual(image_path("34"), image_path("arm34"))
        self.assertEqual(image_abi("arm34"), "arm64-v8a")

    def test_phone_apk_paths(self):
        prefix = f"package:/data/app/~~random_hash==/{PACKAGE}-random-id==/"
        listing = "\n".join(prefix + item for item in PIXEL_FILES)
        self.assertEqual(set(parse_paths(listing)), set(PIXEL_FILES))
        for bad in [listing.replace(PACKAGE, PACKAGE + "alt"),
                    listing.replace("base.apk", "../base.apk"), listing + "\n" + prefix + "base.apk",
                    listing.replace("split_config.xxhdpi.apk", "split_config.xhdpi.apk")]:
            with self.assertRaises(ValueError):
                parse_paths(bad)

    def test_phone_split_hashes(self):
        results = ROOT / "results"
        if not (results / "package-pixel.json").exists():
            self.skipTest("No phone comparison")
        phone = json.loads((results / "pixel-hashes.json").read_text())
        package = json.loads((results / "package-pixel.json").read_text())
        self.assertEqual(set(phone), set(PIXEL_FILES))
        self.assertEqual(phone, {k: v["sha256"] for k, v in package["files"].items()})

    def test_pixel_timings(self):
        reports = list((ROOT / "results").glob("pixel-frames-*.json"))
        if not reports:
            self.skipTest("No Pixel traces available")
        for path in reports:
            data = json.loads(path.read_text())
            with path.with_suffix(".csv").open(newline="", encoding="utf-8") as file:
                rows = list(csv.DictReader(file))
            for name, metrics in data["layers"].items():
                self.assertIn(PACKAGE, name)
                stamps = [int(row["actual_present_ns"]) for row in rows if row["layer"] == name]
                self.assertEqual(stamps, sorted(set(stamps)))
                self.assertEqual(summary(stamps), {k: v for k, v in metrics.items() if k != "poll_gaps"})

    def test_private_live_vm(self):
        cmd = bliss_run.command()
        other = bliss_run.command(release="bliss16")
        for flag in ("-kernel", "-initrd", "-cdrom"):
            self.assertEqual(other[other.index(flag) + 1].parent, bliss_run.BASE / "v16")
        self.assertEqual(other[other.index("-accel") + 1], "whpx")
        self.assertEqual(other[other.index("-netdev") + 1], cmd[cmd.index("-netdev") + 1])
        with self.assertRaises(ValueError):
            with bliss_run.boot("another", None):
                self.fail("Unrecognized ISO")
        self.assertEqual(cmd[cmd.index("-netdev")+1],
                         "user,id=lan,restrict=on,ipv6=off,hostfwd=tcp:127.0.0.1:5609-:5555")
        for flag in ("-drive", "-blockdev", "-hda", "-virtfs", "-fsdev", "-vnc"):
            self.assertNotIn(flag, cmd)
        with self.assertRaises(RuntimeError):
            with guest.private_endpoint(bliss_run.SERVER, bliss_run.SERIAL):
                self.assertEqual(guest.environment()["ANDROID_ADB_SERVER_PORT"], "5051")
                raise RuntimeError("simulate boot error")
        self.assertEqual(guest.environment()["ANDROID_ADB_SERVER_PORT"], "5049")

    def test_arm_fault_signal(self):
        stamp = "12-16 21:00:00.001 "
        rows = ["101 101 I ArmFault: case=2 abi=arm64-v8a",
                "101 101 F libc    : Fatal signal 5 (SIGTRAP), code -6 (SI_TKILL)",
                "102 102 I ArmFault: case=2 abi=arm64-v8a",
                "103 103 F libc    : Fatal signal 11 (SIGSEGV), code 1 (SEGV_MAPERR)",
                "102 102 E berberis: Undefined instruction 0xd4200020 at 0x1234"]
        log = "\n".join(stamp + row for row in rows)
        with self.assertRaises(ValueError):
            parse_case(log, 1)
        with self.assertRaises(ValueError):
            parse_case(log, 2)
        case = parse_case(log + "\n" + stamp + "102 102 F libc: Fatal signal 4 (SIGILL), code -1", 2)
        self.assertEqual(case["fatal_signal"], "SIGILL")
        self.assertEqual(case["signal_code"], -1)
        self.assertEqual(case["diagnostic_opcode"], "0xd4200020")

    def test_live_without_events_buffer(self):
        rows = [
            f"12-17 01:02:03.100  961  990 I ActivityManager: Start proc 100:{PACKAGE}/u0a301 for top",
            "12-17 01:02:03.111  100  100 I ndk_translation: Initialized NDK translation (armv7l), version 0.2.3",
            "12-17 01:02:04.500  100  115 E AndroidRuntime: FATAL EXCEPTION: Thread-2",
            "12-17 01:02:04.501  101  116 E AndroidRuntime: tlb.O: opaque",
            "12-17 01:02:04.502  100  115 E AndroidRuntime: tlb.O: opaque",
        ]
        result = diagnosis("\n".join(rows), "")
        self.assertEqual([x["ms"] for x in result["events"]], [0, 11, 1400, 1402])
        self.assertNotIn("opaque", repr(result))
        rows.insert(0, f"12-17 01:02:03.090  961  990 I am_proc_start: [0,100,10301,{PACKAGE},top]")
        self.assertEqual([x["ms"] for x in diagnosis("\n".join(rows), "")["events"]], [0, 21, 1410])

    def test_native_crash_before_restart(self):
        rows = [
            f"12-16 13:15:00.100  961  990 I am_proc_start: [0,3100,10257,{PACKAGE},pre-top]",
            "12-16 13:15:00.110  3100  3100 D houdini : [3100] Initialize library(version: 12.0_z RELEASE)... successfully.",
            "12-16 13:15:00.111  3101  3101 F libc : Fatal signal 6 (SIGABRT)",
            "12-16 13:15:00.550  3100  3100 F libc : Fatal signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x123",
            f"12-16 13:15:00.568  961  990 I am_proc_start: [0,3110,10257,{PACKAGE},top]",
        ]
        history = (f"ApplicationExitInfo #0:\npid=3100\nprocess={PACKAGE}\n"
                   "reason=2 (SIGNALED)\nsubreason=3 (TOO MANY EMPTY PROCS)\nstatus=11\n")
        result = diagnosis("\n".join(rows), history)
        self.assertEqual([x["ms"] for x in result["events"]], [0, 10, 450, 0])
        self.assertEqual(result["events"][2]["event"], "Fatal signal SIGSEGV SEGV_MAPERR")
        self.assertTrue(result["last_exit"].endswith("status=11"))
        self.assertNotIn("0x123", repr(result))

    def test_signal_reports_against_logs(self):
        reports = list((ROOT / "results").glob("armfault-*.json"))
        if not reports or not (ROOT / ".local/logs").exists():
            self.skipTest("No ARM64 signal reports or local logs")
        for path in reports:
            with self.subTest(path=path.name):
                originals = sorted((ROOT / ".local/logs").glob(path.stem + "-*/report.json"))
                if not originals:
                    self.skipTest("Original logs not available")
                report = json.loads(path.read_text())
                original = originals[-1].parent
                for mode, case in enumerate(report["cases"], 1):
                    raw = (original / f"case-{mode}.txt").read_text(encoding="utf-8")
                    self.assertEqual(parse_case(raw, mode), case)

    def test_intervals(self):
        data = """8333333
        0 0 0
        11 10000000 2
        12 20000000 3
        13 20000000 4
        14 9223372036854775807 5
        15 30000000 6"""
        self.assertEqual(summary(present_times(data))["fps"], 100)
        self.assertEqual(summary(present_times(data))["p99_ms"], 10)
        self.assertIsNone(summary(present_times("8333333\n0 0 0\n")))
        self.assertIsNone(summary([123, 123]))

    def test_android_16_layer_name(self):
        n = "dev.local.armprobe/android.app.NativeActivity#117"
        self.assertEqual(layer_name("RequestedLayerState{" + n + " parentId=116}"), n)
        self.assertEqual(layer_name(n), n)

    def test_percentiles(self):
        self.assertEqual(quantiles(range(1, 101)), {"p50_ms": 50, "p90_ms": 90, "p95_ms": 95, "p99_ms": 99})
        self.assertEqual(quantiles([]), {})

    def test_process_matching(self):
        rows = [
            f"12-31 23:59:59.600  566  599 I am_proc_start: [0,110,10192,{PACKAGE},next]",
            "12-31 23:59:59.900  111  599 E AndroidRuntime: FATAL EXCEPTION: unrelated",
            "01-01 00:00:00.001  110  110 E berberis: Undefined instruction 0xd4200020 at 0x1234",
            f"01-01 00:00:00.800  566  599 I am_crash: [110,0,{PACKAGE},1234,tlb.O,opaque]",
        ]
        history = f"ApplicationExitInfo #0:\npid=1100 realUid=1\nprocess={PACKAGE} reason=4"
        result = diagnosis("\n".join(rows), history)
        self.assertIsNone(result["last_exit"])
        self.assertEqual([x["ms"] for x in result["events"]], [0, 401, 1200])
        self.assertEqual(result["events"][-1]["event"], "am_crash: tlb.O")
        self.assertNotIn("opaque", repr(result))
        self.assertNotIn("0x1234", repr(result))

    def test_measured_series(self):
        path = ROOT / "results"
        if not (path / "nvenc.json").exists():
            self.skipTest("NVENC measurements not present")
        for r in json.loads((path / "nvenc.json").read_text()):
            with (path / f"{r['codec']}-{r['width']}.csv").open(newline="") as f:
                data = list(csv.DictReader(f))
            times = [float(t["ms"]) for t in data]
            self.assertEqual(len(times), r["frames"])
            self.assertTrue(all(int(t["bytes"]) > 0 for t in data))
            for label, value in quantiles(times).items():
                self.assertEqual(r[label], value)
            self.assertEqual(r["over_8_33_ms"], sum(x > 1000 / 120 for x in times))

    def test_control_series(self):
        reports = list((ROOT / "results").glob("control-*.json"))
        if not reports:
            self.skipTest("No ARM64 test runs")
        for path in reports:
            report = json.loads(path.read_text())
            with path.with_suffix(".csv").open(newline="") as stream:
                data = list(csv.DictReader(stream))
            for layer, metrics in report["latency"].items():
                ts = [int(f["actual_present_ns"]) for f in data if f["layer"] == layer]
                self.assertEqual(ts, sorted(set(ts)))
                self.assertGreater(len(ts), 1)
                self.assertEqual(metrics, {**summary(ts), "poll_gaps": 0})

    def test_graphics_probe_failures(self):
        failures = list((ROOT / "results").glob("failed-control-*.json"))
        if not failures:
            self.skipTest("No recorded graphics failures")
        for path in failures:
            report = json.loads(path.read_text())
            self.assertEqual(report["result"], "no_native_frames")
            self.assertNotIn("latency", report)
            self.assertFalse(any("swapCount=" in row for row in report["log"]))
            key = path.stem.removeprefix("failed-")
            logs = list((ROOT / ".local/logs").glob(key + "-*/logcat.txt"))
            if logs:
                self.assertTrue(any(native_messages(p.read_text(encoding="utf-8")) == report["log"] for p in logs))

    def test_split_variants(self):
        variants = [ROOT / "results" / name for name in ("package.json", "package-armeabi-v7a.json")]
        if not all(p.is_file() for p in variants):
            self.skipTest("Only one ABI has been checked")
        a, b = [json.loads(p.read_text()) for p in variants]
        for key in ("apkm_sha256", "signer_sha256", "manifest"):
            self.assertEqual(a[key], b[key])
        a["files"].pop("split_config.arm64_v8a.apk")
        b["files"].pop("split_config.armeabi_v7a.apk")
        self.assertEqual(a["files"], b["files"])
        self.assertEqual(len(a["files"]), 5)

    def test_reports_match_logcat(self):
        reports = list((ROOT / "results").glob("android-*.json"))
        if not reports or not (ROOT / ".local/logs").exists():
            self.skipTest("No local compatibility logs")
        check = ROOT / "results/check-cmd.json"
        if check.exists():
            reports.append(check)
        for path in reports:
            with self.subTest(path=path.name):
                report = json.loads(path.read_text(encoding="utf-8"))
                key = path.stem.removesuffix("-first")
                if key == "check-cmd":
                    key = "android-34-host-vk"
                folders = sorted((ROOT / ".local/logs").glob(key + "-*"))
                # Identify the original observations even after additional local runs.
                for folder in folders:
                    old = folder / "report.json"
                    if not old.exists():
                        continue
                    prior = json.loads(old.read_text(encoding="utf-8"))
                    if [r["samples"] for r in prior["runs"]] == [r["samples"] for r in report["runs"]]:
                        break
                else:
                    self.skipTest("Corresponding local logs no longer retained")
                for i, run in enumerate(report["runs"], 1):
                    d = folder / str(i)
                    result = diagnosis((d / "logcat.txt").read_text(encoding="utf-8"),
                                       (d / "exit.txt").read_text(encoding="utf-8"))
                    self.assertEqual(run["events"], result["events"])
                    self.assertEqual(run["last_exit"], result["last_exit"])


if __name__ == "__main__":
    unittest.main()
