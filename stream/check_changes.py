"""GPU regression test. The marker-only DLL gets synthetic BGRA data, never a desktop window."""
import ctypes as c
import json
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tools"),str(ROOT)]
from measure import quantiles
from stream.video import Encoder


def verify(width,height):
    enc=Encoder((width,height),(width,height),0,120,12,"hevc",measure=True)
    try:
        test=enc.dll.probe_change
        test.argtypes=[c.c_void_p,c.c_void_p,c.c_uint,c.c_int]
        test.restype=c.c_int
        frame=(c.c_ubyte*(width*height*4))()
        def check(expected,force=False):
            start=time.perf_counter()
            status=test(enc.handle,frame,len(frame),force)
            ms=1000*(time.perf_counter()-start)
            if status<0:
                raise RuntimeError(enc.dll.last_error().decode())
            if status!=int(expected):
                raise AssertionError((expected,status))
            return ms
        check(True)
        check(False)
        check(True,True)
        check(False)
        spots=[0, width-1, width*height//2+width//2, width*(height-1),width*height-1]
        for i in spots:
            frame[i*4+3]=255
            check(False)
            for channel in range(3):
                for value in (1,254,255,0):
                    frame[i*4+channel]=value
                    check(True)
                    check(False)
        same=[]
        different=[]
        for n in range(220):
            a=check(False)
            frame[0]^=1
            b=check(True)
            if n>=20:
                same.append(a)
                different.append(b)
        c.memset(frame,255,len(frame))
        check(True)
        check(False)
        return dict(width=width,height=height,single_channel_transitions=len(spots)*12,
                    iterations=len(same),upload_and_equal_ms=quantiles(same),
                    upload_and_different_ms=quantiles(different))
    finally:
        enc.close()


if __name__=="__main__":
    print(json.dumps([verify(*s) for s in [(1122,504),(1280,720),(1496,672)]],indent=2))
