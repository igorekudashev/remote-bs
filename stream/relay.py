"""One pipe to the private Android guest. MotionEvent snapshots are serialized in big endian."""
from contextlib import contextmanager, suppress
import queue
import secrets
import subprocess as sp
import threading
import time
import guest
from sdk import LOCAL

CANCEL = b"\3\0\0"
MOVE_RATES=(0,75,90,120)


class MotionWriter:
    """Keep the freshest complete MOVE snapshot. Never delay a change in contact count."""
    def __init__(self, pipe, hz=0):
        if hz not in MOVE_RATES:
            raise ValueError("Unsupported MOVE rate")
        self.pipe=pipe
        self.hz=hz
        self.period=1/hz if hz else 0
        self.pending=None
        self.due=0
        self.moves=self.merged=self.edges=0

    def write(self, packet, now):
        if self.pipe.write(packet)!=len(packet):
            raise OSError("Short write to ADB")
        self.pipe.flush()
        if packet[0]==2:
            self.moves+=1
            self.due=now+self.period
        else:
            self.edges+=1
            self.due=0

    def flush_move(self, now):
        if self.pending is not None:
            self.write(self.pending,now)
            self.pending=None

    def accept(self, packet, now):
        if packet[0]==2:
            if self.pending is not None:
                self.merged+=1
            self.pending=packet
            if now>=self.due:
                self.flush_move(now)
            return
        if packet[0]==3:
            self.pending=None
        else:
            self.flush_move(now)
        self.write(packet,now)

    def run(self, source):
        while True:
            try:
                timeout=max(0,self.due-time.perf_counter()) if self.pending is not None else None
                packet=source.get(timeout=timeout)
            except queue.Empty:
                self.flush_move(time.perf_counter())
                continue
            if packet is None:
                return
            self.accept(packet,time.perf_counter())


def wire(data):
    # Windows adb shell reads its stdin as text. Ctrl-Z truncates a binary
    # coordinate and CR/LF may be translated even with a non-PTY remote shell.
    return data.hex().encode("ascii")


class Pointers:
    def __init__(self):
        self.ids = set()

    def update(self, packet):
        if len(packet) < 3:
            raise ValueError("Truncated touch")
        action, index, n = packet[:3]
        if packet == CANCEL:
            self.ids.clear()
            return
        if not 1 <= n <= 10 or len(packet) != 3+5*n or index >= n:
            raise ValueError("Invalid pointer count")
        ids = packet[3::5]
        current = set(ids)
        if max(ids) > 31 or len(current) != n or (index and action not in (5, 6)):
            raise ValueError("Invalid pointer ids")
        old, finger = self.ids, ids[index]
        valid = (action == 0 and n == 1 and not old or
                 action == 5 and n > 1 and current-{finger} == old or
                 action in (2, 3) and current == old or
                 action == 1 and n == 1 and current == old or
                 action == 6 and n > 1 and current == old)
        if not valid:
            raise ValueError("Out of sync motion")
        self.ids = set() if action == 3 else current-{finger} if action in (1, 6) else current


class RecoveringInput:
    """One writer. A failed transfer discards the rest of that gesture, never replays input."""
    def __init__(self):
        self.pipe=None
        self.lock=threading.Lock()
        self.stale=True
        self.restarts=0
        self.discarded=0
        self.ready=threading.Event()
        self.stop=threading.Event()
        self.broken=threading.Event()

    def attach(self, pipe):
        with self.lock:
            self.pipe=pipe
            self.broken.clear()
            self.stale=True
            self.ready.set()

    def detach(self):
        with self.lock:
            self.pipe=None
            self.stale=True

    def write(self, packet):
        with self.lock:
            if self.pipe is None or self.stale and packet[0]!=0:
                if packet!=CANCEL:
                    self.discarded+=1
                return len(packet)
            try:
                data=wire(packet)
                if self.pipe.write(data)!=len(data):
                    raise OSError("Short motion write")
                self.stale=packet[0] in (1,3)
            except (OSError,ValueError):
                self.discarded+=1
                self.stale=True
                self.pipe=None
                self.broken.set()
            return len(packet)

    def flush(self):
        pass  # The ADB writer is an unbuffered FileIO.

    def supervise(self,command,env,log):
        while not self.stop.is_set():
            child=None
            try:
                child=sp.Popen(command,env=env,stdin=sp.PIPE,stdout=sp.PIPE,stderr=log,
                               bufsize=0,creationflags=sp.CREATE_NO_WINDOW)
                status=queue.Queue()
                def greeting(p=child,q=status):
                    with suppress(OSError,ValueError):
                        q.put(p.stdout.readline(80).strip())
                threading.Thread(target=greeting,daemon=True).start()
                deadline=time.monotonic()+22
                while not self.stop.is_set():
                    try:
                        if status.get(timeout=.1)!=b"READY":
                            raise OSError("Input relay failed startup")
                        self.attach(child.stdin)
                        break
                    except queue.Empty:
                        if time.monotonic()>=deadline:
                            raise TimeoutError("Input relay greeting timed out")
                while not self.stop.is_set() and not self.broken.wait(.1) and child.poll() is None:
                    continue
            except OSError as exc:
                log.write((type(exc).__name__+"\n").encode())
            finally:
                self.detach()
                if child:
                    with suppress(OSError,ValueError):
                        child.stdin.write(wire(CANCEL))
                    with suppress(OSError,ValueError):
                        child.stdin.close()
                    try:
                        child.wait(timeout=2)
                    except sp.TimeoutExpired:
                        child.terminate()
                        child.wait(timeout=3)
                    child.stdout.close()
            if not self.stop.is_set():
                self.restarts+=1
                code=child.returncode if child else None
                log.write(f"restart={self.restarts} exit={code} discarded={self.discarded}\n".encode())
                self.stop.wait(min(2,.1*self.restarts))


@contextmanager
def open_relay(width, height, logdir):
    server, serial = guest._target.get()
    if (server, serial) not in ((5049, "emulator-5582"), *guest.LOCAL_LAYERS):
        raise ValueError("Not a local streaming guest")
    path = "/data/local/tmp/stream-" + secrets.token_hex(10) + ".jar"
    guest.adb("push", LOCAL/"stream/touch.jar", path)
    try:
        guest.shell("chmod 444 " + path)
        command = f"CLASSPATH={path} exec app_process / dev.local.relay.TouchRelay {width} {height} hex"
        args=[guest.ADB, "-P", str(server), "-s", serial, "shell", "-T", "-e", "none", command]
        relay=RecoveringInput()
        relay.jar_path=path
        with (logdir/"relay.log").open("ab",buffering=0) as log:
            worker=threading.Thread(target=relay.supervise,args=(args,guest.environment(),log),daemon=True)
            worker.start()
            try:
                if not relay.ready.wait(25):
                    raise RuntimeError("Input relay unavailable, see relay.log")
                yield relay
            finally:
                relay.stop.set()
                worker.join(7)
    finally:
        guest.shell("rm -f " + path, check=False)
