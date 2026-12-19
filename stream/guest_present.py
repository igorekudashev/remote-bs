"""Passively separate guest frame readiness from presentation during a WHPX game."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tools"),str(ROOT),str(ROOT/".local/streamdeps")]
import compat
import guest
from stream.metrics import LayerService
from stream.layer_timing import timestamps, slow_frames
from stream.pixel_present import active
from stream.session_report import read


async def sample(seconds):
    if not 5<=seconds<=180:
        raise ValueError("Choose 5..180 seconds")
    folder=active()
    if not folder.name.startswith("stream-whpx-"):
        raise RuntimeError("Start the WHPX game and enable Pixel Stream diagnostics")
    log=folder/"stream.jsonl"
    with guest.private_endpoint(*guest.WHPX_ENDPOINT):
        if guest.shell("getprop ro.product.device").strip()!="virtio_x86_64":
            raise RuntimeError("Unexpected guest")
        listing=guest.shell("dumpsys SurfaceFlinger --list")
        layers=[compat.layer_name(s) for s in listing.splitlines()
                if compat.PACKAGE in s and "(BLAST)" in s and "SurfaceView" in s and "Background" not in s]
        if len(layers)!=1:
            raise RuntimeError("Expected one game surface")
        service=LayerService(guest.shell("ls /data/local/tmp/stream-*.jar").strip())
        try:
            first=timestamps(await service.query(layers[0]))
            if not first:
                raise RuntimeError("No game frames")
            anchor=latest=max(first)
            samples={anchor:first[anchor]}
            rows=read(log)
            start=len(rows)
            epoch=rows[-1]["epoch"]
            deadline=time.monotonic()+seconds
            while time.monotonic()<deadline:
                await asyncio.sleep(.14)
                batch=timestamps(await service.query(layers[0]))
                if latest not in batch:
                    raise RuntimeError("Gap in SurfaceFlinger history, repeat the measurement")
                samples.update((k,v) for k,v in batch.items() if k>=anchor)
                latest=max(batch)
        finally:
            await service.close()
    rows=read(log)
    if (folder!=active() or len(rows)<=start or rows[-1]["epoch"]!=epoch
            or max(samples)-anchor<seconds*800_000_000):
        raise RuntimeError("Stream changed or insufficient frame history")
    layer=compat.summary(samples)
    gaps=slow_frames(samples)
    output=dict(first=start+1,last=len(rows),layer=layer,guest_slow_frames=gaps)
    path=folder/time.strftime("ready-%H%M%S.json")
    with path.open("x",encoding="utf-8") as file:
        json.dump(output,file)
    print(path.relative_to(ROOT),layer,len(gaps),"intervals above 33.33 ms")


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--seconds",type=int,default=60)
    asyncio.run(sample(cli.parse_args().seconds))
