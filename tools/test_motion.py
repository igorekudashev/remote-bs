import struct
import unittest
from unittest.mock import Mock, patch

from stream.desktop import Settings
from stream.metrics import Stats
from stream.server import DeliveryWindow, Link, Server
from stream.session_report import summarize


def mode(**overrides):
    args=dict(target="whpx",width=1496,panel_hz=240,fps=120,rate=18,changes=True)
    return Settings(**dict(args,**overrides)).mode()


class MotionSettings(unittest.TestCase):
    def test_native_selection_never_interpolates(self):
        selected=mode(native_frames=True)
        self.assertTrue(selected.native_frames)
        self.assertEqual(selected.motion_ms,0)
        self.assertTrue(selected.menu_changes)
        self.assertFalse(mode().native_frames)
        self.assertFalse(mode(motion=True).native_frames)

    def test_native_selection_requires_matching_source_and_rate(self):
        for change in (dict(motion=True),dict(fps=180),dict(width=2244),dict(panel_hz=120),dict(target="armwide")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                mode(native_frames=True,**change)

    def test_motion_is_optional_and_independent_of_menu_filter(self):
        self.assertEqual(mode().motion_ms,0)
        self.assertEqual(mode(motion=True).motion_ms,8)
        self.assertTrue(mode(motion=True).menu_changes)
        self.assertFalse(mode(motion=True,changes=False).menu_changes)
        self.assertFalse(mode(motion=True,usb=True,address="127.0.0.1").track_delivery)
        self.assertFalse(mode(fps=180).track_delivery)
        self.assertTrue(mode().track_delivery)

    def test_motion_rejects_other_profiles(self):
        for other in (dict(fps=180),dict(width=2244),dict(panel_hz=120),dict(target="armwide")):
            with self.subTest(other=other), self.assertRaises(ValueError):
                mode(motion=True,**other)
        with self.assertRaises(ValueError):
            mode(motion=1)

    def test_motion_reports_sample_counts_not_game_fps(self):
        s=Stats()
        self.assertNotIn("motion_slots",s.data())
        s.motion.extend([(1,1,0,0,6000),(0,0,1,0,0),(0,0,1,1,0)])
        r=s.data()
        self.assertEqual([r[k] for k in ("motion_slots","source_changes","interpolated",
                                         "source_repeats","output_repeats","motion_hold_us")],
                         [3,1,1,2,1,6000])
        self.assertNotIn("game_fps",r)

    def test_motion_report_uses_complete_intervals_and_elapsed_time(self):
        def row(seconds, samples, extra):
            s=Stats()
            s.encode=[1.0]*len(samples)
            s.delivery_extra=extra
            s.motion=samples
            return dict(s.data(),seconds=seconds,outstanding=0)

        a=row(.01,[(1,1,0,0,8000)],1)
        b=row(.015,[(2,1,0,0,6000),(0,0,1,1,0)],2)
        partial=dict(a,encoded=4)
        menu=row(1,[],0)
        self.assertNotIn("gpu_motion",summarize([menu,partial],0))
        report=summarize([b,a,partial,menu,b],1)
        self.assertEqual(report["delivery_extra"],4)
        m=report["gpu_motion"]
        self.assertEqual((m["intervals"],m["seconds"],m["motion_slots"]),(2,.025,3))
        self.assertEqual((m["changed_in_per_s"],m["changed_out_per_s"]),(80,80))
        self.assertEqual(m["hold_ms"],4.667)

    def test_motion_report_counts_intermediate_output_separately(self):
        s=Stats()
        s.encode=[1.0]*2
        s.motion=[(1,1,0,0,8000),(0,0,1,0,0)]
        m=summarize([dict(s.data(),seconds=.02,outstanding=0)],0)["gpu_motion"]
        self.assertEqual((m["changed_in_per_s"],m["changed_out_per_s"]),(50,100))

    def test_native_report_separates_capture_game_and_output(self):
        s=Stats()
        s.encode=[1.0,1.0]
        s.native_retries=1
        s.motion=[(3,0,0,0,6000),(0,0,1,0,2000)]
        row=dict(s.data(),seconds=.02,outstanding=0)
        game=[dict(row,sf_period_hz=239.9,game_fps=x) for x in (93,120,164)]
        report=summarize([dict(row,sf_period_hz=75,game_fps=60),*game],0)
        self.assertEqual(report["game_240hz"],dict(windows=3,below_120_fps=1,p05_fps=93,median_fps=120))
        m=report["gpu_motion"]
        self.assertEqual((m["capture_changes_per_s"],m["changed_in_per_s"],m["changed_out_per_s"]),(150,50,100))
        self.assertEqual(m["native_retries"],4)
        self.assertEqual(m["interpolated"],0)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.writer=Mock()
        self.writer.is_closing.return_value=False
        self.writer.transport.get_write_buffer_size.return_value=0
        self.window=DeliveryWindow(mode(),self.writer)

    def take(self,count):
        for _ in range(count):
            self.assertTrue(self.window.acquire(False))

    def test_delayed_ack_burst_and_missing_tcp_counters(self):
        # A 77 ms ACK can cover ten 120 Hz slots. Do not stop after the fourth.
        with patch("stream.server.tcp_counters",return_value={}) as tcp:
            self.take(10)
            tcp.assert_not_called()
            self.assertFalse(self.window.acquire(False))
            for _ in range(10):
                self.window.release()
            self.assertRaises(ValueError,self.window.release)
            self.take(4)
            self.assertFalse(self.window.reserved)

    def test_only_extend_for_progress_and_bound_the_queue(self):
        w=self.window
        self.take(4)
        w.queued=True
        self.assertFalse(w.acquire(False))
        w.queued=False
        self.take(6)
        data=dict(tcp_inflight_bytes=66000,tcp_sent_bytes=100000)
        with patch("stream.server.tcp_counters",return_value=data):
            self.assertFalse(w.acquire(False))
            data["tcp_inflight_bytes"]=4000
            self.take(1)
            self.assertFalse(w.acquire(False))
            for _ in range(19):
                data["tcp_sent_bytes"]+=16000
                self.take(1)
            data["tcp_sent_bytes"]+=16000
            self.assertFalse(w.acquire(False))
            self.assertEqual(w.used,30)

    def test_ack_order_is_enforced_with_extra_credit(self):
        server=Server(None,None,mode(),(None,None,None),None)
        server.link=link=Link(server,self.writer)
        for i in range(9):
            self.assertTrue(link.credit.acquire(False))
            link.publish(b"frame",1.25,False,0)
        with self.assertRaises(ValueError):
            link.receive(b"R",struct.pack("!I",2))
        for i in range(1,10):
            link.receive(b"R",struct.pack("!I",i))
        self.assertFalse(link.pending)
        self.assertEqual(link.credit.used,0)
