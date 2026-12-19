"""Check live NVENC rate changes with deterministic high-entropy input, without a network."""
import json
from pathlib import Path
import random
import sys
import time
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/"tools")]
from stream.video import Encoder,CODECS
from measure import quantiles


def run(full=False):
    size=(1496,672)
    rng=random.Random(3)
    area = size[1] if full else 64
    noise=[bytearray(rng.randbytes(4*size[0]*area)) + bytearray(4*size[0]*(size[1]-area)) for _ in range(10)]
    rows=[]
    for codec in CODECS:
        enc=Encoder(size,size,0,120,18,codec)
        try:
            for rate in (18,9,6,12,18):
                start=time.perf_counter()
                if enc.rate!=rate:
                    enc.bitrate(rate)
                reconfigure=(time.perf_counter()-start)*1000
                total=0
                times=[]
                for i in range(120):
                    start=time.perf_counter()
                    total+=len(enc.encode(noise[i%len(noise)]))
                    times.append((time.perf_counter()-start)*1000)
                data=dict(codec=codec,mbps=rate,bytes_120_frames=total,change_ms=round(reconfigure,4),**quantiles(times))
                rows.append(data)
                print(data,flush=True)
        finally:
            enc.close()
    file="nvenc-live.json" if full else "nvenc-live-strip.json"
    (ROOT/"results"/file).write_text(json.dumps(rows,indent=2)+"\n")


if __name__=="__main__":
    run("--full" in sys.argv)
