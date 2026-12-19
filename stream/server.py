"""TLS 1.3, a single authenticated client, bounded frame credit and touch cancellation."""
import asyncio
from collections import deque
from contextlib import suppress
from contextvars import copy_context
from dataclasses import dataclass
import hmac
import json
import queue
import socket
import struct
import threading
import time
import traceback

from boot_timing import mark, MenuEstimate
from stream.frame_trace import FrameTrace, MAX_BYTES
from stream.pair import private
from stream.metrics import Stats, Load, GameFrames, LayerService, tcp_counters
from stream.relay import Pointers, CANCEL, MotionWriter
from stream.video import Encoder, PAUSED

MAGIC = b"PS02"
PORT = 48136
CLIENT_REPORT = struct.Struct("!IIHHHIIIIiIIIIHB")


def decode_report(packet):
    if len(packet)!=CLIENT_REPORT.size:
        raise ValueError("Invalid report size")
    (sample,us,decoded,rendered,drop,d50,d99,rtt,audio,under,p50,p90,p95,p99,hz,flags)=CLIENT_REPORT.unpack(packet)
    if not sample or not us or us>30000000 or flags>55:
        raise ValueError("Invalid receiver interval")
    return dict(sample=sample,dt=us/1e6,decoded=decoded,rendered=rendered,drop=drop,
                decode50=d50/1000,decode99=d99/1000,rtt=rtt/1000,audio=audio,under=under,
                p50=p50/1000,p90=p90/1000,p95=p95/1000,p99=p99/1000,hz=hz/100,
                hw=flags&1,ll=(flags>>1)&1,wifi=(flags>>2)&1,heat=flags>>3)


@dataclass(frozen=True)
class Mode:
    source: tuple
    output: tuple
    turn: int
    fps: int
    mbps: int
    codec: str
    audio: bool = True
    window: int = 4
    scope: bool = False
    changes: bool = False
    menu_changes: bool = False
    motion_ms: int = 0
    track_delivery: bool = False
    native_frames: bool = False

    def config(self, *, focus=False):
        return json.dumps(dict(width=self.output[0], height=self.output[1], fps=self.fps,
                               codec=self.codec, audio=self.audio, scope=self.scope,focus=focus,frame_trace=1)).encode()


