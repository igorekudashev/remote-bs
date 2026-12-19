"""Receive the dedicated QEMU display and guest-only audio. No VNC server or input on the LAN."""
from contextlib import contextmanager, suppress
from queue import Queue, Empty, Full
import socket
import struct
import threading
import time
from types import SimpleNamespace


def latest(q, value):
    while True:
        try:
            q.put_nowait(value)
            return
        except Full:
            with suppress(Empty):
                q.get_nowait()


class Display:
    def __init__(self):
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.listener.listen(1)
        self.listener.settimeout(15)
        self.s = None
        self.stop = threading.Event()
        self.connected = threading.Event()
        self.window_pid = None
        self.sound = Queue(4)
        self.frames = Queue(1)
        self.error = None
        self.audio_capable = False
        self.size = None
        self.thread = None

    def close(self):
        self.stop.set()
        self.listener.close()
        if self.s is not None:
            with suppress(OSError):
                self.s.shutdown(socket.SHUT_RDWR)
            self.s.close()
        if self.thread:
            self.thread.join(timeout=3)

    def recv(self, n):
        if not 0 <= n <= 4096*4096*4:
            raise ValueError("Invalid RFB message size")
        data = bytearray(n)
        view = memoryview(data)
        while view:
            count = self.s.recv_into(view)
            if not count:
                raise EOFError("Guest display closed")
            view = view[count:]
        return data

    def unpack(self, fmt):
        return struct.unpack("!" + fmt, self.recv(struct.calcsize("!" + fmt)))

    def accept(self):
        self.s, _ = self.listener.accept()
        self.listener.close()
        self.s.settimeout(10)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.recv(12) != b"RFB 003.008\n":
            raise ValueError("Unsupported QEMU display")
        self.s.sendall(b"RFB 003.008\n")
        if 1 not in self.recv(self.recv(1)[0]):
            raise ValueError("Unexpected RFB negotiation")
        self.s.sendall(b"\x01")
        if self.unpack("I")[0]:
            raise RuntimeError("Display connection failed")
        self.s.sendall(b"\x01")
        w, h, name = self.unpack("HH16xI")
        self.resize(w, h)
        self.recv(name)
        self.s.sendall(struct.pack("!B3xBBBBHHHBBB3x", 0,32,24,0,1,255,255,255,0,8,16))
        self.s.sendall(struct.pack("!BBHiii", 2,0,3,0,-223,-259))
        self.s.settimeout(None)
        self.thread = threading.Thread(target=self.worker, name="QEMU display", daemon=True)
        self.thread.start()

    def resize(self, w, h):
        if not 1 <= w <= 4096 or not 1 <= h <= 4096:
            raise ValueError("Invalid guest display")
        self.size = (w, h)
        self.pixels = bytearray(w*h*4)

    def worker(self):
        try:
            self.read_updates()
        except Exception as exc:
            if not self.stop.is_set():
                self.error = exc
                print("QEMU display error:", exc, flush=True)
        finally:
            self.stop.set()

    def read_updates(self):
        seq = 0
        request = True
        full = True
        while not self.stop.is_set():
            if request:
                self.s.sendall(struct.pack("!BBHHHH", 3, 0 if full else 1, 0,0,*self.size))
                request = full = False
            msg = self.recv(1)[0]
            if msg == 0:
                changed = False
                request = True
                for _ in range(self.unpack("xH")[0]):
                    x, y, w, h, enc = self.unpack("HHHHi")
                    if enc == -223:
                        self.resize(w, h)
                        full = True
                    elif enc == -259:
                        self.audio_capable = True
                        self.s.sendall(struct.pack("!BBHBBI",255,1,2,3,2,48000) + b"\xff\x01\0\0")
                    elif enc == 0:
                        if x+w > self.size[0] or y+h > self.size[1]:
                            raise ValueError("Rectangle outside frame")
                        data = self.recv(w*h*4)
                        stride = self.size[0]*4
                        if w == self.size[0]:
                            self.pixels[y*stride:(y+h)*stride] = data
                        else:
                            for line in range(h):
                                pos = (y+line)*stride+x*4
                                self.pixels[pos:pos+w*4] = data[line*w*4:(line+1)*w*4]
                        changed = True
                    else:
                        raise ValueError("Unsupported encoding " + str(enc))
                if changed:
                    seq += 1
                    if self.connected.is_set() and self.window_pid is None:
                        latest(self.frames, (seq, self.pixels.copy()))
            elif msg == 255:
                sub, op = self.unpack("BH")
                if sub != 1 or op > 2:
                    raise ValueError("Unexpected RFB extension")
                if op == 2:
                    data = self.recv(self.unpack("I")[0])
                    if self.connected.is_set():
                        latest(self.sound, bytes(data))
            elif msg == 3:
                self.recv(self.unpack("3xI")[0])
            elif msg != 2:
                raise ValueError("Unexpected RFB message " + str(msg))

    @contextmanager
    def video(self):
        buf = self.pixels.copy()
        def stream():
            while not self.stop.is_set():
                try:
                    seq, pixels = self.frames.get(timeout=.25)
                except Empty:
                    yield None
                    continue
                if len(buf) != len(pixels):
                    raise RuntimeError("Guest changed resolution")
                buf[:] = pixels
                yield SimpleNamespace(seq=seq)
        self.connected.set()
        try:
            latest(self.frames, (0, self.pixels.copy()))
            yield stream(), buf
        finally:
            self.connected.clear()

    def audio(self):
        while not self.stop.is_set():
            try:
                yield SimpleNamespace(audio=self.sound.get(timeout=.25))
            except Empty:
                continue
