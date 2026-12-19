import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from stream import desktop
from stream.affinity import pin_whpx
from stream.metrics import GameFrames
from stream.phone_report import frame_timings, stall_windows
from stream.replay_report import compare
from stream.runtime import Settings


class WhpxSchedulingTests(unittest.TestCase):
    def test_require_physical_and_logical_capacity(self):
        child=Mock()
        with patch("stream.affinity.pin",return_value="0x3fff") as pin:
            self.assertEqual(pin_whpx(child,8),"0x3fff")
            pin.assert_called_once_with(child,7,logical=10)
            pin_whpx(child,4)
            pin.assert_called_with(child,4,logical=6)

    def test_homogeneous_or_restricted_cpu_keeps_default(self):
        for error in (OSError(),ValueError(),AttributeError()):
            with patch("stream.affinity.pin",side_effect=error), patch("builtins.print"):
                self.assertIsNone(pin_whpx(Mock(),8))

    def test_roundtrip_leaves_network_off(self):
        with tempfile.TemporaryDirectory() as work, patch.object(desktop,"SETTINGS",Path(work)/"prefs.json"):
            cfg=Settings(target="whpx",width=2244,fps=180,cores=8,panel_hz=240,performance_cores=True,
                         online=True,full_internet=True,saved=True)
            cfg.mode()
            desktop.save_settings(cfg)
            restored=desktop.restore()
            self.assertTrue(restored.performance_cores and restored.saved)
            self.assertFalse(restored.online or restored.full_internet)
            data=json.loads(desktop.SETTINGS.read_text())
            del data["performance_cores"]
            desktop.SETTINGS.write_text(json.dumps(data))
            restored=desktop.restore()
            self.assertFalse(restored.performance_cores)
            self.assertEqual(restored.target,"whpx")

    def test_unsupported_targets_and_strings(self):
        for target,flag in (("scope",True),("armwide",True),("whpx","true")):
            with self.assertRaises(ValueError):
                Settings(target=target,performance_cores=flag).mode()


class PairedReplayTests(unittest.TestCase):
    def test_pair_by_index_and_exclude_time_between_segments(self):
        with tempfile.TemporaryDirectory() as work:
            folders=[Path(work)/name for name in ("left","right")]
            for folder,order in zip(folders,("ab","ba")):
                folder.mkdir()
                for i,mode in enumerate(order,1):
                    start=i*10**10
                    delta=10**7 if mode=="a" else 8*10**6
                    probe=dict(index=i,mode=mode,mask="0xff" if mode=="a" else "0xf",
                               first=i,last=i,gap=0,frames={start:[],start+delta:[]})
                    (folder/f"{i}.json").write_text(json.dumps(probe))
            result=compare(*folders,1,2)
            self.assertEqual(result["totals"]["b"]["fps"],125)
            self.assertEqual(result["totals"]["a"]["seconds"],.02)
            self.assertEqual(result["b_wins"]["p99"],2)
            with self.assertRaises(ValueError):
                compare(*folders,1,3)
            with self.assertRaises(ValueError):
                compare(folders[0],folders[0],1,2)
            probe["gap"]=1
            (folders[1]/"2.json").write_text(json.dumps(probe))
            with self.assertRaises(ValueError):
                compare(*folders,1,2)


class DeliveryTests(unittest.TestCase):
    def test_receive_pauses_follow_phone_clock_and_stop_at_missing_frames(self):
        def row(seq,gap):
            return [seq,5000,700,25,5000,12300,gap,1200,9000,5000,-1]
        selected=[dict(epoch=3,seq=i*3,encoded=3,interval=i) for i in (1,2)]
        raw=dict(epoch=3,sample=4,rows=[row(1,130000),row(2,5000),row(3,100000),
                                        row(4,140000),row(6,125000)])
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"frames.jsonl"
            path.write_text(json.dumps(raw)+"\n")
            pauses=frame_timings(path,selected)["receive_gaps_over_100ms"]
        self.assertEqual([x["since_previous_us"] for x in pauses],[None,245000,None])
        self.assertEqual([x["send_interval"] for x in pauses],[1,2,2])
        self.assertEqual(pauses[1]["stages_us"]["receive_gap"],140000)


class GuestStallTests(unittest.TestCase):
    def setUp(self):
        self.groups=[]
        def record(batch,gap):
            self.groups.append(dict(epoch=1,sample=len(self.groups)+1,ns=batch,gap=gap,slow=self.tracker.slow))
        self.tracker=GameFrames(record)
        self.tracker.parse("4166666\n1 10000000 8000000\n2 20000000 15000000\n")

    def test_across_batches_only_once(self):
        ring="2 20000000 15000000\n3 62000000 59000000\n"
        self.tracker.parse(ring)
        self.tracker.parse(ring)
        self.tracker.parse(ring+"4 70000000 67000000\n")
        self.assertEqual(len(self.groups),3)
        self.assertEqual(self.groups[-1]["slow"],[])
        self.assertEqual(self.groups[1]["slow"],[dict(end_ns=62000000,present_delta_ns=42000000,
                         ready_delta_ns=44000000,desired_delta_ns=1,ready_to_present_ns=3000000)])
        self.assertEqual(stall_windows(self.groups,[],[],33333333),[dict(interval_ns=42000000,
                         interval_ms=42,batch_sample=2,ready_delta_ns=44000000,
                         desired_delta_ns=1,ready_to_present_ns=3000000)])

    def test_no_interpolation_over_missing_anchor(self):
        self.tracker.parse("3 62000000 59000000\n4 70000000 67000000\n")
        self.assertTrue(self.groups[-1]["gap"])
        self.assertEqual(self.groups[-1]["slow"],[])
        self.assertEqual(stall_windows(self.groups,[],[],33333333),[])

    def test_unknown_and_mismatched_times(self):
        self.tracker.parse("2 20000000 15000000\n0 62000000 9223372036854775807\n")
        expected=[dict(interval_ns=42000000,interval_ms=42,batch_sample=2)]
        self.assertEqual(stall_windows(self.groups,[],[],33333333),expected)
        self.groups[-1]["slow"]=[dict(end_ns=62000000,present_delta_ns=50000000,ready_delta_ns=1)]
        self.assertEqual(stall_windows(self.groups,[],[],33333333),expected)
        del self.groups[-1]["slow"]
        self.assertEqual(stall_windows(self.groups,[],[],33333333),expected)

