import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from stream.frame_trace import FrameTrace, HEADER, ROW
from stream.phone_report import frame_timings

ROOT=Path(__file__).resolve().parents[1]


class TraceTests(unittest.TestCase):
    def test_pixel_surface_metrics_exclude_anchor_and_invalid_ready(self):
        from stream.pixel_present import display_stats
        ticks=[10_000_000,20_000_000,51_000_000,60_000_000]
        frames={ticks[0]:(1,1),ticks[1]:(1,12_000_000),ticks[2]:(1,39_000_000),ticks[3]:(1,2**63-1)}
        self.assertEqual(display_stats(ticks,frames),dict(count=2,ready_to_present_p50_ms=10,
                         ready_to_present_p95_ms=12,over_21ms=1))
        self.assertIsNone(display_stats(ticks,{}))

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"),"Requires a local JDK")
    def test_android_surface_clock(self):
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(["javac","-d",work,ROOT/"stream/client/SurfaceClock.java",
                            ROOT/"tools/SurfaceClockTest.java"],check=True,timeout=25)
            subprocess.run(["java","-ea","-cp",work,"dev.local.pixelstream.SurfaceClockTest"],
                           check=True,timeout=15)

    def test_submit_delays_cover_discarded_inputs_but_not_missing_sequences(self):
        samples=[dict(epoch=1,seq=5,encoded=5)]
        def row(seq,decode,submit):
            return [seq,5000,1400,24,5011,33000,7000,100,decode,submit,-1]
        batch=dict(epoch=1,sample=4,rows=[row(1,8000,0),row(2,24000,-1),
                                          row(3,12000,27000),row(5,35900,33000)])
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"frames.jsonl"
            path.write_text(json.dumps(batch)+"\n")
            report=frame_timings(path,samples)
            self.assertEqual(report["submit_gaps_over_21ms"],
                             dict(total=2,continuous=1,decode_over_21ms=1,multiple_inputs=1))

    def test_select_delayed_rows_by_epoch_and_sequence(self):
        samples=[dict(epoch=2,seq=8,encoded=3)]
        row=[6,5000,1400,24,5011,33000,22020,100,8950,-1,-1]
        batch=dict(epoch=2,sample=4,rows=[[5,*row[1:]],row,[8,*row[1:-1],23331],[9,*row[1:]]])
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"frames.jsonl"
            path.write_text(json.dumps(dict(batch,epoch=1))+"\n"+json.dumps(batch)+"\n{")
            report=frame_timings(path,samples)
            self.assertEqual((report["matched"],report["expected"]),(2,3))
            self.assertEqual(report["stages"]["callback_gap"]["n"],1)
            self.assertEqual(report["stages"]["receive_gap"]["over_21ms"],2)
            self.assertEqual(report["peak_frames_us"][8]["callback_gap"],23331)
            self.assertNotIn("submit_gap",report["stages"])
            with self.assertRaises(ValueError):
                frame_timings(path,samples+[dict(epoch=3,seq=9,encoded=1)])

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"),"Requires a local JDK")
    def test_android_decoder_events(self):
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(["javac","-d",work,ROOT/"stream/client/FrameTrace.java",
                            ROOT/"tools/FrameTraceTest.java"],check=True,timeout=25)
            subprocess.run(["java","-ea","-cp",work,"dev.local.pixelstream.FrameTraceTest"],
                           check=True,timeout=15)

    def test_join_by_seq(self):
        trace=FrameTrace()
        trace.publish(1,2.0,2.0,2.0021)
        trace.publish(2,2.006,2.5,2.0086)
        trace.ack(2,10.25)
        packet=HEADER.pack(1,2)+ROW.pack(6300,300,7400,6900,-1)
        self.assertEqual(trace.pair(packet,1,16),[[2,6000,2500,100,6500,10250,6300,300,7400,6900,-1]])
        with self.assertRaises(ValueError):
            trace.pair(packet,1,16)
        with self.assertRaises(ValueError):
            trace.pair(HEADER.pack(2,2)+packet[8:],2,16)
        trace.publish(515,2.012,2.0,2.014)
        self.assertEqual(trace.pair(HEADER.pack(2,3)+packet[8:],2,515),[])

    def test_invalid_or_unsolicited(self):
        first=HEADER.pack(1,1)
        row=ROW.pack(0,0,0,0,0)
        for packet in [b"",first,first+row[:-1],first+row*257,first+ROW.pack(-1,0,0,0,0),
                       first+ROW.pack(0,-2,0,0,0),HEADER.pack(1,0)+row,HEADER.pack(2,1)+row,
                       HEADER.pack(1,400)+row]:
            with self.assertRaises(ValueError):
                FrameTrace().pair(packet,1,300)
