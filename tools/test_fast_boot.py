import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import boot_timing
import mode_probe
import prepare_whpx_fast as build
import virtio_x64 as vm
from stream import lineage
from stream.netgate import Gate


class FastBoot(unittest.TestCase):
    def test_only_android_validation_waits_for_explicit_network_enable(self):
        def dns(host):
            name=b"".join(bytes([len(part)])+part for part in host.split(b"."))
            return (bytes(12)+b"\x08\x00\x45"+bytes(8)+bytes([17,0,0,10,0,2,15,10,0,2,3])
                    +b"\xaa\xbb\x00\x35"+bytes(4)+bytes(5)+b"\x01"+bytes(6)+name+b"\x00\x00\x01\x00\x01")
        probe=dns(b"connectivitycheck.gstatic.com")
        outside=Mock()
        gate=Gate(Path("."),full_internet=True,defer_validation=True)
        for label in (b"example.org",b"game.brawlstarsgame.com",b"www.google.com.example.org"):
            gate.forward(outside,b"size",dns(label),0)
        self.assertFalse(gate.pending)
        gate.forward(outside,b"size",probe,1)
        outside.sendall.assert_not_called()
        with self.assertRaises(RuntimeError):
            gate.enable()
        gate.counts.update({"adb":1,"dhcp":1})
        with patch("socket.getaddrinfo",return_value=[]):
            gate.enable()
        gate.forward(outside,b"size",bytes(14),2)
        outside.sendall.assert_called_once_with(b"size"+probe)
        self.assertFalse(gate.pending)
        self.assertEqual(gate.counts["dns-android-check"],1)

    def test_validation_queue_bound_and_expiry(self):
        for defer in (False,True):
            outside=Mock()
            gate=Gate(Path("."),defer_validation=defer)
            with patch("stream.netgate.classify",side_effect=lambda f,on,*a,**kw:
                       "dns-android-check" if on and f else "deny-offline"):
                for i in range(6):
                    gate.forward(outside,b"size",b"probe",0)
                self.assertEqual(len(gate.pending),4 if defer else 0)
                gate.switch.set()
                gate.forward(outside,b"size",b"",4)
                self.assertFalse(gate.pending)
                outside.sendall.assert_not_called()

    def test_console_keeps_timing_and_initrd(self):
        if not vm.IMAGE.is_file():
            self.skipTest("Private WHPX image not installed")
        for name in (*mode_probe.OPTIONS,None):
            fast=mode_probe.sector(name,fast=True)
            self.assertEqual(len(fast),512)
            self.assertIn(b" fbcon=map:9\n",fast)
            self.assertIn(b"$kernel_cmdline_dynamic $@",fast)
            self.assertIn(b"eval initrd",fast)
            if name:
                self.assertIn(mode_probe.OPTIONS[name].encode(),fast)
                self.assertNotIn(b"fbcon=",mode_probe.sector(name))
            else:
                self.assertNotIn(b"video=",fast)

    def test_parallel_integrity_covers_order_and_tail(self):
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"test.img"
            path.write_bytes(b"0123456789")
            expected=hashlib.sha256(b"".join(hashlib.sha256(s).digest()
                                    for s in (b"0123",b"4567",b"89"))).hexdigest()
            self.assertEqual(vm.block_digest(path,4),expected)
            for other in (b"4567012389", b"012345678", b"0123456780"):
                path.write_bytes(other)
                self.assertNotEqual(vm.block_digest(path,4),expected)
            with self.assertRaises(ValueError):
                vm.verify_image(path,vm.IMAGE_SHA256)

    def test_offline_patches_preserve_file_lengths(self):
        if not vm.IMAGE.is_file():
            self.skipTest("Private WHPX image not installed")
        with vm.IMAGE.open("rb") as stream:
            for offset,digest,transform in build.BLOCKS:
                stream.seek(offset)
                data=stream.read(4096)
                result=build.edit_block(data,digest,transform)
                self.assertEqual(len(result),4096)
                self.assertEqual(data.find(b"\0"),result.find(b"\0"))
                self.assertNotEqual(result,data)
                with self.assertRaises(ValueError):
                    build.edit_block(result,digest,transform)
                if transform==build.early_egl:
                    self.assertIn(b"on early-boot && property:ro.vendor.graphics=mesa\n",result)
                    self.assertIn(b"setprop ro.hardware.egl mesa",result)
                if transform==build.early_allocator:
                    self.assertIn(b"/vendor/bin/virtgpu_detect",result)
                    self.assertIn(b"on early-boot && property:ro.hardware.vulkan=*",result)
                if transform==build.no_animation:
                    self.assertIn(b"debug.sf.nobootanimation=1",result)
                    self.assertIn(b"ro.dalvik.vm.native.bridge=libberberis_arm64.so",result)
        with self.assertRaises(ValueError):
            build.patch_system(vm.SAVED/"vda.qcow2")

    def test_serial_is_only_a_hint(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"serial.txt"
            self.assertFalse(vm.boot_signal(path.parent))
            path.write_bytes(b"parsing sys.boot_completed=1\n")
            self.assertFalse(vm.boot_signal(path.parent))
            path.write_bytes(b" " * 250000 + b"init: processing action (sys.boot_completed=1) from (/system/...")
            self.assertTrue(vm.boot_signal(path.parent))
            with patch.object(vm,"adb",return_value="device"), \
                    patch.object(vm,"shell",side_effect=["1","wrong device"]):
                with self.assertRaisesRegex(RuntimeError,"Unexpected OS"):
                    vm.ready(Mock(poll=lambda:None),None,path.parent,setup=False,stock=False,prepared=True)

    def test_guest_guards(self):
        values=["virtio_x86_64","x86_64,arm64-v8a","libberberis_arm64.so","CP2A.260605.016","Enforcing"]
        vm.check_guest("\r\n".join(values),False)
        stock="\n".join([values[0],"x86_64","",*values[3:]])
        vm.check_guest(stock,True)
        with self.assertRaises(RuntimeError):
            vm.check_guest(stock,False)
        for i in range(len(values)):
            with self.assertRaises(RuntimeError):
                vm.check_guest("\n".join(values[:i]+["bad"]+values[i+1:]),False)

    def test_selection_and_staging_do_not_fall_back_to_play(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.object(vm,"FAST",root),patch.object(vm,"ACTIVE",root/"active.json"), \
                    patch.object(vm,"ARENA",root/"arena"),patch.object(vm,"READY",root/"base.json"):
                vm.READY.write_text('{"host":1}')
                self.assertIsNone(vm.disk_set("play"))
                self.assertEqual(vm.disk_set("temporary","temporary"),root/"temporary")
                with self.assertRaises(ValueError):
                    vm.disk_set("temporary","play")
                with self.assertRaises(ValueError):
                    vm.command(1,profile="play",stage="play",gpu="sdl",gate=Mock(args=["-object"]))
                vm.ACTIVE.write_text('{"version":1,"base":{"host":1}}')
                with self.assertRaises(FileNotFoundError):
                    vm.disk_set("play")
                (root/"play").mkdir()
                (root/"play/vda-cvt.qcow2").touch()
                self.assertEqual(vm.disk_set("play"),root/"play")
                self.assertEqual(vm.disk_set("temporary"),root/"temporary")
                with self.assertRaises(ValueError):
                    vm.disk_set("play","play")
                vm.ACTIVE.write_text("{}")
                with self.assertRaises(ValueError):
                    vm.disk_set("play")

    def test_snapshot_and_data_separation(self):
        def fake_overlay(folder,name,parent,fmt,create):
            return folder/(name+".qcow2")
        with patch.object(vm,"verify"),patch.object(vm,"disk_format",return_value="qcow2"), \
                patch.object(vm,"overlay",side_effect=fake_overlay):
            for profile in ("play","temporary"):
                root=vm.FAST/profile
                cfg=vm.drive("vdb",profile=profile,setup=False,stock=False,selected=root)
                self.assertIn(str(root/"vdb.qcow2"),cfg)
                self.assertEqual("snapshot=on" in cfg,profile=="temporary")
                self.assertNotIn(str(vm.SAVED),cfg)

    def test_activation_and_rollback_preserve_both_profiles(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work).resolve()
            with patch.object(vm,"FAST",root),patch.object(vm,"ACTIVE",root/"active.json"), \
                    patch.object(vm,"ARENA",root/"arena"),patch.object(vm,"READY",root/"installed.json"):
                vm.READY.write_text("{}")
                (root/"ready.json").write_text('{"version":1,"base":{}}')
                with self.assertRaises(ValueError):
                    build.select(True)
                self.assertIsNone(vm.disk_set("play"))
                for name in build.PROFILES:
                    (root/name).mkdir()
                    for disk in build.SOURCES:
                        (root/name/disk).write_bytes(name.encode())
                with self.assertRaises(ValueError):
                    build.select(True)
                (root/"play/vda-cvt.qcow2").touch()
                build.select(True)
                self.assertEqual(vm.disk_set("play"),root/"play")
                build.select(False)
                self.assertIsNone(vm.disk_set("play"))
                self.assertEqual((root/"play/vdb.qcow2").read_bytes(),b"play")
                self.assertEqual((root/"temporary/vdb.qcow2").read_bytes(),b"temporary")

    def test_transient_crop_and_stop(self):
        valid="mCurrentLayerStackRect=Rect(0, 0 - 2244, 1008)\nmCurrentDisplayRect=Rect(2, 0 - 2246, 1008)"
        size="Physical size: 2248x1008\nOverride size: 2244x1008"
        with patch("time.sleep"),patch.object(lineage.guest,"shell",side_effect=[
                size,"old crop",size,valid,"renderFrameRate 239.96883"]):
            self.assertAlmostEqual(lineage.wait_display(vm.PADDED,True,240,True,None),239.96883)
        stop=threading.Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            lineage.wait_display(vm.PADDED,True,240,True,stop)

    def test_first_host_event_only(self):
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"startup.json"
            with patch("boot_timing.time.perf_counter",side_effect=[11,12,13]):
                with boot_timing.record(path.parent,10):
                    boot_timing.mark("event")
                    boot_timing.mark("event")
            boot_timing.mark("outside")
            self.assertEqual(json.loads(path.read_text())["host_seconds"],{"session":1,"event":2})

    def test_menu_estimate_requires_one_continuous_connection(self):
        menu=dict(game_fps=59.9,sf_period_hz=74.99,nonzero_pcm=47)
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"startup.json"
            with patch("boot_timing.time.perf_counter",side_effect=[0,*range(1,11),15,16,17,18,19]):
                with boot_timing.record(path.parent,0):
                    link=boot_timing.MenuEstimate()
                    for _ in range(4):
                        link.observe(menu)
                    link.observe({**menu,"nonzero_pcm":0})
                    for _ in range(4):
                        link.observe(menu)
                    link=boot_timing.MenuEstimate()
                    link.observe(menu)
                    for _ in range(4):
                        link.observe(menu)
                    self.assertNotIn("menu_estimate",path.read_text())
                    link.observe(menu)
            self.assertEqual(json.loads(path.read_text())["host_seconds"],
                             {"session":0,"menu_estimate":15,"menu_five_samples":19})
