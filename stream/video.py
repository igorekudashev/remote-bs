"""D3D11 conversion, rotation and NVENC. Mapping stays alive until encoding ends."""
import ctypes as c
from contextlib import contextmanager
from types import SimpleNamespace
import sys
import time
from pathlib import Path

LOCAL = (Path(sys.executable).resolve().parents[2] if getattr(sys, "frozen", False)
         else Path(__file__).resolve().parents[1]) / ".local"
CODECS = ("h264", "hevc", "av1")
PAUSED=object()
TRANSIENT=("QEMU SDL window unavailable or minimized","QEMU client size is ",
           "Cannot determine window bounds","Unexpected client area in graphics capture",
           "Window resized during capture:","Dedicated QEMU window was not found")


class Encoder:
    def __init__(self, source, output, turn, fps, mbps, codec, *, measure=False):
        name="window_probe.dll" if measure else "stream.dll"
        self.dll = d = c.CDLL(str(LOCAL / "bin" / name))
        if measure:
            d.marker_green.argtypes=[c.c_void_p]
            d.marker_green.restype=c.c_int
        d.create_stream.argtypes = [c.c_uint] * 8
        d.create_stream.restype = c.c_void_p
        d.encode_frame.argtypes = [c.c_void_p, c.c_void_p, c.c_uint, c.c_int, c.c_int, c.c_void_p, c.c_uint]
        d.encode_frame.restype = c.c_int
        d.destroy_stream.argtypes = [c.c_void_p]
        d.destroy_stream.restype = None
        d.change_rate.argtypes = [c.c_void_p, c.c_uint]
        d.change_rate.restype = c.c_int
        d.last_error.restype = c.c_char_p
        d.attach_guest.argtypes = [c.c_void_p,c.c_uint]
        d.attach_guest.restype = c.c_int
        d.detach_guest.argtypes = [c.c_void_p]
        d.detach_guest.restype = None
        d.wait_guest.argtypes = [c.c_void_p]
        d.wait_guest.restype = c.c_int
        d.encode_guest.argtypes = [c.c_void_p,c.c_int,c.c_int,c.c_void_p,c.c_uint]
        d.encode_guest.restype = c.c_int
        self.out = c.create_string_buffer(4 * 1024**2)
        self.handle = d.create_stream(*source, *output, turn, fps, mbps*1000000, CODECS.index(codec))
        if not self.handle:
            raise RuntimeError(d.last_error().decode())
        self.index = 0
        self.rate = mbps

    def prepare_motion(self, delay_ms):
        if not self.handle or not 0 <= delay_ms <= 8:
            raise ValueError("Invalid motion delay")
        d = self.dll
        d.prepare_motion.argtypes = [c.c_void_p, c.c_uint]
        d.prepare_motion.restype = c.c_int
        d.motion_stats.argtypes = [c.c_void_p, c.POINTER(c.c_uint)]
        d.motion_stats.restype = None
        self.motion = (c.c_uint * 5)()
        if d.prepare_motion(self.handle, delay_ms):
            raise RuntimeError(d.last_error().decode())

    def motion_sample(self):
        self.dll.motion_stats(self.handle, self.motion)
        return tuple(self.motion)

    def bitrate(self, mbps):
        if not self.handle or not 1 <= mbps <= 100:
            raise ValueError("Invalid live encoder or rate")
        if self.dll.change_rate(self.handle, mbps * 1000000):
            raise RuntimeError(self.dll.last_error().decode())
        self.rate = mbps

    def green(self):
        value=self.dll.marker_green(self.handle)
        if value<0:
            raise RuntimeError(self.dll.last_error().decode())
        return value

    def close(self):
        if self.handle:
            self.dll.destroy_stream(self.handle)
            self.handle = None

    @contextmanager
    def window(self,pid):
        def frames():
            seq=0
            delay=.01
            while self.handle:
                if self.dll.attach_guest(self.handle,pid):
                    error=self.dll.last_error().decode()
                else:
                    try:
                        while self.handle:
                            status=self.dll.wait_guest(self.handle)
                            if status<0:
                                error=self.dll.last_error().decode()
                                break
                            if status:
                                delay=.01
                                seq+=1
                                yield SimpleNamespace(seq=seq)
                            else:
                                yield None
                        else:
                            return
                    finally:
                        self.dll.detach_guest(self.handle)
                if not error.startswith(TRANSIENT):
                    raise RuntimeError(error)
                yield PAUSED
                # A single inconsistent DWM bounds sample can recover on the next
                # refresh. Keep retries infrequent while minimized or resized.
                time.sleep(delay)
                delay=min(.25,delay*2)
        iterator=frames()
        try:
            yield iterator,None
        finally:
            iterator.close()

    def encode(self, pixels, idr=False, *, changes=False, refresh=False, retry=False):
        if not self.handle:
            raise RuntimeError("Encoder closed")
        if pixels is None:
            flags=int(idr) | (2 if changes else 0) | (4 if refresh else 0) | (8 if retry else 0)
            size=self.dll.encode_guest(self.handle,self.index,flags,self.out,len(self.out))
            if size==0 and (changes or retry) and not (idr or refresh):
                return None
        else:
            view = c.c_char.from_buffer(pixels)
            size = self.dll.encode_frame(self.handle, c.byref(view), len(pixels), self.index,
                                        idr, self.out, len(self.out))
        if size < 0:
            raise RuntimeError(self.dll.last_error().decode())
        if not size:
            raise RuntimeError("Encoder returned an empty access unit")
        self.index += 1
        return self.out[:size]
