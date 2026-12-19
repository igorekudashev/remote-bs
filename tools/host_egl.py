"""Identify the actual desktop graphics drivers exported by the local QEMU EGL libraries."""
import ctypes as c
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
P, I = c.c_void_p, c.c_int


def inspect(directory):
    def bind(lib, name, result, *parameters):
        fn = getattr(lib,name)
        fn.restype = result
        fn.argtypes = list(parameters)
        return fn

    def attrs(*items):
        return (I*(len(items)+1))(*items,0x3038)

    with os.add_dll_directory(str(directory)):
        gl = c.WinDLL(str(directory/"libGLESv2.dll"))
        egl = c.WinDLL(str(directory/"libEGL.dll"))
        d = bind(egl,"eglGetDisplay",P,P)(None)
        if not d or not bind(egl,"eglInitialize",I,P,P,P)(d,None,None):
            raise RuntimeError("Display unavailable")
        try:
            config, n = P(), I()
            choose = bind(egl,"eglChooseConfig",I,P,P,P,I,P)
            if not choose(d,attrs(0x3033,1,0x3040,64,0x3024,8,0x3023,8,0x3022,8),c.byref(config),1,c.byref(n)) or not n.value:
                raise RuntimeError("No GLES 3 pbuffer configuration")
            ctx = bind(egl,"eglCreateContext",P,P,P,P,P)(d,config,None,attrs(0x3098,3))
            surf = bind(egl,"eglCreatePbufferSurface",P,P,P,P)(d,config,attrs(0x3057,8,0x3056,8))
            current = bind(egl,"eglMakeCurrent",I,P,P,P,P)
            if not ctx or not surf or not current(d,surf,surf,ctx):
                raise RuntimeError("Cannot create GLES 3 context")
            get = bind(gl,"glGetString",c.c_char_p,I)
            print(get(0x1f02).decode(),get(0x1f01).decode(),flush=True)
            current(d,None,None,None)
            bind(egl,"eglDestroySurface",I,P,P)(d,surf)
            bind(egl,"eglDestroyContext",I,P,P)(d,ctx)
        finally:
            bind(egl,"eglTerminate",I,P)(d)


if __name__=="__main__":
    if len(sys.argv)>1:
        os.environ["ANGLE_DEFAULT_PLATFORM"]=sys.argv[1]
    inspect(ROOT/".local/bliss/qemu")
