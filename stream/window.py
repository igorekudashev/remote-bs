"""Only audio crosses this local pipe. WGC supplies frames on the encoder thread."""
import ctypes as c
from queue import Queue, Empty
import secrets
import struct
import threading
from types import SimpleNamespace
from stream.rfb import latest


def pcm_header(buf):
    return (len(buf)>=44 and buf[:4]==b"RIFF" and buf[8:16]==b"WAVEfmt " and buf[36:40]==b"data"
            and struct.unpack_from("<IHHIIHH",buf,16)==(16,1,2,48000,192000,4,16))


class Window:
    port = None
    window_pid = None
    error = None

    def __init__(self,audio=True):
        self.done=threading.Event()
        self.stopped=threading.Event()
        self.sound=Queue(4)
        self.pipe=None
        self.thread=None
        self.audio_capable=False
        if not audio:
            return
        self.pipe=r"\\.\pipe\PixelStream-"+secrets.token_hex(16)
        lib=c.WinDLL("kernel32",use_last_error=True)
        self.lib=lib
        create=lib.CreateNamedPipeW
        create.argtypes=[c.c_wchar_p,c.c_uint,c.c_uint,c.c_uint,c.c_uint,c.c_uint,c.c_uint,c.c_void_p]
        create.restype=c.c_void_p
        # First instance, inbound byte stream, nonblocking, reject remote clients.
        self.handle=c.c_void_p(create(self.pipe,0x80001,9,1,0,32768,0,None))
        if self.handle.value==c.c_void_p(-1).value:
            raise c.WinError(c.get_last_error())
        self.thread=threading.Thread(target=self.worker,name="VM audio",daemon=True)
        self.thread.start()

    def worker(self):
        try:
            while not self.done.is_set() and not self.lib.ConnectNamedPipe(self.handle,None):
                err=c.get_last_error()
                if err==535:
                    break
                if err!=536:
                    raise c.WinError(err)
                self.done.wait(.01)
            buff=c.create_string_buffer(8192)
            offset=c.c_uint()
            hold=bytearray()
            while not self.done.is_set():
                if not self.lib.ReadFile(self.handle,buff,len(buff),c.byref(offset),None):
                    err=c.get_last_error()
                    if err in (109,233):
                        return
                    if err!=232:
                        raise c.WinError(err)
                    self.done.wait(.002)
                    continue
                if not offset.value:
                    self.done.wait(.002)
                    continue
                hold.extend(buff.raw[:offset.value])
                if not self.audio_capable:
                    if len(hold)<44:
                        continue
                    if not pcm_header(hold):
                        raise RuntimeError("Unexpected QEMU audio header")
                    del hold[:44]
                    self.audio_capable=True
                # Keep the pipe's PCM write together, even when it spans two 10 ms chunks.
                length=len(hold)&~3
                if length:
                    latest(self.sound,bytes(hold[:length]))
                    del hold[:length]
        except Exception as exc:
            self.error=exc
        finally:
            self.lib.CloseHandle(self.handle)

    def audio(self):
        while not self.stopped.is_set():
            if self.error:
                raise self.error
            try:
                yield SimpleNamespace(audio=self.sound.get(timeout=.25))
            except Empty:
                continue

    def close(self):
        self.stopped.set()

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.close()
        self.done.set()
        if self.thread:
            self.thread.join(2)
