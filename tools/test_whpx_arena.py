import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import prepare_whpx_arena as arena
import prepare_whpx_fast as fast
import virtio_x64 as vm
from stream.runtime import whpx_profile


class Arena(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base=Path(temp.name).resolve()
        target=base/"arena-v1"
        for name,value in dict(ARENA=target,FAST=base/"fast-v1",ACTIVE=base/"fast-v1/active.json",
                               READY=base/"installed.json").items():
            active=patch.object(vm,name,value)
            active.start()
            self.addCleanup(active.stop)
        self.ready=target/"ready.json"
        self.active=target/"active.json"
        vm.READY.write_text('{"image":1}')
        for location in (vm.FAST,target):
            folder=location/"play"
            folder.mkdir(parents=True)
            for name in arena.FILES:
                (folder/name).write_bytes(location.name.encode())
        vm.ACTIVE.write_text('{"version":1,"base":{"image":1}}')

    def complete(self):
        self.ready.write_text('{"profile":"arena","version":1,"base":{"image":1}}')

    def test_isolated_staging(self):
        self.assertEqual(vm.disk_set("play"),vm.FAST/"play")
        self.assertEqual(vm.disk_set("play","arena"),vm.ARENA/"play")
        self.assertRaises(ValueError,vm.disk_set,"temporary","arena")
        self.assertRaises(ValueError,vm.command,1,profile="play",stage="arena",gpu="sdl",gate=Mock(args=["-object"]))
        self.complete()
        self.assertRaises(ValueError,vm.disk_set,"play","arena")
        self.assertRaises(ValueError,arena.patch,vm.ARENA/"play/vda-cvt.qcow2")

    def test_only_saved_game_switches(self):
        self.complete()
        self.assertEqual(whpx_profile("whpx",True),"fast-v1")
        arena.select(True)
        self.assertEqual(whpx_profile("whpx",True),"arena-v1")
        self.assertEqual(whpx_profile("whpx",False),"temporary")
        self.assertIsNone(whpx_profile("armwide",True))
        self.assertEqual(vm.disk_set("play"),vm.ARENA/"play")
        self.assertEqual(vm.disk_set("temporary"),vm.FAST/"temporary")
        self.assertRaises(RuntimeError,fast.select,False)
        self.assertRaises(ValueError,arena.select,True)
        arena.select(False)
        self.assertEqual(vm.disk_set("play"),vm.FAST/"play")
        for location in (vm.ARENA,vm.FAST):
            self.assertEqual((location/"play/vdb.qcow2").read_bytes(),location.name.encode())

    def test_home_refresh_requires_selected_arena(self):
        self.complete()
        with patch.object(vm,"launch") as launch:
            with self.assertRaises(RuntimeError):
                arena.update_home()
            launch.assert_not_called()

    def test_reject_stale_or_partial_profile(self):
        self.complete()
        self.ready.rename(self.active)
        self.active.write_text('{"profile":"arena","version":1,"base":{}}')
        self.assertRaises(ValueError,vm.disk_set,"play")
        self.active.rename(self.ready)
        self.complete()
        (vm.ARENA/"play/efi.qcow2").rename(vm.ARENA/"efi.copy")
        self.assertRaises(FileNotFoundError,arena.select,True)
        self.assertTrue(self.ready.exists())

    def test_refuse_source_edits_and_rebuild(self):
        self.assertRaises(ValueError,arena.patch,vm.FAST/"play/vda-cvt.qcow2")
        self.assertRaises(ValueError,arena.clone)
        self.assertRaises(ValueError,arena.boot_policy,bytes(4096))

    def test_rc_line_boundaries_and_original_instructions(self):
        trigger=b"on property:sys.boot_completed=1\n"
        before=b"/trailing\n"+trigger+b"    bootchart stop\n"
        tail=b"    # incomplete"
        src=before+b"#".ljust(4095-len(before)-len(tail))+b"\n"+tail
        with patch.object(arena,"INIT_HASH",hashlib.sha256(src).hexdigest()):
            out=arena.boot_policy(src)
        self.assertEqual(len(out),4096)
        self.assertTrue(out.startswith(b"/trailing\n"))
        self.assertTrue(out.endswith(b"    bootchart stop\n"+tail))
        self.assertEqual(out.count(trigger),1)
        self.assertNotIn(b"/system-background/",out)
        for k,v in arena.POLICY.items():
            self.assertIn(f"    write {k} {v}\n".encode(),out)

    def test_required_services_kept(self):
        for name in (arena.GAME,"com.android.webview","com.android.inputmethod.latin",
                     "com.android.networkstack","com.android.systemui","com.android.permissioncontroller"):
            self.assertNotIn(name,arena.DISABLED)
        self.assertFalse(set(arena.DISABLED).intersection(fast.DISABLED))
        self.assertEqual(len(set(arena.DISABLED)),len(arena.DISABLED))
