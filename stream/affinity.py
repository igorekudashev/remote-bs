"""Select the fastest available core class for a dedicated QEMU child on Windows."""
import ctypes as c
import struct


def performance_mask(data, allowed, minimum):
    offset = 0
    classes = {}
    while offset < len(data):
        size, kind = struct.unpack_from("<II", data, offset)
        if size < 8 or offset + size > len(data):
            raise ValueError("Invalid processor set")
        if kind == 0:
            if size < 20:
                raise ValueError("Short processor set")
            group, logical, core, _, _, efficiency, flags = struct.unpack_from("<H6B", data, offset+12)
            if group:
                raise ValueError("Multiple processor groups are not supported by this experiment")
            if allowed & (1 << logical) and not (flags & 2 and not flags & 4):
                classes.setdefault(efficiency, {})[logical] = core
        offset += size
    if len(classes) < 2:
        raise ValueError("No accessible heterogeneous CPU classes")
    fastest = classes[max(classes)]
    if len(set(fastest.values())) < minimum:
        raise ValueError("Insufficient independent performance cores")
    return sum(1 << logical for logical in fastest)


def pin(child, minimum, *, logical=0):
    if child.poll() is not None:
        raise RuntimeError("VM has exited")
    handle = c.c_void_p(int(child._handle))
    api = c.WinDLL("kernel32", use_last_error=True)
    buf, length = c.create_string_buffer(65536), c.c_uint()
    allowed, system = c.c_size_t(), c.c_size_t()
    if not api.GetSystemCpuSetInformation(buf,len(buf),c.byref(length),handle,0):
        raise c.WinError(c.get_last_error())
    if not api.GetProcessAffinityMask(handle,c.byref(allowed),c.byref(system)):
        raise c.WinError(c.get_last_error())
    mask = performance_mask(buf.raw[:length.value], allowed.value, minimum)
    if mask.bit_count()<logical:
        raise ValueError("Insufficient logical processors in the performance class")
    if not api.SetProcessAffinityMask(handle,c.c_size_t(mask)):
        raise c.WinError(c.get_last_error())
    return hex(mask)


def pin_whpx(child, cores):
    # On a hybrid host a spare SMT thread can cover a vCPU. Leave capacity
    # for the SDL/virgl and device threads, and respect existing CPU limits.
    try:
        return pin(child, max(4,cores-1), logical=cores+2)
    except (OSError,ValueError,AttributeError) as error:
        print("WHPX using the inherited CPU mask:",error,flush=True)
        return None
