"""Local diagnostics. Return null if a driver does not expose a counter."""
import ctypes as c
import asyncio
from contextlib import suppress
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
from measure import quantiles
from stream.layer_timing import slow_frames, timestamps


class Load:
    def __init__(self):
        self.prev = None
        self.nv = None
        self.card = c.c_void_p()
        try:
            dll = c.WinDLL(str(Path(os.environ["SystemRoot"])/"System32/nvml.dll"))
            if dll.nvmlInit_v2() == 0:
                if dll.nvmlDeviceGetHandleByIndex_v2(0, c.byref(self.card)) == 0:
                    self.nv = dll
                else:
                    dll.nvmlShutdown()
        except (OSError, AttributeError):
            pass
        self.read()

    def read(self):
        idle, kernel, user = c.c_ulonglong(), c.c_ulonglong(), c.c_ulonglong()
        cpu = gpu = None
        if c.windll.kernel32.GetSystemTimes(c.byref(idle), c.byref(kernel), c.byref(user)):
            all_ticks = kernel.value + user.value
            if self.prev and all_ticks > self.prev[0]:
                cpu = round(100*(1-(idle.value-self.prev[1])/(all_ticks-self.prev[0])))
            self.prev = all_ticks, idle.value
        if self.nv:
            rates = (c.c_uint * 2)()
            if not self.nv.nvmlDeviceGetUtilizationRates(self.card, c.byref(rates)):
                gpu = rates[0]
        return dict(cpu=cpu, gpu=gpu)

    def close(self):
        if self.nv:
            self.nv.nvmlShutdown()
            self.nv = None


class Stats:
    def __init__(self):
        self.start = time.perf_counter()
        self.cap = self.skipped = self.paced = self.missing = self.audio = self.audible = self.compared = 0
        self.size = self.touches = self.keyframes = 0
        self.capture_restarts = 0
        self.delivery_extra = 0
        self.native_retries = 0
        self.motion = []
        self.encode = []
        self.unchanged = []
        self.ack = []

    def data(self):
        elapsed = time.perf_counter() - self.start
        motion={}
        if self.motion:
            samples=self.motion[:]
            changes,warps,repeated,held,delay=map(sum,zip(*samples))
            motion=dict(motion_slots=len(samples),source_changes=changes,interpolated=warps,
                        source_repeats=repeated,output_repeats=held,motion_hold_us=delay)
        return dict(seconds=round(elapsed, 3), captured=self.cap, encoded=len(self.encode),
                    native_retries=self.native_retries, **motion,
                    capture_fps=round(self.cap/elapsed, 2), encode_fps=round(len(self.encode)/elapsed, 2),
                    skipped=self.skipped, paced=self.paced, seq_gaps=self.missing, encode_ms=quantiles(self.encode),
                    capture_restarts=self.capture_restarts, delivery_extra=self.delivery_extra,
                    compared=self.compared, unchanged=len(self.unchanged), unchanged_ms=quantiles(self.unchanged),
                    ack_ms=quantiles(self.ack), video_mbps=round(8*self.size/1e6/elapsed, 3),
                    audio_bytes=self.audio, nonzero_pcm=self.audible, touches=self.touches, idr=self.keyframes)

class TcpInfo(c.Structure):
    _fields_ = [
        ("state",c.c_uint),("mss",c.c_uint),("connected_ms",c.c_uint64),("timestamps",c.c_ubyte),
        ("rtt",c.c_uint),("min_rtt",c.c_uint),("inflight",c.c_uint),("cwnd",c.c_uint),
        ("sndwnd",c.c_uint),("rcvwnd",c.c_uint),("rcvbuf",c.c_uint),("sent",c.c_uint64),
        ("received",c.c_uint64),("reordered",c.c_uint),("retransmit",c.c_uint),
        ("fast",c.c_uint),("acks",c.c_uint),("timeouts",c.c_uint),("syn",c.c_ubyte)]


def tcp_counters(sock):
    # TCP_INFO_v0, mstcpip.h. Retransmitted bytes are not a packet loss percentage.
    version,info,used=c.c_uint(),TcpInfo(),c.c_uint()
    if sock is None or sock.fileno()<0 or not hasattr(c,"windll"):
        return {}
    ret=c.windll.ws2_32.WSAIoctl(c.c_size_t(sock.fileno()),c.c_uint(0xd8000027),
                c.byref(version),4,c.byref(info),c.sizeof(info),c.byref(used),None,None)
    if ret or used.value<c.sizeof(info):
        return {}
    return dict(tcp_retransmit_bytes=info.retransmit,tcp_sent_bytes=info.sent,
                tcp_inflight_bytes=info.inflight,tcp_timeout_count=info.timeouts)


