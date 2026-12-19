import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import guest
from stream import desktop, virgl
from stream.runtime import Settings


class VirglSettingsTests(unittest.TestCase):
    def test_requires_whpx_240(self):
        for target in ("whpx", "whpxscope"):
            Settings(target=target, width=2244, panel_hz=240, virgl_poll=True).mode()
        for target, hz, value in (("whpx", 120, True), ("armwide", 75, True),
                                  ("whpx", 240, "false"), ("whpx", 240, 1)):
            with self.assertRaises(ValueError):
                Settings(target=target, width=2244, panel_hz=hz, virgl_poll=value).mode()

    def test_optional_on_upgrade(self):
        with tempfile.TemporaryDirectory() as work, patch.object(desktop, "SETTINGS", Path(work)/"test.json"):
            s = Settings(target="whpx", width=2244, panel_hz=240, fps=180,
                         performance_cores=True, virgl_poll=True)
            desktop.save_settings(s)
            self.assertEqual(s, desktop.restore())
            data = json.loads(desktop.SETTINGS.read_text())
            data.pop("virgl_poll")
            desktop.SETTINGS.write_text(json.dumps(data))
            s.virgl_poll = False
            self.assertEqual(s, desktop.restore())

    def test_only_while_active(self):
        self.assertFalse(virgl.requested(None, True))
        link = SimpleNamespace(active=True, details=False, game={"sf_period_hz": 239.97})
        self.assertFalse(virgl.requested(link, False))
        self.assertTrue(virgl.requested(link, True))
        link.details = True
        self.assertTrue(virgl.requested(link, False))
        for state in ({"sf_period_hz": 75}, {}, {"game_fps": 240}):
            link.game = state
            self.assertFalse(virgl.requested(link, False))
        link.active = False
        self.assertFalse(virgl.requested(link, True))


class VirglWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name)
        self.enterContext(patch.object(virgl, "LOCAL", path))
        (path/"stream").mkdir()
        self.binary = path/"stream/virgl_poll"
        self.binary.write_bytes(b"test")
        self.link = SimpleNamespace(active=True, details=True, game={"sf_period_hz": 240}, epoch=1, interval=1)
        self.host = SimpleNamespace(link=self.link, logdir=path, mode=SimpleNamespace(scope=False), stop=Mock())
        self.enterContext(guest.private_endpoint(*guest.WHPX_ENDPOINT))
        self.adb = self.enterContext(patch.object(guest, "adb"))
        self.shell = self.enterContext(patch.object(guest, "shell", return_value=virgl.hashlib.sha256(b"test").hexdigest()))
        self.spawn = self.enterContext(patch.object(virgl.asyncio, "create_subprocess_exec", new_callable=AsyncMock))
        self.child = self.spawn.return_value = Mock(returncode=None)
        self.child.stdout.readline = AsyncMock(return_value=b"READY\n")
        self.child.stdin.drain = AsyncMock()
        self.child.communicate = AsyncMock()

    async def test_stops_on_disconnect_and_recovers(self):
        self.host.stop.is_set.side_effect = [False,False,False,True]

        async def change(_):
            if self.host.link:
                self.host.link = None
            else:
                self.link.epoch = 2
                self.host.link = self.link

        with patch.object(virgl.asyncio, "sleep", side_effect=change):
            await virgl.supervise(self.host)
        self.assertEqual([x.args[0] for x in self.child.stdin.write.call_args_list], [b"1",b"0",b"1"])
        self.child.stdin.close.assert_called_once()
        self.child.communicate.assert_awaited_once()
        self.assertEqual(self.shell.call_args.args[0], "rm -f "+self.adb.call_args.args[2])

    async def test_mismatch_and_unavailable_helper_do_not_stop_stream(self):
        self.shell.return_value = "bad_digest"
        with patch("builtins.print"):
            await virgl.supervise(self.host)
            self.spawn.assert_not_awaited()
            self.binary.unlink()
            await virgl.supervise(self.host)
        self.adb.assert_called_once()
        self.spawn.assert_not_awaited()
        self.assertEqual(self.shell.call_count, 2)

    async def test_failed_launch_closes_child(self):
        self.child.stdout.readline.return_value = b""
        with patch("builtins.print"):
            await virgl.supervise(self.host)
        self.child.stdin.write.assert_not_called()
        self.child.stdin.close.assert_called_once()
        self.child.communicate.assert_awaited_once()

    async def test_no_other_device_or_unbounded_poll_rate(self):
        with guest.private_endpoint(*guest.TCG_ENDPOINT), self.assertRaises(ValueError):
            await virgl.supervise(self.host)
        for rate in (0, 5, -1):
            with self.assertRaises(ValueError):
                await virgl.supervise(self.host, rate)
        self.adb.assert_not_called()
