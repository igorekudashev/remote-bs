import asyncio
import base64
import csv
import io
import json
import queue
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import compat
import guest
from layer_stats import percentiles
from sdk import ROOT
from stream.affinity import performance_mask
from stream.metrics import GameFrames, tcp_counters
from stream.window import Window, pcm_header
from stream.pair import credentials, private
from stream.relay import Pointers, CANCEL, RecoveringInput, wire
from stream.netgate import classify, zone
from stream.pixel import parse_metrics
from stream.session_report import receiver
from stream.rfb import Display
from stream.report import report, latency
from stream.session_report import report as host_sessions
from stream.server import Server, Link, Mode, MAGIC, Feedback, CLIENT_REPORT, decode_report

MODE=Mode((48,32),(48,32),0,60,8,"h264",False)


def event(action, idx, *ids):
    return bytes([action,idx,len(ids)])+b"".join(struct.pack("!BHH",i,0,65535) for i in ids)


class Streaming(unittest.TestCase):
    def test_guest_frame_ready_gaps(self):
        from stream.guest_present import timestamps,slow_frames
        raw=("4166666\n10 20000000 13000000\n20 30000000 20000000\n"
             "40000020 70000000 66000000\n80000020 110000000 9223372036854775807\n"
             "120000020 9223372036854775807 130000000\n0 0 0\n")
        frames=timestamps(raw)
        self.assertEqual(len(frames),4)
        self.assertEqual(slow_frames(frames),[
            dict(present_delta_ns=40000000,desired_delta_ns=40000000,ready_delta_ns=46000000,
                 ready_to_present_ns=4000000),
            dict(present_delta_ns=40000000,desired_delta_ns=40000000)])

    def test_menu_auto_capture_reports(self):
        from itertools import accumulate
        folder=ROOT/"results/phone-stream"
        compare=json.loads((folder/"whpx-cores-menu-07.json").read_bytes())
        for r in compare["runs"]:
            self.assertEqual(r["layer"],compat.summary(list(accumulate(r["present_delta_ns"],initial=0))))
        for name in ("filter120","auto144"):
            battle=json.loads((folder/f"battle-whpx-2244-240-{name}.json").read_bytes())
            s=battle["segments"]["1"]
            if name=="auto144":
                self.assertEqual(s["comparisons"],0)
                self.assertTrue(any(x["compared"] for x in battle["switching"] if x["sample"]>s["last"]))
                self.assertFalse(any(x["compared"] for x in battle["switching"] if x["hz"] and x["hz"]>80))
            for gap in battle["guest_slow_frames"]:
                self.assertIn(gap["present_delta_ns"],s["present_delta_ns"])
                self.assertGreater(gap["present_delta_ns"],1_000_000_000//30)
            for window in battle["pixel_surface"]:
                ticks=list(accumulate(window["present_delta_ns"],initial=0))
                self.assertEqual(window["surface"],compat.summary(ticks))

    def test_pixel_rail_deltas(self):
        from stream.pixel_power import summarize
        # Two readings on rail 0, from 10 us*W at 10 ms to 90 us*W at 30 ms.
        def packet(v):
            return bytes([10,3+len(v),0xc2,2,len(v)])+v
        descriptor=packet(b"\x0a\x08\x08\x00\x12\x01R\x1a\x01S")
        start=packet(b"\x12\x06\x08\x00\x10\x0a\x18\x0a")
        end=packet(b"\x12\x06\x08\x00\x10\x1e\x18\x5a")
        self.assertEqual(summarize(descriptor+start+end)["sum_mw"],4.)
        for raw in (descriptor,descriptor+end+start,start+end,descriptor+start+end[:-1],b"\x80"):
            with self.assertRaises(ValueError):
                summarize(raw)
        measurements=json.loads((ROOT/"results/phone-stream/pixel-power-07.json").read_bytes())
        for run in measurements["runs"]:
            self.assertEqual(run["host"]["touches_total"],0)
            self.assertEqual(len(run["rails"]),24)
            self.assertEqual(round(sum(r["uws"]/r["duration_ms"] for r in run["rails"]),1),run["sum_mw"])

    def test_pixel_07_measurements(self):
        from itertools import accumulate
        from stream.phone_report import long_intervals
        folder=ROOT/"results/phone-stream"
        lab=json.loads((folder/"cadence-whpx-07.json").read_bytes())["runs"]
        boots=json.loads((folder/"startup-whpx-07.json").read_bytes())["runs"]
        battle=json.loads((folder/"battle-whpx-2244-240-stream144.json").read_bytes())
        self.assertEqual({r["app_sha256"] for r in lab if r["variant"]=="0.7"},{battle["app_sha256"]})
        self.assertTrue(any(r["session"]==battle["session"] for r in boots))
        for r in boots:
            times=r["seconds"]
            self.assertLess(times["display.json"],times["stream.jsonl"])
            self.assertLess(times["stream.jsonl"],times["client.jsonl"])
            self.assertEqual(r["grub_s"],list(range(10,-1,-1)) if r["previous"] else [10])
        for r in [*lab,*battle["pixel_surface"]]:
            delta=r["present_delta_ns"]
            self.assertEqual(r["surface_gaps"],0)
            self.assertEqual(r["surface_over_21ms"],sum(t>21_000_000 for t in delta))
            self.assertEqual(r["surface"],compat.summary(list(accumulate(delta,initial=0))))
            if "marker" in r and r["marker"]:
                self.assertLessEqual(r["marker"]["p50_ms"],r["marker"]["p95_ms"])
            if "pixel_receive" in r:
                rx=r["pixel_receive"]
                self.assertGreater(rx["payload_bytes"],0)
                self.assertLessEqual(rx["new_buffer_bytes"],rx["allocated_since_connect"])
        for s in [*battle["segments"].values(),battle["post_play"]]:
            self.assertEqual(s["gaps_in_segment"],0)
            self.assertEqual(long_intervals(s["present_delta_ns"]),s["long_intervals"])
            self.assertEqual(len(s["over_1_30_s_windows"]),s["long_intervals"]["over_1_30_s"]["count"])

    def test_pixel_arrivals_ignore_missing_intervals(self):
        from stream.pixel_present import receive_stats
        rows=[dict(epoch=4,sample=i,videoBytes=2100*i,videoAlloc=65536,
                   recv50=6,recv95=8+i,recv99=14) for i in range(4)]
        sample=receive_stats(rows[:2],rows)
        self.assertEqual(sample["payload_bytes"],4200)
        self.assertEqual(sample["new_buffer_bytes"],0)
        self.assertEqual(sample["median_intervals_ms"]["recv95"],10.5)
        self.assertIsNone(receive_stats(rows[:1],rows[2:]))
        self.assertIsNone(receive_stats([],rows))
        rows[-1]["epoch"]=5
        self.assertIsNone(receive_stats(rows[:1],rows))

    def test_pixel_presentation_history(self):
        from stream.pixel_present import merge
        self.assertEqual(merge([{10,20,30},{20,30,40,50},{30,40,50},{50,60}]),[30,40,50,60])
        for batches in ([],[{10}], [{10,20},set()], [{10,20},{30,40}]):
            with self.assertRaises(RuntimeError):
                merge(batches)

    def test_240hz_measurements(self):
        from itertools import accumulate
        from measure import quantiles
        folder=ROOT/"results/phone-stream"
        lab=json.loads((folder/"latency-whpx-06.json").read_bytes())
        battle=json.loads((folder/"battle-whpx-2244-240.json").read_bytes())
        self.assertEqual(lab["sha256"]["apk_06"],battle["app_sha256"])
        self.assertEqual(battle["mode"]["fps"],120)
        self.assertEqual(battle["machine"]["panel_hz"],240)
        for entry in lab["pc"].values():
            self.assertEqual(entry["capture"],quantiles(entry["down_up_alternating_ms"]))
            self.assertEqual(entry["confirmation"],quantiles(entry["marker_confirmed_ms"]))
        for sample in [*lab["pixel"].values(),*battle["pixel_surface"]]:
            delta=sample["present_delta_ns"]
            metrics=sample.get("metrics",sample.get("surface"))
            self.assertEqual(metrics["gaps"],0)
            self.assertEqual(metrics["over21"],sum(t>21_000_000 for t in delta))
            for key,value in compat.summary(list(accumulate(delta,initial=0))).items():
                self.assertEqual(metrics[key],value)
        for segment in battle["segments"].values():
            self.assertEqual(segment["gaps_in_segment"],0)
            self.assertEqual(len(segment["over_1_30_s_windows"]),segment["long_intervals"]["over_1_30_s"]["count"])

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"),"Requires a local JDK")
    def test_android_reusable_video_payload(self):
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(["javac","-d",work,ROOT/"stream/client/VideoPacket.java",ROOT/"tools/VideoPacketTest.java"],
                           check=True,timeout=30)
            subprocess.run(["java","-ea","-cp",work,"dev.local.pixelstream.VideoPacketTest"],
                           check=True,timeout=15)

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"),"Requires a local JDK")
    def test_android_frame_clock(self):
        with tempfile.TemporaryDirectory() as work:
            harness=Path(work)/"FrameClockTest.java"
            harness.write_text("""package dev.local.pixelstream;
public class FrameClockTest {
    public static void main(String[] args) {
        FrameClock clock=new FrameClock(120);
        long start=1_000_000_000L;
        assert clock.deadline(start,true)==start;
        assert clock.deadline(start+5_000_000L,true)==start+8_333_333L;
        assert clock.deadline(start+6_000_000L,false)==start+6_000_000L;
        assert clock.deadline(start+7_000_000L,true)==start+7_000_000L;
        long late=start+500_000_000L;
        assert clock.deadline(late,true)==late;
        assert clock.deadline(late+1,true)==late+1+6_000_000L;
        for(int fps: new int[]{60, 90, 120, 240}){
            clock=new FrameClock(fps);
            long now=start, step=Math.round(1_000_000_000.0/fps);
            for(int i=0;i<100000;i++){
                long due=clock.deadline(now,true);
                assert due>=now && due-now<=Math.min(6_000_000L,step*3/4);
                if(i%100==0) assert due==now;
                now=due+(i%100==99?step*4:step*(i%13)/10);
            }
        }
    }
}
""",encoding="utf-8")
            subprocess.run(["javac","-d",work,ROOT/"stream/client/FrameClock.java",harness],
                           check=True,timeout=30)
            subprocess.run(["java","-ea","-cp",work,"dev.local.pixelstream.FrameClockTest"],
                           check=True,timeout=15)

    def test_whpx_published_game_segments(self):
        from stream.phone_report import long_intervals
        folder=ROOT/"results/phone-stream"
        for name,width,hz in (("75",1496,75),("120",1496,120),("2244-120",2244,120),("2992-120",2992,120)):
            run=json.loads((folder/f"battle-whpx-{name}.json").read_bytes())
            battle=run["segments"]["battle"]
            self.assertEqual(run["mode"]["source"],[width,width*84//187])
            self.assertEqual(run["mode"]["source"],run["mode"]["output"])
            self.assertAlmostEqual(run["display"]["hz"],hz,delta=.1)
            self.assertEqual(battle["gaps_in_segment"],0)
            self.assertEqual(battle["long_intervals"],long_intervals(battle["present_delta_ns"]))
            self.assertEqual(battle["layer"]["presents"],len(battle["present_delta_ns"])+1)
            self.assertGreater(battle["layer"]["span_s"],40)
            self.assertGreater(battle["touches_total"],5000)
            self.assertEqual(battle["input_restarts"],0)
            self.assertEqual(battle["input_discarded"],0)
            self.assertTrue(battle["receiver"]["hardware"])
            self.assertEqual(battle["receiver"]["new_audio_underruns"],0)
            self.assertGreater(battle["vm_sent"]["udp"],0)
            if width>1496:
                self.assertTrue(any(float(g["hz"])>119 and f"{width}x{width*84//187}" in g["buffers"]
                                    for g in run["geometry"]))

    def test_whpx_bundle_matches_offline_game(self):
        test=json.loads((ROOT/"results/bundle-whpxscope.json").read_bytes())
        game=json.loads((ROOT/"results/whpx/desktop-2244.json").read_bytes())
        for key in ("exe_sha256","stream_dll_sha256","display"):
            self.assertEqual(test[key],game[key])
        self.assertTrue(test["window_recovery"]["same_session"])
        self.assertEqual(test["source_actions"],[0,1]*20)
        self.assertGreater(test["reconnects"][0]["rendered"],0)
        self.assertEqual(game["tls"],"TLSv1.3")
        self.assertFalse(game["machine"]["online"] or game["machine"]["saved"])
        self.assertFalse(game["config"]["scope"])
        self.assertTrue(any(s.get("game_fps",0) for s in game["host"]))
        self.assertFalse(any(s["touches"] for s in game["host"]))

    def test_five_cores_requires_whpx(self):
        from stream.runtime import Settings
        for target in ("whpx","whpxscope"):
            self.assertEqual(Settings(target=target,width=1496,cores=5).mode().source,(1496,672))
        for target,count in (("armwide",5),("scope",5),("whpx",7),("whpxscope",3)):
            with self.assertRaises(ValueError):
                Settings(target=target,width=1496,cores=count).mode()

    def test_whpx_native_resolution_and_scope(self):
        from stream.runtime import Settings
        for width,height in ((1496,672),(2244,1008),(2992,1344)):
            for target in ("whpx","whpxscope"):
                mode=Settings(target=target,width=width,panel_hz=120,fps=90).mode()
                self.assertEqual(mode.source,(width,height))
                self.assertEqual(mode.source,mode.output)
                self.assertEqual(mode.scope,target=="whpxscope")
                self.assertEqual(mode.fps,90)
        for target in ("whpx","whpxscope"):
            fast=Settings(target=target,width=2244,panel_hz=240,fps=120).mode()
            self.assertEqual(fast.source,(2244,1008))
            self.assertEqual(fast.fps,120)
            self.assertEqual(Settings(target=target,width=2244,panel_hz=240,fps=144).mode().fps,144)
            high=Settings(target=target,width=2244,panel_hz=240,fps=180).mode()
            self.assertEqual((high.fps,high.window),(180,4))
            small=Settings(target=target,width=1496,panel_hz=240,fps=180,virgl_poll=True).mode()
            self.assertEqual((small.source,small.output,small.fps),((1496,672),(1496,672),180))
        for cfg in [Settings(target="whpx",width=2992,panel_hz=240),
                    Settings(target="whpx",width=2244,panel_hz=120,fps=144),
                    Settings(target="whpx",width=2244,panel_hz=240,fps=192),
                    Settings(target="whpx",width=2244,panel_hz=120,fps=180),
                    Settings(target="scope",width=2244,fps=144),
                    Settings(target="armwide",width=2244,panel_hz=240),
                    Settings(target="whpxscope",saved=True),Settings(target="whpxscope",online=True),
                    Settings(target="armwide",panel_hz=120),Settings(target="whpx",panel_hz=120,width=1122),
                    Settings(target="whpx",width=748),Settings(target="whpx",width=2992,panel_hz=60)]:
            with self.assertRaises(ValueError):
                cfg.mode()

    def test_whpx_probe_ring_and_mode(self):
        from mode_probe import select_rate
        from stream.lineage import check_mid_display
        layout="mCurrentLayerStackRect=Rect(0, 0 - 2244, 1008)\nmCurrentDisplayRect=Rect(2, 0 - 2246, 1008)"
        check_mid_display(layout)
        with self.assertRaises(RuntimeError):
            check_mid_display(layout.replace("2246","2248"))
        info="width=2992, height=1344, fps=74.99845, width=2992, height=1344, fps=119.937775"
        with patch("time.sleep"),patch("mode_probe.shell",side_effect=[info,"","renderFrameRate 119.937775"]) as cmd:
            select_rate((2992,1344))
            self.assertEqual(cmd.call_args_list[1].args[0],
                             "cmd display set-user-preferred-display-mode 2992 1344 119.937775 0 false")
        with patch("mode_probe.shell",return_value=info):
            with self.assertRaises(RuntimeError):
                select_rate((1496,672))
        fast="width=2248, height=1008, fps=239.91"
        with patch("time.sleep"),patch("mode_probe.shell",side_effect=[fast,"","renderFrameRate 239.91"]) as cmd:
            select_rate((2248,1008),240)
            self.assertIn("2248 1008 239.91",cmd.call_args_list[1].args[0])
        groups=[]
        tracker=GameFrames(lambda stamps,gap:groups.append((stamps,gap)))
        for k in (0,29,58,87):
            raw="8333333\n"+"".join(f"0 {1000000000+8333333*i} 0\n" for i in range(k,k+63))
            data=tracker.parse(raw)
            self.assertEqual(data["sf_period_hz"],120)
            self.assertEqual(data["game_fps"],120)
        self.assertEqual([len(row) for row,gap in groups],[63,29,29,29])
        self.assertFalse(any(gap for row,gap in groups))

    def test_guest_gaps_do_not_cross_missing_data_or_reconnect(self):
        from stream.phone_report import stall_windows
        groups=[dict(epoch=3,sample=6,gap=False,ns=[1,100_000_001]),
                dict(epoch=3,sample=7,gap=False,ns=[250_000_001])]
        host=[dict(epoch=3,interval=i,encoded=120,skipped=0) for i in (6,7,8)]
        client=[dict(epoch=3,sample=i,decoded=119,p99=14,rtt=6) for i in (6,7,8)]
        gap,=stall_windows(groups,host,client)
        self.assertEqual(gap["interval_ms"],150)
        self.assertEqual(gap["samples"],[6,7,8])
        client[1]["epoch"]=1
        self.assertNotIn("decoded",stall_windows(groups,host,client)[0])
        groups[1]["gap"]=True
        self.assertEqual(stall_windows(groups,host,client),[])

    def test_recorded_guest_and_receiver_timing(self):
        from stream.phone_report import long_intervals
        folder=ROOT/"results/phone-stream"
        data=json.loads((folder/"battle-1496-6-panel60.json").read_bytes())
        self.assertAlmostEqual(data["display"]["hz"],60,delta=.1)
        s=data["segments"]["battle"]
        self.assertEqual(s["gaps_in_segment"],0)
        self.assertEqual(s["long_intervals"],long_intervals(s["present_delta_ns"]))
        self.assertEqual(len(s["present_delta_ns"])+1,s["layer"]["presents"])
        self.assertEqual(s["layer"]["fps"],round(1e9*len(s["present_delta_ns"])/sum(s["present_delta_ns"]),2))
        self.assertLess(s["layer"]["fps"],s["receiver"]["decode_fps"])
        self.assertTrue(s["receiver"]["hardware"])
        for name in ("pixel-rejoin-05","pixel-rejoin-05-changes"):
            measurements=json.loads((folder/(name+".json")).read_bytes())
            self.assertEqual([x["epoch"] for x in measurements["rejoins"]],[2,3,4])
            self.assertTrue(all(x["rendered"]>0 for x in measurements["rejoins"]))
        paths=json.loads((folder/"pixel-links-05.json").read_bytes())["runs"]
        self.assertEqual([r["transport"] for r in paths],["Wi-Fi","USB"])
        self.assertTrue(all(len(r["sessions"])==1 and r["sessions"][0]["receiver"]["hardware"] for r in paths))

    def test_guest_timing_is_independent_of_stream(self):
        from stream.runtime import Settings
        from stream.lineage import display_rate
        for target in ("armwide","armscope"):
            self.assertEqual(Settings(target=target,panel_hz=60).mode().fps,120)
        for cfg in [Settings(), Settings(target="arm64"), Settings(target="armwide",width=1122)]:
            cfg.panel_hz=60
            with self.assertRaises(ValueError):
                cfg.mode()
        with patch("guest.shell",side_effect=["Device 1496 x 672, renderFrameRate 59.91814, hasArrSupport false",""]):
            self.assertEqual(display_rate(),59.91814)
            self.assertIsNone(display_rate())

    def test_exact_repeat_does_not_consume_a_frame_number(self):
        from stream.video import Encoder
        from stream.runtime import Settings
        with self.assertRaises(ValueError):
            Settings(target="scope",changes=True).mode()
        self.assertTrue(Settings(target="armwide",changes=True).mode().changes)
        enc=Encoder.__new__(Encoder)
        enc.index=20
        enc.handle=1
        enc.out=b"abc"
        enc.dll=Mock()
        enc.dll.encode_guest.side_effect=[0,3,3,0]
        self.assertIsNone(enc.encode(None,changes=True))
        self.assertEqual(enc.index,20)
        self.assertEqual(enc.encode(None,True,changes=True),b"abc")
        self.assertEqual(enc.encode(None,changes=True,refresh=True),b"abc")
        self.assertEqual(enc.index,22)
        self.assertEqual([x.args[2] for x in enc.dll.encode_guest.call_args_list],[2,3,6])
        with self.assertRaises(RuntimeError):
            enc.encode(None,changes=True,refresh=True)

    def test_idle_only_filter_on_fast_whpx(self):
        from stream.runtime import Settings
        mode=Settings(target="whpx",panel_hz=240,width=2244,fps=144,changes=True).mode()
        self.assertTrue(mode.menu_changes)
        self.assertFalse(mode.changes)
        self.assertFalse(Settings(target="whpx",panel_hz=240,width=2244).mode().menu_changes)
        self.assertTrue(Settings(target="whpxscope",panel_hz=240,width=2244,changes=True).mode().changes)
        self.assertTrue(Settings(target="whpx",panel_hz=120,width=2244,changes=True).mode().changes)
        server=Server(None,None,mode,(None,None,None),ROOT)
        link=Link(server,Mock())
        self.assertFalse(link.idle_display(15))
        link.game=dict(sf_period_hz=74.999,game_fps=59.9)
        def watch(t):
            for i in range(9):
                link.observe_display(t+i/4)
        watch(20)
        self.assertTrue(link.idle_display(22))
        self.assertFalse(link.idle_display(22.51))
        link.observe_display(23)
        self.assertFalse(link.idle_display(23))
        watch(24)
        link.receive(b"I",event(0,0,3))
        self.assertFalse(link.idle_display(26))
        watch(26)
        self.assertFalse(link.idle_display(28))
        link.receive(b"I",event(1,0,3))
        self.assertFalse(link.idle_display(28))
        watch(28)
        self.assertTrue(link.idle_display(30))
        link.game=dict(sf_period_hz=239.969,game_fps=37)
        link.observe_display(30.1)
        self.assertFalse(link.idle_display(30.1))
        watch(31)
        self.assertFalse(link.idle_display(33))
        link.game={}
        watch(34)
        self.assertFalse(link.idle_display(36))

    def test_repeat_credit_pacing_and_heartbeat(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from stream.runtime import Settings
        mode=Settings(target="armwide",changes=True).mode()
        server=Server(SimpleNamespace(window_pid=123),None,mode,(None,None,None),ROOT)
        server.loop=Mock()
        link=server.link=Link(server,Mock())
        now=[1.]
        flags=[]
        def capture():
            for i in range(32):
                now[0]=1+i*.01
                yield SimpleNamespace(seq=i)
            server.stop.set()
        def encode(_,key,*,changes,refresh,retry):
            self.assertTrue(changes)
            self.assertFalse(retry)
            if key or refresh:
                flags.append((round(now[0],3),key))
                return b"data"
            return None
        with patch("stream.server.Encoder") as factory,patch("time.perf_counter",side_effect=lambda:now[0]):
            enc=factory.return_value
            enc.window.return_value=nullcontext((capture(),None))
            enc.encode.side_effect=encode
            server.video()
        self.assertEqual(flags,[(1.,True),(1.25,False)])
        self.assertEqual(len(link.status.unchanged),30)
        self.assertEqual(server.loop.call_soon_threadsafe.call_count,2)
        self.assertEqual(link.status.skipped,0)
        self.assertTrue(link.credit.acquire(False))
        self.assertTrue(link.credit.acquire(False))
        self.assertFalse(link.credit.acquire(False))

    def test_one_native_retry_per_tick_releases_credit(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from stream.runtime import Settings
        mode=Settings(target="whpx",panel_hz=240,width=1496,fps=120,native_frames=True).mode()
        server=Server(SimpleNamespace(window_pid=123),None,mode,(None,None,None),ROOT)
        server.loop=Mock()
        link=server.link=Link(server,Mock())
        now=[1.]
        flags=[]
        def capture():
            for i,ms in enumerate((0,3,7,8,11,16,19,28)):
                now[0]=1+ms/1000
                yield SimpleNamespace(seq=i)
            server.stop.set()
        def encode(_,key,*,changes,refresh,retry):
            self.assertFalse(changes or refresh)
            flags.append((round((now[0]-1)*1000),key,retry))
            return None if retry else b"frame"
        with patch("stream.server.Encoder") as factory,patch("time.perf_counter",side_effect=lambda:now[0]):
            enc=factory.return_value
            enc.window.return_value=nullcontext((capture(),None))
            enc.encode.side_effect=encode
            server.video()
        self.assertEqual(flags,[(0,True,False),(7,False,True),(8,False,False),
                                (16,False,True),(19,False,False),(28,False,False)])
        self.assertEqual(link.status.native_retries,2)
        self.assertEqual(link.status.unchanged,[])
        self.assertEqual(server.loop.call_soon_threadsafe.call_count,4)
        self.assertEqual(link.status.skipped,0)

    def test_continuous_animation_window(self):
        from stream.tcg_bench import steady_batch
        a=dict(s=2.2,gap=False,ns=list(range(0,2_000_000_000,20_000_000)))
        b=dict(s=4.2,gap=False,ns=list(range(2_000_000_000,4_000_000_000,20_000_000)))
        self.assertEqual(steady_batch([a,b]),4.2)
        self.assertIsNone(steady_batch([a,dict(b,gap=True)]))
        self.assertIsNone(steady_batch([a,dict(b,ns=b["ns"][4:])]))
        self.assertIsNone(steady_batch([a,dict(b,ns=b["ns"][::2])]))

    def test_temporary_boot_stall(self):
        import lineage_run
        from stream.runtime import Settings
        self.assertEqual(Settings().cores,6)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            trace=path/"serial.txt"
            self.assertFalse(lineage_run.stalled_kernel(path,140))
            trace.write_bytes(b"mem auto-init: stack\nrcu: srcu_init: test\nQEMU USB Tablet")
            self.assertFalse(lineage_run.stalled_kernel(path,140))
            with patch("lineage_run.time.time",return_value=trace.stat().st_mtime+96):
                self.assertFalse(lineage_run.stalled_kernel(path,90))
                self.assertTrue(lineage_run.stalled_kernel(path,140))
                trace.write_bytes(b"ALSA device list:")
                self.assertTrue(lineage_run.stalled_kernel(path,140))
                trace.write_bytes(b"ALSA device list:\n[   T1] init: first stage")
                self.assertFalse(lineage_run.stalled_kernel(path,140))
                trace.write_bytes(b"QEMU USB Tablet\nRun /init as init process")
                self.assertFalse(lineage_run.stalled_kernel(path,140))

    def test_layer_service_scope_and_reuse(self):
        from stream.metrics import LayerService
        layer="SurfaceView["+compat.PACKAGE+"/.GameApp](BLAST)#34"
        probe=LayerService("/data/local/tmp/stream-"+"0"*20+".jar")
        child=Mock()
        child.stdin.drain=AsyncMock()
        child.stdin.wait_closed=AsyncMock()
        child.wait=AsyncMock()
        child.stdout.readline=AsyncMock(return_value=b"READY\r\n")
        child.stdout.readuntil=AsyncMock(return_value=b"\r\n0 12345 0\r\nEND")
        child.communicate=AsyncMock(return_value=(b"",None))
        async def run():
            with self.assertRaises(ValueError):
                await probe.query(layer)
            with guest.private_endpoint(5053,"127.0.0.1:5656"):
                with self.assertRaises(ValueError):
                    await probe.query("other")
                with patch("asyncio.create_subprocess_exec",return_value=child) as start:
                    for _ in range(2):
                        self.assertEqual(compat.present_times(await probe.query(layer)),{12345})
                    start.assert_awaited_once()
                    self.assertIn("127.0.0.1:5656",start.call_args.args)
                    self.assertEqual(child.stdin.write.call_count,2)
                    await probe.close()
                    self.assertIsNone(probe.child)
                    child.stdin.close.assert_called_once()
                    child.communicate.assert_awaited_once()
                    child.stdin.wait_closed.assert_awaited_once()
                    child.wait.assert_awaited_once()
        asyncio.run(run())

    def test_move_limit_preserves_edges_and_ids(self):
        from stream.relay import MotionWriter
        emitted=[]
        pipe=Mock()
        def capture(packet):
            emitted.append(packet)
            return len(packet)
        pipe.write.side_effect=capture
        writer=MotionWriter(pipe,90)
        def move(x):
            return event(2,0,4,9)[:-2]+struct.pack("!H",x)
        down=event(0,0,4)
        second=event(5,1,4,9)
        lift=event(6,0,4,9)
        up=event(1,0,9)
        sequence=[down,second,move(101),move(102),move(103),move(104),move(105),lift,up]
        for i,payload in enumerate(sequence):
            writer.accept(payload,i*.004)
        self.assertEqual(emitted,[down,second,move(101),move(104),move(105),lift,up])
        self.assertEqual((writer.moves,writer.merged,writer.edges),(3,2,4))
        pointers=Pointers()
        for payload in emitted:
            pointers.update(payload)
        self.assertFalse(pointers.ids)
        emitted.clear()
        unbounded=MotionWriter(pipe)
        for i,payload in enumerate(sequence):
            unbounded.accept(payload,i*.001)
        self.assertEqual(emitted,sequence)
        emitted.clear()
        for i,payload in enumerate([down,second,move(1),move(2),CANCEL]):
            writer.accept(payload,i*.002)
        writer.flush_move(.1)
        self.assertEqual(emitted,[down,second,move(1),CANCEL])

    def test_idle_finger_last_move_delivered(self):
        from stream.relay import MotionWriter
        pipe=Mock()
        pipe.write.side_effect=len
        src=Mock()
        final=event(2,0,7)[:-1]+b"\x01"
        src.get.side_effect=[event(0,0,7),event(2,0,7),final,queue.Empty,None]
        with patch("time.perf_counter",side_effect=[1,1.001,1.002,1.002,1.016]):
            MotionWriter(pipe,75).run(src)
        pipe.write.assert_called_with(final)
        self.assertEqual(pipe.write.call_count,3)

    def test_mobile_focus_is_limited_and_never_restarts(self):
        sys.path.insert(0,str(ROOT/".local/streamdeps"))
        try:
            from stream.runtime import remote_focus
        finally:
            sys.path.remove(str(ROOT/".local/streamdeps"))
        host=Server(None,None,MODE,(None,None,None),ROOT)
        link=Link(host,Mock())
        link.send=Mock()
        host.link=link
        with self.assertRaises(ValueError):
            link.receive(b"F",b"")
        host.focus_enabled=True
        with self.assertRaises(ValueError):
            link.receive(b"F",b"HOME")
        link.receive(b"I",event(0,0,1))
        link.receive(b"F",b"")
        self.assertIsNone(host.focus_request)
        link.receive(b"I",event(1,0,1))
        link.receive(b"F",b"")
        self.assertEqual(host.focus_request[0],link)
        with guest.private_endpoint(5053,"127.0.0.1:5656"),patch("guest.shell") as cmd:
            cmd.return_value="Application Not Responding: com.supercell.brawlstars"
            asyncio.run(remote_focus(host,threading.Event(),Mock()))
            self.assertEqual(cmd.call_count,1)
            link.send.assert_called_with(b"F",b"\x00")
            link.receive(b"F",b"")
            self.assertIsNone(host.focus_request)
            host.focus_after=0
            link.receive(b"F",b"")
            host.link=None
            asyncio.run(remote_focus(host,threading.Event(),Mock()))
            self.assertEqual(cmd.call_count,1)
            host.link=link
            host.focus_after=0
            link.receive(b"F",b"")
            cmd.return_value="com.supercell.brawlstars/com.supercell.brawlstars.GameApp"
            with patch("time.sleep"):
                asyncio.run(remote_focus(host,threading.Event(),Mock()))
            link.send.assert_called_with(b"F",b"\x01")
            self.assertNotIn("-S",cmd.call_args.args[0])

    def test_interrupted_window_retries_and_resets_touch(self):
        from stream.video import Encoder, PAUSED
        enc=Encoder.__new__(Encoder)
        enc.handle=1
        enc.dll=Mock()
        enc.dll.attach_guest.side_effect=[0,1,0]
        enc.dll.wait_guest.side_effect=[1,-1,1]
        enc.dll.last_error.return_value=b"QEMU SDL window unavailable or minimized"
        with patch("time.sleep") as delay,enc.window(1234) as (frames,_):
            self.assertEqual(next(frames).seq,1)
            self.assertIs(next(frames),PAUSED)
            self.assertIs(next(frames),PAUSED)
            self.assertEqual(next(frames).seq,2)
            self.assertEqual([x.args[0] for x in delay.call_args_list],[.01,.02])
        self.assertEqual(enc.dll.detach_guest.call_count,2)
        enc.dll.attach_guest.side_effect=[0]
        enc.dll.wait_guest.side_effect=[-1]
        enc.dll.last_error.return_value=b"Device removed"
        with self.assertRaisesRegex(RuntimeError,"Device removed"),enc.window(1234) as (frames,_):
            next(frames)
        host=Server(None,None,MODE,(None,None,None),ROOT)
        host.link=link=Link(host,Mock())
        link.receive(b"I",event(0,0,1))
        link.window_state(True)
        link.receive(b"I",event(2,0,1))
        self.assertEqual(host.touch.get_nowait(),CANCEL)
        link.window_state(False)
        link.receive(b"I",event(1,0,1))
        self.assertTrue(host.touch.empty())
        link.receive(b"I",event(0,0,2))
        self.assertEqual(host.touch.get_nowait(),event(0,0,2))

    def test_long_intervals(self):
        from stream.phone_report import long_intervals
        spans=long_intervals([20_000_000,30_000_000,50_000_000,100_000_000])
        self.assertEqual(spans["over_1_30_s"],dict(count=2,span_percent=75))
        self.assertEqual(spans["over_50_ms"],dict(count=1,span_percent=50))
        self.assertEqual(spans["over_100_ms"],dict(count=0,span_percent=0))
        with self.assertRaises(ValueError):
            long_intervals([0,5])

    def test_phone_segment_timing(self):
        from stream.phone_report import summary
        files=[p for p in (ROOT/"results/phone-stream").glob("*.json")
               if p.name.startswith(("game-online-","battle-"))]
        if not files:
            self.skipTest("No on-device tests yet")
        for path in files:
            data=json.loads(path.read_text())
            for segment in data["segments"].values():
                if "layer" not in segment:
                    continue
                stamps=[1]
                for interval in segment["present_delta_ns"]:
                    self.assertGreater(interval,0)
                    stamps.append(stamps[-1]+interval)
                self.assertEqual(summary(stamps),segment["layer"])

    def test_guest_vm_cpu_probe(self):
        from stream.cpuprobe import parse, summarize, usage
        a="t 15.4\ncpu 100 0 70 40 4 0 0 0\np 100\np 10\np 30"
        b="t 16.9\ncpu 300 0 100 100 14 0 0 0\np 340\np 25\np 90"
        data=summarize(dict(first=3,last=5,hz=100,points=parse(a+"\n"+b)))
        self.assertEqual(data["duration_s"],1.5)
        self.assertEqual(data["busy_percent"]["cpu"],76.67)
        self.assertEqual(data["process_percent_one_vcpu"],dict(game=160,surfaceflinger=10,system_server=40))
        with self.assertRaises(ValueError):
            parse(a+"\n"+b.rsplit("\n",1)[0])
        first,last=parse(a+"\n"+b)
        with self.assertRaises(ValueError):
            usage(last,first,100)

    def test_guest_time_and_raw_frame_reports(self):
        from stream.phone_report import clocks
        self.assertIsNone(clocks([]))
        sample=clocks([[0,40,0,1],[1.1,41,0,2],[2,42,0,3]])
        self.assertEqual((sample["ratio"],sample["max_offset_ms"]),(1,100))
        with tempfile.TemporaryDirectory() as work:
            host=Server(None,None,MODE,(None,None,None),Path(work))
            link=Link(host,Mock())
            link.interval=42
            host.layer_batch(link,[125,300],True)
            row=json.loads((Path(work)/"layer.jsonl").read_text())
            self.assertEqual(row,{"sample":42,"epoch":0,"ns":[125,300],"gap":True})

    def test_game_ui_recovery_limited_to_private_arm_guest(self):
        sys.path.insert(0,str(ROOT/".local/streamdeps"))
        try:
            from stream.runtime import recover_game,stream_status
        finally:
            sys.path.remove(str(ROOT/".local/streamdeps"))
        data=dict(game_fps=31.4,encode_fps=120,video_mbps=10,game_span=1)
        self.assertIn("31.4 FPS",stream_status(data))
        self.assertIn("120 FPS",stream_status(data))
        self.assertNotIn("31.4",stream_status(dict(data,game_span=.02)))
        with patch("guest.shell") as cmd:
            self.assertFalse(recover_game())
            cmd.assert_not_called()
        with guest.private_endpoint(5053,"127.0.0.1:5656"),patch("guest.shell") as cmd:
            cmd.return_value="android.settings"
            self.assertFalse(recover_game())
            self.assertEqual(cmd.call_count,1)
            cmd.return_value="Application Not Responding: com.supercell.brawlstars"
            self.assertTrue(recover_game())
            self.assertIn("am start -S",cmd.call_args.args[0])
            cmd.return_value="com.supercell.brawlstars/com.supercell.brawlstars.GameApp"
            with patch("time.sleep"):
                self.assertTrue(recover_game())
            self.assertNotIn("-S",cmd.call_args.args[0])
            self.assertEqual(cmd.call_args_list[-2].args[0],"input keyevent KEYCODE_HOME")

    def test_reverse_is_repaired_only_on_original_pixel(self):
        sys.path.insert(0,str(ROOT/".local/streamdeps"))
        try:
            from stream.runtime import UsbTunnel,Settings
        finally:
            sys.path.remove(str(ROOT/".local/streamdeps"))
        with self.assertRaises(ValueError):
            Settings(target="scope",online=True).mode()
        for w,h in ((1122,504),(1496,672)):
            mode=Settings(target="armwide",width=w,cores=6,online=True,saved=True).mode()
            self.assertEqual(mode.source,(w,h))
            self.assertEqual(mode.output,mode.source)
        with patch("pixel_sample.usb") as run,patch("socket.create_connection"):
            run.return_value="pixel-a"
            tunnel=UsbTunnel()
            tunnel.ports.append(5053)
            run.side_effect=["pixel-a","",""]
            self.assertTrue(tunnel.refresh())
            self.assertEqual(run.call_args.args[1],"--no-rebind")
            run.side_effect=["","pixel-b"]
            self.assertFalse(tunnel.refresh())
            run.side_effect=["","pixel-a","",""]
            self.assertTrue(tunnel.refresh())
            self.assertEqual(run.call_args.kwargs["server"],5053)
            run.side_effect=["","pixel-a","usb tcp:48136 tcp:48136",""]
            tunnel.refresh(True)
            self.assertEqual(run.call_args.args[1],"--remove")

    def test_windows_stdin_full_alphabet(self):
        blob=bytes(range(256))*256
        line=wire(blob)
        self.assertRegex(line,rb"^[0-9a-f]+$")
        self.assertEqual(bytes.fromhex(line.decode("ascii")),blob)

    def test_pipe_recovery_drops_old_gesture(self):
        bridge=RecoveringInput()
        a,b=io.BytesIO(),io.BytesIO()
        bridge.attach(a)
        first,move,up=event(0,0,9),event(2,0,9),event(1,0,9)
        self.assertEqual(bridge.write(first),len(first))
        a.close()
        bridge.write(move)
        self.assertTrue(bridge.broken.is_set())
        bridge.attach(b)
        self.assertFalse(bridge.broken.is_set())
        for data in [move,up,first,move,CANCEL,move]:
            bridge.write(data)
        self.assertEqual(b.getvalue(),wire(first+move+CANCEL))
        self.assertEqual(bridge.discarded,4)

    def test_client_metrics(self):
        rows,marker=parse_metrics("PSTIME epoch=3 sample=1 dt=1.006 decoded=120 rendered=118 decoder=c2.exynos.hevc.decoder wifi=1\nPSTIME bad\n")
        self.assertEqual(rows[0]["decoder"],"c2.exynos.hevc.decoder")
        self.assertEqual(len(rows),1)
        self.assertEqual(marker,{})
        frame=CLIENT_REPORT.pack(1,1000000,120,119,1,7300,9100,4200,192000,2,8300,16600,16670,20100,12000,15)
        self.assertEqual(len(frame),53)
        sample=decode_report(frame)
        self.assertEqual((sample["heat"],sample["wifi"],sample["hz"],sample["rtt"]),(1,1,120,4.2))
        stats=receiver([sample]*3)
        self.assertEqual(stats["median_decode_p50_ms"],7.3)
        self.assertEqual(stats["rendered_callbacks_fps"],119)
        self.assertEqual(stats["audio_underruns"],2)
        with tempfile.TemporaryDirectory() as work:
            link=Link(Server(None,None,MODE,(None,None,None),Path(work)),Mock())
            with self.assertRaises(ValueError):
                link.receive(b"T",frame)
            link.receive(b"M",b"")
            with self.assertRaises(ValueError):
                link.receive(b"T",frame)
            link.interval=1
            link.receive(b"T",frame)
            for bad in [frame,frame[:-1],bytes(53)]:
                with self.assertRaises(ValueError):
                    link.receive(b"T",bad)
            self.assertEqual(json.loads((Path(work)/"client.jsonl").read_text())["decoded"],120)

    def test_temporary_guest_network(self):
        def packet(addr,port,proto=6,source=43000):
            return (bytes(12)+b"\x08\0\x45"+bytes(8)+bytes([proto,0,0,10,0,2,15])+
                    socket.inet_aton(addr)+struct.pack("!HH",source,port)+bytes(4))
        dns=bytes(5)+b"\1"+bytes(6)+b"\x04game\x0ebrawlstarsgame\x03com\0\0\1\0\1"
        self.assertEqual(zone(dns),"brawlstarsgame.com")
        self.assertFalse(zone(dns[:-1]))
        self.assertTrue(classify(packet("10.0.2.3",53,17)+dns,True).startswith("dns-"))
        for name,expected in [(b"\x02id\x09supercell\x03com","dns-supercell.com"),
                              (b"\x02id\x09supercell\x03com\x07example\x03org","deny-dns")]:
            query=packet("10.0.2.3",53,17)+dns[:12]+name+dns[-5:]
            self.assertEqual(classify(query,False),"deny-offline")
            self.assertEqual(classify(query,True),expected)
        for dst in ("127.0.0.1","192.168.1.1","10.0.2.2","172.30.0.1","169.254.169.254","224.0.0.1"):
            self.assertTrue(classify(packet(dst,443),True,True).startswith("deny"))
        self.assertEqual(classify(packet("198.18.0.7",443),True),"deny-private")
        self.assertEqual(classify(packet("198.18.0.7",443),True,True),"tcp-443")
        self.assertEqual(classify(packet("8.8.8.8",9339),False),"deny-offline")
        self.assertEqual(classify(packet("8.8.8.8",993),True),"deny-port")
        self.assertEqual(classify(packet("8.8.8.8",9339),True),"tcp-9339")
        self.assertEqual(classify(packet("8.8.8.8",12050,17),True),"udp-high")
        self.assertEqual(classify(packet("8.8.8.8",12050,17),True,udp=False),"deny-udp-high")
        self.assertEqual(classify(packet("192.168.10.8",12050,17),True),"deny-private")
        self.assertEqual(classify(packet("8.8.8.8",12050,17),False),"deny-offline")

    def test_public_internet_gate(self):
        def packet(addr,port,proto=6,source=43000):
            return (bytes(12)+b"\x08\0\x45"+bytes(8)+bytes([proto,0,0,10,0,2,15])+
                    socket.inet_aton(addr)+struct.pack("!HH",source,port)+bytes(4))
        dns=bytes(5)+b"\1"+bytes(6)+b"\x07example\x03com\0\0\1\0\1"
        def opened(frame):
            return classify(frame,True,full_internet=True)
        for frame,kind in [(packet("10.0.2.3",53,17)+dns,"dns-extra"),
                           (packet("10.0.2.3",53),"dns-tcp"),
                           (packet("8.8.8.8",53,17),"udp-extra"),
                           (packet("8.8.8.8",853),"tcp-extra"),
                           (packet("8.8.8.8",65535),"tcp-extra"),
                           (packet("8.8.8.8",0,1),"icmp")]:
            self.assertTrue(classify(frame,True).startswith("deny-"))
            self.assertEqual(opened(frame),kind)
            self.assertEqual(classify(frame,False,full_internet=True),"deny-offline")
        for addr in ("127.0.0.1","192.168.0.1","10.0.2.2","10.0.2.3","172.30.0.1",
                     "169.254.169.254","224.0.0.1","255.255.255.255","100.64.0.1","198.18.0.7"):
            self.assertEqual(opened(packet(addr,443)),"deny-private")
        self.assertEqual(opened(packet("8.8.8.8",9339)),"tcp-9339")
        self.assertEqual(opened(packet("8.8.8.8",12050,17)),"udp-high")
        for addr,want in [("8.8.8.8","ip-fragment"),("10.0.2.3","deny-private")]:
            frag=bytearray(packet(addr,53,17))
            frag[21]=1
            self.assertEqual(opened(bytes(frag)),want)
            self.assertEqual(classify(bytes(frag),True),"deny-other")
        frame=bytearray(packet("8.8.8.8",443))
        frame[29]=5
        self.assertEqual(opened(bytes(frame)),"deny-src")

    def test_desktop_game_network_default(self):
        from stream import desktop
        for key in desktop.LABELS:
            expected="internet" if key in ("whpx","armwide","arm64") else "off"
            self.assertEqual(desktop.default_network(key),expected)
        self.assertFalse(desktop.Settings(target="whpx").online)

    def test_network_mode_is_session_only(self):
        from stream import desktop
        s=desktop.Settings(target="whpx",saved=True,cores=8,width=2244,panel_hz=120)
        with tempfile.TemporaryDirectory() as work, patch.object(desktop,"SETTINGS",Path(work)/"prefs.json"):
            for name,expected in [("game",(True,False)),("internet",(True,True)),("off",(False,False))]:
                desktop.select_network(s,name)
                desktop.save_settings(s)
                self.assertEqual((s.online,s.full_internet),expected)
                restored=desktop.restore()
                self.assertEqual((restored.online,restored.full_internet,restored.saved,restored.cores),
                                 (False,False,True,8))
            with self.assertRaises(ValueError):
                desktop.select_network(desktop.Settings(target="whpxscope"),"internet")
            with self.assertRaises(ValueError):
                desktop.Settings(target="whpx",full_internet=True).mode()

    def test_hybrid_cpu_selection(self):
        def cpu(i,core,rank,flags=0):
            return struct.pack("<IIIH6B12x",32,0,i+100,0,i,core,0,0,rank,flags)
        info=cpu(0,0,0)+cpu(1,1,1)+cpu(2,1,1)+cpu(3,3,1)+cpu(4,4,1,2)
        self.assertEqual(performance_mask(info,31,2),14)
        self.assertEqual(performance_mask(info,29,2),12)
        with self.assertRaises(ValueError):
            performance_mask(info,31,3)
        with self.assertRaises(ValueError):
            performance_mask(info,14,2)
        with self.assertRaises(ValueError):
            performance_mask(info[:-1],31,2)

    def test_guest_layer_selection(self):
        layers="\n".join(f"RequestedLayerState{{SurfaceView[{compat.PACKAGE}/.GameApp]{suffix} parentId=0}}"
                         for suffix in ("#3","(BLAST)#4"))
        raw="16666667\n"+"".join(f"0 {1000000000+20000000*i} 0\n" for i in range(24))
        with guest.private_endpoint(5053,"127.0.0.1:5656"), patch("guest.shell",side_effect=[layers,raw,raw]) as cmd:
            tracker=GameFrames()
            self.assertEqual(tracker.read()["game_fps"],50)
            self.assertIn("(BLAST)#4",cmd.call_args.args[0])
            self.assertEqual(tracker.read(),{})
        with patch("guest.shell") as cmd:
            self.assertEqual(GameFrames().read(),{})
            cmd.assert_not_called()

    def test_layer_buckets(self):
        data=json.loads((ROOT/"results/arm64-timestats.json").read_text())
        for layers in data.values():
            for layer in layers:
                bins=layer["present2present"]
                self.assertEqual(bins["bucket_ms"],percentiles(bins["counts"]))
                self.assertGreater(layer["totalFrames"],0)

    def test_tcp_bytes(self):
        if sys.platform!="win32":
            self.skipTest("SIO_TCP_INFO needs Windows")
        a,b=socket.socketpair()
        with a,b:
            a.sendall(b"x"*512)
            b.recv(512)
            self.assertGreaterEqual(tcp_counters(a)["tcp_sent_bytes"],512)

    def test_qemu_sound(self):
        block=b"RIFF"+bytes(4)+b"WAVEfmt "+struct.pack("<IHHIIHH",16,1,2,48000,192000,4,16)+b"data"+bytes(4)
        self.assertTrue(pcm_header(block))
        self.assertFalse(pcm_header(block[:-1]))
        self.assertFalse(pcm_header(block.replace(b"RIFF",b"JUNK")))
        if sys.platform=="win32":
            with Window(True) as cap:
                with open(cap.pipe,"wb",buffering=0) as writer:
                    writer.write(block+b"\x05"*4096)
                    self.assertEqual(cap.sound.get(timeout=2),b"\x05"*4096)

    def test_rate_recovery(self):
        state=Feedback(MODE)
        congested={"encoded":37,"ack_ms":{"p90_ms":89},"skipped":23,"buffer":6000}
        healthy={"encoded":60,"ack_ms":{"p90_ms":10},"skipped":0,"buffer":0}
        self.assertEqual(state.observe(congested),8)
        self.assertEqual(state.observe(congested),6)
        for _ in range(10):
            state.observe(congested)
        self.assertEqual(state.rate,4)
        for _ in range(25):
            state.observe(healthy)
        self.assertEqual(state.rate,8)

    def test_motion(self):
        state=Pointers()
        for packet in [event(0,0,31),event(5,1,31,2),event(2,0,2,31),event(6,0,2,31)]:
            state.update(packet)
        self.assertEqual(state.ids,{31})
        state.update(event(1,0,31))
        self.assertFalse(state.ids)
        state.update(event(0,0,7))
        state.update(CANCEL)
        self.assertFalse(state.ids)
        state.update(event(0,0,1))
        state.update(event(3,0,1))
        self.assertFalse(state.ids)

    def test_malformed(self):
        state=Pointers()
        for packet in [b"", b"\1", event(0,1,0),event(0,0,32),event(0,0,1,1),
                       event(0,0,1)[:-1],event(2,0,4),event(1,0,1),event(5,1,0,1)]:
            with self.assertRaises(ValueError):
                state.update(packet)
        state.update(event(0,0,2))
        for packet in [event(0,0,2),event(1,0,3),event(5,1,3,7),event(2,0,1,2),event(6,0,2)]:
            with self.assertRaises(ValueError):
                state.update(packet)
        self.assertEqual(state.ids,{2})

    def test_private(self):
        for ip in ["127.0.0.1","172.16.0.1","172.31.0.1","10.3.2.1","192.168.10.3"]:
            self.assertTrue(private(ip))
        for ip in ["0.0.0.0","172.32.0.1","192.169.0.2","::1","8.8.8.8","localhost","172.16.0.335"]:
            self.assertFalse(private(ip))

    def test_credit_and_cancel(self):
        host=Server(None,None,MODE,(None,None,None),None)
        writer=Mock()
        writer.is_closing.return_value=False
        host.link=link=Link(host,writer)
        for _ in range(MODE.window):
            self.assertTrue(link.credit.acquire(False))
            link.publish(b"frame",1.3,True,0)
        self.assertFalse(link.credit.acquire(False))
        with self.assertRaises(ValueError):
            link.receive(b"R",struct.pack("!I",2))
        link.receive(b"R",struct.pack("!I",1))
        self.assertTrue(link.credit.acquire(False))
        self.assertEqual(len(link.pending),MODE.window-1)
        link.receive(b"I",event(0,0,3))
        self.assertEqual(link.status.touches,1)
        link.end()
        self.assertIsNone(host.link)
        self.assertEqual(host.touch.get_nowait(),CANCEL)
        self.assertTrue(host.touch.empty())

    def test_rfb(self):
        with socket.socket() as sock:
            screen=Display()
            self.addCleanup(screen.close)
            sock.settimeout(3)
            sock.connect(("127.0.0.1",screen.port))
            sock.sendall(b"RFB 003.008\n\x01\x01"+bytes(4)+struct.pack("!HH16xI",2,1,0))
            screen.accept()
            with screen.video() as (frames,buf):
                next(frames)
                sock.sendall(struct.pack("!BBHHHHHi",0,0,1,1,0,1,1,0)+b"ABCD")
                item=screen.frames.get(timeout=2)
                self.assertEqual(item[1],b"\0\0\0\0ABCD")
                sock.sendall(struct.pack("!BBHI",255,1,2,4)+b"abcd")
                self.assertEqual(screen.sound.get(timeout=2),b"abcd")
                self.assertIsNone(next(frames))
            with screen.video() as (frames,buf):
                self.assertEqual(next(frames).seq,0)
                self.assertEqual(buf,b"\0\0\0\0ABCD")
                screen.close()

    def test_signed_client(self):
        source=ROOT/"results/release.json"
        if not source.exists():
            self.skipTest("No signed client measurements")
        data=json.loads(source.read_text())
        self.assertEqual([x["start"] for x in data["sessions"]],["form","automatic"])
        for session in data["sessions"]:
            self.assertEqual(compat.summary(session["actual_present_ns"]),session["surface"])
            self.assertGreater(session["surface"]["presents"],10)
        self.assertTrue(data["mode"]["scope"])
        manual=data["sessions"][-1]["touchscope"]
        self.assertEqual((manual["completed"],manual["missed"]),(5,0))
        self.assertTrue(0<manual["p50_ms"]<=manual["p95_ms"]<=500)
        self.assertGreaterEqual(sum(x["touches"] for x in data["host"]),10)

    def test_scope_config(self):
        self.assertFalse(json.loads(MODE.config())["scope"])
        scope=Mode((48,32),(48,32),0,60,8,"h264",False,scope=True)
        self.assertTrue(json.loads(scope.config())["scope"])

    def test_virtual_display(self):
        display=ROOT/"results/display-arm64-1496.txt"
        if not display.exists():
            self.skipTest("No ARM64 display dump")
        raw=display.read_text()
        self.assertIn("real 1496 x 672",raw)
        self.assertIn("supportedRefreshRates [74.99973]",raw)
        self.assertEqual(raw.count("width=1496, height=672, fps="),1)

    def test_binary_pair(self):
        cases=list((ROOT/"results").glob("bundle-*.json"))
        if not cases:
            self.skipTest("No bundled measurements")
        for path in cases:
            run=json.loads(path.read_text())
            self.assertEqual(compat.summary(run["actual_present_ns"]),run["surface"])
            for name in ("exe","apk","stream_dll"):
                self.assertRegex(run[name+"_sha256"],r"^[a-f0-9]{64}$")
            count=sum(x["touches"] for x in run["host"])
            self.assertGreater(run["host"][-1]["seq"],30)
            if run["target"] in ("armwide","whpx"):
                self.assertFalse(run["mode"]["scope"])
                self.assertEqual(count,0)
                self.assertNotIn("touchscope",run)
                self.assertTrue(any(x.get("game_fps",0)>0 for x in run["host"]))
                self.assertEqual(compat.summary(run["final_present_ns"]),run["final_surface"])
                self.assertGreater(run["final_present_ns"][0],run["actual_present_ns"][-1])
            else:
                self.assertTrue(run["mode"]["scope"])
                self.assertGreaterEqual(count,10)
                self.assertGreater(run["touchscope"]["completed"],0)
                if run.get("input_kind")=="edges":
                    self.assertEqual(count,40)
                    self.assertEqual(run["source_actions"],[0,1]*20)
                    marker=run["touchscope"]
                    self.assertEqual(marker["completed"]+marker["missed"],20)

    def test_guest_motion_and_game_isolation(self):
        samples=ROOT/"results/stream"
        for path in samples.glob("*.json"):
            data=json.loads(path.read_text())
            events=data["input_events"]
            if path.name.startswith("game-"):
                self.assertEqual(events,[])
                self.assertTrue(all(x["touches"]==0 for x in data["host"]))
            if path.name.startswith("marker-wgc-"):
                self.assertEqual([x[6] for x in events[:7]],list("0561053"))
                self.assertIn("ids=4 9",events[1])
                self.assertIn("x=299 y=452",events[0])
                self.assertEqual([x[6] for x in events[7:]],list("01"*30))

    def test_qemu_variants(self):
        import lineage_run as vm
        with patch.object(vm,"sha",side_effect=lambda path:{
            vm.EXE:"399ac9b06da6f18c88759b8bd7cb92e25af2f10f65cea6be2e9856f361726de4",
            vm.FW:"67b319d14dc0d20333950b22df5732c8f1a5d39de22208783341be2f9052d3c0"
        }.get(path,vm.FILES.get(path.name))),patch.object(vm,"overlay",return_value="snapshot=on"), \
                patch.object(vm,"SDL","on"),patch.object(vm,"VIRGL",True):
            cmd=vm.command(54001,pcm=r"\\.\pipe\PixelStream-fake")
            self.assertNotIn("-vnc",cmd)
            self.assertIn("gl=on",cmd[cmd.index("-display")+1])
            self.assertIn("out.frequency=48000",cmd[cmd.index("-audiodev")+1])
            self.assertIn("restrict=on",cmd[cmd.index("-netdev")+1])

    def test_visual_latency(self):
        metrics=ROOT/"results/input-latency.json"
        if not metrics.exists():
            self.skipTest("No latency measurements")
        summary=latency((metrics.parent/"stream").glob("*.json"))
        self.assertEqual(summary,json.loads(metrics.read_text(encoding="utf-8-sig")))
        for entry in summary.values():
            self.assertEqual(entry["verified"]+entry["missed"],60)
            self.assertLessEqual(entry["verified"],entry["completed"])
            self.assertGreater(entry["dispatch_to_pixelcopy"]["p50_ms"],0)
            if "acknowledged" in entry:
                self.assertGreater(entry["acknowledged"],0)
                self.assertGreater(entry["receive_to_ack"]["p50_ms"],entry["receive_to_capture"]["p50_ms"])

    def test_surface_data(self):
        result=ROOT/"results/lineage-frames.json"
        if not result.exists():
            self.skipTest("No game report")
        with result.with_suffix(".csv").open() as f:
            rows=list(csv.DictReader(f))
        for entry in json.loads(result.read_text()):
            ts=[int(r["actual_present_ns"]) for r in rows if r["observation"]==entry["observation"]
                and r["layer"]==entry["layer"]]
            self.assertEqual(len(set(ts)),len(ts))
            self.assertEqual(compat.summary(ts),entry["continuous_window"])

    def test_frozen_intervals(self):
        series=ROOT/"results/stream-intervals.json"
        if not series.exists():
            self.skipTest("No stream report")
        cases=list((series.parent/"stream").glob("*.json"))
        self.assertEqual(report(cases),json.loads(series.read_text(encoding="utf-8-sig")))
        for case in cases:
            data=json.loads(case.read_text())
            groups=host_sessions(case)
            self.assertEqual(len(groups),1+data["forced_disconnects"])
            self.assertEqual(sum(m["intervals"] for m in groups),len(data["host"]))
            self.assertEqual(sum(m["touches_total"] for m in groups),sum(x["touches"] for x in data["host"]))
            self.assertTrue(data["lab"])
            self.assertLessEqual(max(x["outstanding"] for x in data["host"]),data["mode"]["window"])
            if data["mode"]["source"]==[1008,2244]:
                expected=["0","5","6","1","0","5","3"]
                self.assertEqual([x[6] for x in data["input_events"][:7]],expected)
                self.assertIn("ids=4 9",data["input_events"][1])
                self.assertIn("x=448 y=679",data["input_events"][0])


class Handshake(unittest.IsolatedAsyncioTestCase):
    async def test_wrong_and_correct_key(self):
        with tempfile.TemporaryDirectory() as td, patch("stream.pair.LOCAL",Path(td)):
            cfg=credentials(lab=True)
            ctx,token,code=cfg
            self.assertEqual(len(code),43)
            self.assertEqual(base64.urlsafe_b64decode(code+"=")[16:],token)
            client=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client.check_hostname=False
            client.verify_mode=ssl.CERT_NONE
            host=Server(None,None,MODE,cfg,Path(td))
            listener=await asyncio.start_server(host.handle,"127.0.0.1",0,ssl=ctx)
            port=listener.sockets[0].getsockname()[1]
            for key in [bytes(16),token]:
                reader,writer=await asyncio.open_connection("127.0.0.1",port,ssl=client)
                self.assertEqual(writer.get_extra_info("ssl_object").version(),"TLSv1.3")
                writer.write(MAGIC+key)
                await writer.drain()
                if key!=token:
                    self.assertEqual(await asyncio.wait_for(reader.read(1),2),b"")
                    self.assertIsNone(host.link)
                else:
                    kind,size=struct.unpack("!cI",await asyncio.wait_for(reader.readexactly(5),2))
                    self.assertEqual(kind,b"C")
                    self.assertEqual(await reader.readexactly(size),MODE.config())
                    writer.write(b"B\0\0\0\0P\0\0\0\x0812345678")
                    self.assertEqual(await asyncio.wait_for(reader.readexactly(13),2),b"P\0\0\0\x0812345678")
                writer.close()
                await writer.wait_closed()
            listener.close()
            await listener.wait_closed()
            await asyncio.gather(*host.tasks)
            self.assertFalse(host.busy)


if __name__=="__main__":
    unittest.main()