class LayerService:
    """Keep the local ADB shell open only while the paired viewer requests timing."""
    def __init__(self, path):
        self.path=path
        self.child=None
        self.layer=None

    async def close(self):
        child,self.child=self.child,None
        self.layer=None
        if child is None:
            return
        child.stdin.close()
        try:
            await asyncio.wait_for(child.communicate(),1.5)
        except (OSError,asyncio.TimeoutError):
            with suppress(ProcessLookupError):
                child.terminate()
            await child.communicate()
        finally:
            with suppress(OSError):
                await child.stdin.wait_closed()
            await child.wait()

    async def query(self,layer):
        import guest
        import compat
        server, serial = guest._target.get()
        if ((server, serial) not in guest.GAME_ENDPOINTS or
                not re.fullmatch(r"/data/local/tmp/stream-[a-f0-9]{20}\.jar",self.path) or
                compat.PACKAGE not in layer or "SurfaceView" not in layer or len(layer)>512):
            raise ValueError("Invalid local layer probe")
        if self.child is None or layer!=self.layer:
            await self.close()
            cmd="CLASSPATH="+self.path+" exec app_process / dev.local.relay.LayerProbe "+shlex.quote(layer)
            self.child=await asyncio.create_subprocess_exec(guest.ADB,"-P",str(server),"-s",serial,
                "shell","-T","-e","none",cmd,env=guest.environment(),creationflags=subprocess.CREATE_NO_WINDOW,
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,
                limit=32768)
            if (await asyncio.wait_for(self.child.stdout.readline(),12)).strip()!=b"READY":
                raise RuntimeError("Probe unavailable")
            self.layer=layer
        self.child.stdin.write(b"r")
        await self.child.stdin.drain()
        raw=await asyncio.wait_for(self.child.stdout.readuntil(b"END"),3)
        return raw[:-3].decode("ascii")


class GameFrames:
    def __init__(self, record=None):
        self.layer=None
        self.last=0
        self.record=record
        self.slow=[]

    def resolve(self):
        import guest
        import compat
        if guest._target.get() not in guest.LOCAL_LAYERS:
            return False
        if not self.layer:
            layers=guest.shell("dumpsys SurfaceFlinger --list",timeout=4).splitlines()
            candidates=[x for x in map(compat.layer_name,layers)
                        if "SurfaceView" in x and compat.PACKAGE in x]
            self.layer=next((x for x in candidates if "(BLAST)" in x),candidates[-1] if candidates else None)
        return bool(self.layer)

    def read(self):
        import guest
        if not self.resolve():
            return {}
        raw=guest.shell("dumpsys SurfaceFlinger --latency "+shlex.quote(self.layer),timeout=4)
        return self.parse(raw)

    def parse(self,raw):
        import compat
        stamps=compat.present_times(raw)
        if len(stamps)<2:
            self.layer=None
            return {}
        newest=max(stamps)
        if newest<=self.last:
            return {}
        if self.record:
            batch=sorted({s for s in stamps if s>self.last})
            gap=bool(self.last and self.last not in stamps)
            # Use the existing ring. A missing anchor must not produce a fake stall.
            window=[self.last,*batch] if self.last and not gap else batch
            self.slow=[]
            if any(b-a>1_000_000_000//30 for a,b in zip(window,window[1:])):
                frames=timestamps(raw)
                if all(t in frames for t in window):
                    self.slow=slow_frames({t:frames[t] for t in window},include_end=True)
            self.record(batch,gap)
        self.last=newest
        recent=[s for s in stamps if s>=newest-2_000_000_000]
        if len(recent)<2 or max(recent)-min(recent)<250_000_000:
            return {}
        window=compat.summary(recent)
        result=dict(game_fps=window["fps"],game_interval_ms=window["p50_ms"],
                    game_samples=window["presents"],game_span=window["span_s"])
        first=raw.lstrip().partition("\n")[0].strip()
        if first.isdecimal() and 1_000_000<=int(first)<=100_000_000:
            result["sf_period_hz"]=round(1e9/int(first),3)
        return result