class Feedback:
    def __init__(self, mode):
        self.cap = self.rate = mode.mbps
        self.threshold = max(28, 3000/mode.fps)
        self.over = self.good = 0

    def observe(self, sample):
        # Receiver ACK follows MediaCodec input. It measures the whole feedback path.
        if sample["encoded"] < 5:
            return self.rate
        late = sample["ack_ms"].get("p90_ms", 0) > self.threshold
        waiting = sample["skipped"] > max(2, sample["encoded"]*.05)
        self.over = self.over+1 if late and (waiting or sample["buffer"] > 65536) else 0
        self.good = self.good+1 if not waiting and not late else 0
        if self.over >= 2:
            self.rate = max(min(4, self.cap), int(self.rate*.8))
            self.over = 0
        elif self.good >= 5:
            self.rate = min(self.cap, self.rate+max(1,self.cap//10))
            self.good = 0
        return self.rate


class DeliveryWindow:
    """Absorb short reverse-path stalls, then require evidence of TCP progress."""
    def __init__(self, mode, writer):
        self.base = mode.window
        # This is an upper bound on outstanding ACKs, never a playback queue.
        self.burst = max(self.base, min(10, mode.fps // 12))
        self.maximum = max(self.burst, min(30, mode.fps // 4))
        self.byte_limit = min(65536, 3 * mode.mbps * 125000 // mode.fps)
        self.socket = writer.get_extra_info("socket")
        self.lock = threading.Lock()
        self.used = 0
        self.delivered = None
        self.reserved = False
        self.queued = False

    def acquire(self, blocking):
        if blocking:
            raise ValueError("Video credit must never block the capture thread")
        with self.lock:
            self.reserved = False
            if self.used >= self.maximum:
                return False
            if self.used >= self.base and self.queued:
                return False
            if self.used >= self.burst:
                tcp = tcp_counters(self.socket)
                if not tcp or tcp["tcp_inflight_bytes"] > self.byte_limit:
                    return False
                delivered = tcp["tcp_sent_bytes"] - tcp["tcp_inflight_bytes"]
                if delivered <= (self.delivered or 0):
                    return False
                self.delivered = delivered
            self.reserved = self.used >= self.base
            self.used += 1
            return True

    def release(self):
        with self.lock:
            if self.used < 1:
                raise ValueError("Unexpected video credit")
            self.used -= 1
            if self.used < self.burst:
                self.delivered = None


class Link:
    def __init__(self, host, writer):
        self.host = host
        self.writer = writer
        self.credit = (DeliveryWindow(host.mode, writer) if host.mode.track_delivery
                       else threading.BoundedSemaphore(host.mode.window))
        self.pending = deque()
        self.status = Stats()
        self.feedback = Feedback(host.mode)
        self.pointers = Pointers()
        self.active = True
        self.force_idr = True
        self.sequence = 0
        self.details = False
        self.trace = None
        self.window_paused=False
        self.await_down=False
        self.game = {}
        self.menu_since = self.menu_seen = None
        self.menu_estimate = MenuEstimate()
        self.interval = self.response = 0
        self.epoch = 0

    def observe_display(self, now):
        # A stall on the high-refresh display must never be treated as an idle menu.
        hz = self.game.get("sf_period_hz", 0)
        if self.pointers.ids or not 0 < hz <= 80 or not 0 < self.game.get("game_fps", 0) <= 80:
            self.menu_since = self.menu_seen = None
            return
        if self.menu_seen is None or now-self.menu_seen > .5:
            self.menu_since = now
        self.menu_seen = now

    def idle_display(self, now):
        start, seen = self.menu_since, self.menu_seen
        return (start is not None and seen is not None and not self.pointers.ids
                and now-start >= 2.0 and 0 <= now-seen <= .5)

    def send(self, kind, payload):
        if self.active and not self.writer.is_closing():
            self.writer.write(struct.pack("!cI", kind, len(payload)) + payload)

    def publish(self, buf, elapsed, idr, start, motion=None, extra=False):
        if not self.active:
            return
        if not self.sequence:
            mark("first_video_sent")
        self.sequence += 1
        sent = time.perf_counter()
        self.pending.append((self.sequence, sent))
        if self.trace:
            self.trace.publish(self.sequence,start,elapsed,sent)
        self.status.encode.append(elapsed)
        if motion is not None:
            self.status.motion.append(motion)
        self.status.delivery_extra += int(extra)
        self.status.size += len(buf)
        self.status.keyframes += int(idr)
        self.send(b"V", struct.pack("!IIB", self.sequence, round(elapsed*1000), idr) + buf)
        if self.host.mode.track_delivery:
            self.credit.queued = self.writer.transport.get_write_buffer_size() > 0

    def pcm(self, buf):
        if self.active and self.writer.transport.get_write_buffer_size() < 65536:
            self.send(b"A", buf)
            self.status.audio += len(buf)
            if buf.strip(b"\0"):
                if not self.status.audible:
                    mark("first_nonzero_pcm_sent")
                self.status.audible += 1

    def receive(self, kind, data):
        if kind == b"R" and len(data) == 4:
            seq, = struct.unpack("!I", data)
            if not self.pending or self.pending[0][0] != seq:
                raise ValueError("Invalid acknowledgement")
            elapsed = (time.perf_counter()-self.pending.popleft()[1])*1000
            self.status.ack.append(elapsed)
            if self.trace:
                self.trace.ack(seq,elapsed)
            if self.host.probe:
                self.host.probe.ack(seq)
            self.credit.release()
        elif kind == b"P" and len(data) == 8:
            self.send(b"P", data)
        elif kind == b"K" and not data:
            self.force_idr = True
        elif kind == b"M" and not data:
            self.details = True
            if self.trace is None:
                self.trace = FrameTrace()
        elif kind == b"J" and self.trace is not None:
            self.trace.write(self.host.logdir,self.epoch,data,self.response,self.sequence)
        elif kind == b"F" and not data and self.host.focus_enabled:
            now=time.monotonic()
            if (self.host.link is not self or self.pointers.ids or self.host.focus_request or self.window_paused
                    or now<self.host.focus_after):
                self.send(b"F",b"\x00")
            else:
                self.host.focus_request=(self,now)
                self.host.focus_after=now+10
        elif kind == b"T" and self.details:
            row=decode_report(data)
            if not self.response < row["sample"] <= self.interval:
                raise ValueError("Unexpected receiver report")
            if row["rendered"]:
                mark("client_report_with_render")
            self.response=row["sample"]
            with (self.host.logdir/"client.jsonl").open("a",encoding="ascii") as output:
                output.write(json.dumps(dict(epoch=self.epoch,**row))+"\n")
        elif kind == b"I":
            self.pointers.update(data)
            self.menu_since = self.menu_seen = None
            if self.window_paused or self.host.focus_request:
                self.await_down=True
                return
            if self.await_down and data[0]!=0:
                return
            self.await_down=False
            if self.host.probe:
                self.host.probe.touch(data[0])
            self.host.touch.put_nowait(data)
            self.status.touches += 1
        else:
            raise ValueError("Unknown packet")

    def window_state(self,paused):
        if self.active and self.host.link is self:
            self.window_paused=paused
            if paused:
                self.host.cancel()
                self.await_down=True

    async def serve(self, reader):
        self.send(b"C", self.host.mode.config(focus=self.host.focus_enabled))
        if await asyncio.wait_for(reader.readexactly(5), 10) != b"B\0\0\0\0":
            raise ValueError("Missing decoder ready")
        self.host.epoch += 1
        self.epoch = self.host.epoch
        self.host.link = self
        while self.active:
            kind, length = struct.unpack("!cI", await asyncio.wait_for(reader.readexactly(5), 4))
            if length > (MAX_BYTES if kind == b"J" and self.trace is not None else 53):
                raise ValueError("Oversized client message")
            self.receive(kind, await asyncio.wait_for(reader.readexactly(length), 1))
            if self.pending and time.perf_counter()-self.pending[0][1] > 1:
                raise TimeoutError("Client stopped processing frames")
            if self.writer.transport.get_write_buffer_size() > 1024*1024:
                raise TimeoutError("Network stalled")

    def end(self):
        if self.active:
            self.active = False
            if self.host.link is self:
                self.host.link = None
                self.host.cancel()
            self.writer.close()


class Server:
    def __init__(self, cap, pipe, mode, credentials, logdir):
        self.cap, self.pipe, self.mode = cap, pipe, mode
        self.ctx, self.token, _ = credentials
        self.logdir = logdir
        self.touch = queue.Queue(maxsize=64)
        self.motion = MotionWriter(pipe)
        self.link = None
        self.busy = False
        self.epoch = 0
        self.stop = threading.Event()
        self.tasks = set()
        self.threads = []
        self.failure = None
        self.probe = None
        self.gate = None
        self.focus_enabled=False
        self.focus_request=None
        self.focus_after=0
        self.layer_interval=.62
        self.log = []
        self.sound_slots = threading.BoundedSemaphore(4)

    def cancel(self):
        while True:
            try:
                self.touch.get_nowait()
            except queue.Empty:
                break
        self.touch.put_nowait(CANCEL)

    def fail(self, exc):
        if not self.stop.is_set():
            traceback.print_exception(exc)
            self.failure = exc
            self.stop.set()
            with suppress(OSError):
                with (self.logdir/"failure.log").open("a",encoding="utf-8") as file:
                    traceback.print_exception(exc,file=file)

    def worker(self, fn):
        def run():
            try:
                fn()
                if not self.stop.is_set():
                    raise RuntimeError(fn.__name__ + " ended unexpectedly")
            except Exception as exc:
                self.fail(exc)
        # call_soon_threadsafe inherits the sender's context for audio/video callbacks.
        worker = threading.Thread(target=copy_context().run, args=(run,), daemon=True, name=fn.__name__)
        self.threads.append(worker)
        worker.start()

    def inputs(self):
        self.motion.run(self.touch)

    def video(self):
        mode = self.mode
        measure = bool(self.probe and getattr(self.cap,"window_pid",None))
        enc = Encoder(mode.source, mode.output, mode.turn, mode.fps, mode.mbps, mode.codec,measure=measure)
        try:
            motion=bool((mode.motion_ms or mode.native_frames) and not measure and getattr(self.cap,"window_pid",None))
            if motion:
                try:
                    enc.prepare_motion(mode.motion_ms)
                except (AttributeError,RuntimeError) as error:
                    print("GPU frame selection unavailable:",error,flush=True)
                    motion=False
            while not self.stop.is_set():
                link = self.link
                if not link:
                    self.stop.wait(.01)
                    continue
                last = None
                due = 0
                deferred = False
                pid = getattr(self.cap,"window_pid",None)
                capture = enc.window(pid) if pid else self.cap.video()
                compare=bool(pid and mode.changes)
                menu_only=bool(pid and mode.menu_changes)
                previous=None
                paused=False
                with capture as (frames, pixels):
                    for frame in frames:
                        if self.stop.is_set() or not link.active:
                            break
                        if frame is None:
                            continue
                        if frame is PAUSED:
                            if not paused:
                                paused=True
                                link.status.capture_restarts+=1
                                self.loop.call_soon_threadsafe(link.window_state,True)
                            continue
                        if paused:
                            paused=False
                            link.force_idr=True
                            self.loop.call_soon_threadsafe(link.window_state,False)
                        now = time.perf_counter()
                        stats = link.status
                        stats.cap += 1
                        if last is not None:
                            stats.missing += max(0, frame.seq - last - 1)
                        last = frame.seq
                        if now < due - .0015:
                            stats.paced += 1
                            continue
                        if not link.credit.acquire(False):
                            stats.skipped += 1
                            continue
                        extra=mode.track_delivery and link.credit.reserved
                        key = link.force_idr
                        link.force_idr = False
                        if enc.rate != link.feedback.rate:
                            enc.bitrate(link.feedback.rate)
                        if self.probe and pixels is not None:
                            self.probe.pixel(pixels, now, enc)
                        changes=compare or (menu_only and link.idle_display(now))
                        if changes:
                            stats.compared += 1
                        refresh=changes and (previous is None or now-previous>=.25)
                        # Only retry a repeat once, when an extra desktop
                        # sample can still fit in this 120 Hz delivery slot.
                        retry=(mode.native_frames and motion and not changes and not key
                               and not deferred and now<=due+.0007)
                        buf = enc.encode(pixels,key,changes=changes,refresh=refresh,retry=retry)
                        ms = (time.perf_counter()-now)*1000
                        if buf is None:
                            link.credit.release()
                            if retry:
                                deferred=True
                                link.status.native_retries+=1
                            else:
                                link.status.unchanged.append(ms)
                            continue
                        deferred=False
                        # Only advance the pacing clock on submission. After an unchanged
                        # image the very next desktop update can carry the game's new frame.
                        previous=now
                        sample=enc.motion_sample() if motion and not changes else None
                        if key and mode.native_frames and not changes:
                            due = now + 1/mode.fps
                        else:
                            due = max(due + 1/mode.fps, now + (.85 if changes else .5)/mode.fps)
                        if measure:
                            self.probe.pixel(None, now, enc)
                        self.loop.call_soon_threadsafe(link.publish, buf, ms, key, now, sample, extra)
                    else:
                        if not self.stop.is_set():
                            raise RuntimeError("Display capture lost")
        finally:
            enc.close()

    def sound(self):
        def deliver(link, data):
            try:
                link.pcm(data)
            finally:
                self.sound_slots.release()
        for packet in self.cap.audio():
            if self.stop.is_set():
                return
            link = self.link
            buf = packet.audio
            if link and buf and len(buf) % 4 == 0 and len(buf) <= 65536 and self.sound_slots.acquire(False):
                self.loop.call_soon_threadsafe(deliver, link, buf)

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        link = None
        try:
            if not private(writer.get_extra_info("peername")[0]) or self.busy or len(self.tasks) > 5:
                return
            data = await asyncio.wait_for(reader.readexactly(20), 3)
            if self.busy or not hmac.compare_digest(data, MAGIC + self.token):
                return
            sock = writer.get_extra_info("socket")
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            writer.transport.set_write_buffer_limits(high=65536, low=16384)
            link = Link(self, writer)
            self.busy = True
            print("TLS client authenticated", flush=True)
            await link.serve(reader)
        except asyncio.CancelledError:
            return
        except (OSError, EOFError, ValueError, queue.Full) as exc:
            if link:
                print("Session ended:", type(exc).__name__, flush=True)
        finally:
            if link:
                link.end()
                self.busy = False
            writer.close()
            with suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(writer.wait_closed(), .5)
            self.tasks.discard(task)

    async def layer_stats(self):
        while not self.stop.is_set():
            link=self.link
            if not link or not link.details or self.mode.scope:
                await asyncio.sleep(.5)
                continue
            def save(stamps,gap,current=link):
                if current.active:
                    self.layer_batch(current,stamps,gap,tracker.slow)
            tracker=GameFrames(save)
            path=getattr(self.pipe,"jar_path",None)
            service=LayerService(path) if path else None
            try:
                while link.active and not self.stop.is_set():
                    start=time.perf_counter()
                    try:
                        if service and (tracker.layer or await asyncio.to_thread(tracker.resolve)):
                            if self.stop.is_set() or not link.active:
                                break
                            raw=await service.query(tracker.layer)
                            link.game=tracker.parse(raw)
                            link.game["game_probe"]="binder"
                        elif not service:
                            link.game=await asyncio.to_thread(tracker.read)
                            link.game["game_probe"]="dumpsys"
                        else:
                            link.game={}
                        if tracker.last:
                            mark("game_present_observed")
                        link.game["game_poll_ms"]=round((time.perf_counter()-start)*1000,3)
                    except Exception as error:
                        link.game={}
                        if service:
                            print("Using dumpsys for layer timing:",type(error).__name__,flush=True)
                            await service.close()
                            service=None
                    if self.mode.menu_changes:
                        link.observe_display(time.perf_counter())
                    # The 63 usable present timestamps cover only 0.525 s at 120 Hz.
                    await asyncio.sleep(max(.1,self.layer_interval-(time.perf_counter()-start)))
            finally:
                if service:
                    await service.close()

    def layer_batch(self,link,stamps,gap,slow=None):
        record=dict(epoch=link.epoch,sample=link.interval,gap=gap,ns=stamps)
        if slow:
            record["slow"]=slow
        with (self.logdir/"layer.jsonl").open("a",encoding="ascii") as output:
            output.write(json.dumps(record)+"\n")

    async def samples(self):
        load = Load()
        try:
            with (self.logdir/"stream.jsonl").open("a", encoding="utf-8") as file:
                while not self.stop.is_set():
                    await asyncio.sleep(1)
                    link = self.link
                    if link is not None:
                        stats, link.status = link.status, Stats()
                        tcp = tcp_counters(link.writer.get_extra_info("socket"))
                        data = dict(**stats.data(), **load.read(), **tcp, **link.game, outstanding=len(link.pending),
                                    buffer=link.writer.transport.get_write_buffer_size(), seq=link.sequence)
                        data["target_mbps"] = link.feedback.observe(data)
                        if link.window_paused:
                            data["window_paused"]=True
                        link.interval+=1
                        data["epoch"]=link.epoch
                        if link.details:
                            data["interval"]=link.interval
                            link.menu_estimate.observe(data)
                            if self.gate:
                                totals=self.gate.counts.copy()
                                data["vm_sent"]=dict(tcp=totals["tcp-9339"],udp=totals["udp-high"],
                                                     blocked=totals["deny-port"]+totals["deny-udp-high"])
                        data["input_restarts"]=getattr(self.pipe,"restarts",0)
                        data["input_discarded"]=getattr(self.pipe,"discarded",0)
                        data["move_hz"]=self.motion.hz
                        data["moves_sent"]=self.motion.moves
                        data["moves_merged"]=self.motion.merged
                        data["input_edges"]=self.motion.edges
                        line = json.dumps(data)
                        self.log.append(data)
                        if len(self.log) > 600:
                            del self.log[:100]
                        file.write(line + "\n")
                        file.flush()
                        link.send(b"S", line.encode())
        finally:
            load.close()

    async def start(self, ip, port=PORT):
        if not private(ip):
            raise ValueError("Bind only to a literal private or loopback IPv4")
        self.loop = asyncio.get_running_loop()
        self.listener = await asyncio.start_server(self.handle, ip, port, ssl=self.ctx, backlog=5, limit=8192,
                                                   ssl_handshake_timeout=3, ssl_shutdown_timeout=.5)
        self.worker(self.inputs)
        self.worker(self.video)
        if self.mode.audio:
            self.worker(self.sound)
        self.samples_task = asyncio.create_task(self.samples())
        self.layer_task = asyncio.create_task(self.layer_stats())
        print(f"TLS 1.3 listening on {ip}:{port}", flush=True)

    async def close(self):
        self.stop.set()
        self.listener.close()
        if self.link:
            self.link.end()
        self.cancel()
        self.touch.put(None)
        self.samples_task.cancel()
        # A Windows subprocess may still be opening its pipes. Let layer_stats
        # leave via its stop condition and await the ADB child's cleanup.
        for task in list(self.tasks):
            task.cancel()
        probe,*_=await asyncio.gather(self.layer_task,self.samples_task,*self.tasks,return_exceptions=True)
        if isinstance(probe,Exception):
            print("Layer timing stopped:",type(probe).__name__,flush=True)
        await self.listener.wait_closed()
        self.cap.close()
        for thread in self.threads:
            await asyncio.to_thread(thread.join, 4)
            if thread.is_alive():
                raise RuntimeError("Worker did not stop: " + thread.name)
        if self.failure:
            raise RuntimeError("Stream failed") from self.failure
