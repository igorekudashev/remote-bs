"""Read only Kemu 1.0.0 AVD data. Never execute the installer or unpack its Windows apps."""
import hashlib
import lzma
import mmap
from pathlib import Path
import struct
import zlib

BASE = Path(__file__).resolve().parents[1] / ".local/kemu"
ARCHIVE = BASE / "Kemu-1.0.0.archive"
DIGEST = "4406cee33a8dc9f6c75644357fc34c16f9de4b97a6f444a279fef6f3ba6451f9"
FILES = ("advancedFeatures.ini", "build.prop", "encryptionkey.img", "kernel-ranchu",
         "kernel_cmdline.txt", "ramdisk.img", "system.img", "userdata.img", "VerifiedBootParams.textproto")


def block(m, pos):
    crc, n, compressed = struct.unpack_from("<IQB", m, pos)
    if not compressed or crc != zlib.crc32(m[pos+4:pos+13]):
        raise ValueError("Invalid metadata")
    pos += 13
    buf = bytearray()
    while n:
        k = min(4096, n-4)
        chunk = m[pos+4:pos+4+k]
        if k <= 0 or zlib.crc32(chunk) != int.from_bytes(m[pos:pos+4], "little"):
            raise ValueError("Invalid metadata checksum")
        buf.extend(chunk)
        n -= k+4
        pos += k+4
    if buf[:5] != bytes.fromhex("5d00002000"):
        raise ValueError("Unsupported LZMA1 settings")
    decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[
        dict(id=lzma.FILTER_LZMA1, dict_size=2**21)])
    return decoder.decompress(buf[5:]), pos


def unpack(destination):
    with ARCHIVE.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        if hashlib.sha256(m).hexdigest() != DIGEST:
            raise ValueError("Expected the pinned Kemu v1.0.0 x64 release")
        # Layout specific to this one Inno 7 solid archive.
        names, pos = block(m, m.find(bytes.fromhex("648e8362eb6d"), 0x30e181d7))
        table, _ = block(m, pos)
        cursor = 0
        for name in FILES:
            cursor = names.index(("{app}\\system-img\\" + name).encode("utf-16le"), cursor)
        if len(table) != 427 * 89 or m[1360384:1360389] != b"zlb\x1a\x20":
            raise ValueError("Unexpected archive layout")
        decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[
            dict(id=lzma.FILTER_LZMA2, dict_size=2**28)])
        pos = 1360389
        consumed = 0
        destination.mkdir(exist_ok=True, parents=True)
        for j, name in enumerate(FILES, 418):
            start, size, _, expected = struct.unpack_from("<QQQ32s", table, j*89+16)
            digest = hashlib.sha256()
            target = destination / (name + ".part")
            with target.open("wb") as out:
                while consumed < start+size:
                    segment = b""
                    if decoder.needs_input:
                        segment = m[pos:min(0x30e181d7, pos+1048576)]
                        if not segment:
                            raise ValueError("Truncated solid block")
                        pos += len(segment)
                    data = decoder.decompress(segment, max_length=min(start+size-consumed, 2**22))
                    if consumed+len(data) > start:
                        portion = data[max(0,start-consumed):]
                        out.write(portion)
                        digest.update(portion)
                    consumed += len(data)
            if digest.digest() != expected or target.stat().st_size != size:
                raise ValueError("AVD file checksum mismatch for " + name)
            target.replace(destination / name)
            print(name, size, digest.hexdigest(), flush=True)


if __name__ == "__main__":
    unpack(BASE / "image")
