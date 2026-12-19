"""Extract only our control layer and the game SurfaceView from a local SurfaceFlinger timestats dump."""
import argparse
import json
import math
from pathlib import Path
import re


def layer_stats(text):
    blocks=[]
    for layer in text.split("layerName = ")[1:]:
        name=layer.splitlines()[0]
        if not (("SurfaceView" in name and "com.supercell.brawlstars/" in name and "(BLAST)" in name)
                or "dev.local.armprobe/android.app.NativeActivity" in name):
            continue
        data={"layer":name}
        for key in ("totalFrames","droppedFrames","lateAcquireFrames","averageFPS"):
            match=re.search(r"^"+key+r" = ([0-9.]+)",layer,re.M)
            if match:
                data[key]=float(match[1]) if key=="averageFPS" else int(match[1])
        for kind in ("present2present","post2present"):
            row=re.search(r"^"+kind+r" histogram is as below:\s*([^\n]+)",layer,re.M)
            if not row:
                continue
            bins={k:int(n) for k,n in re.findall(r"(\d+)ms=(\d+)",row[1]) if int(n)}
            if not bins:
                continue
            data[kind]={"counts":bins,"bucket_ms":percentiles(bins)}
        if data.get("totalFrames"):
            blocks.append(data)
    if not blocks:
        raise ValueError("No matching layers")
    return blocks


def percentiles(bins):
    total=sum(bins.values())
    results={}
    for p in (50,90,95,99):
        remaining=math.ceil(total*p/100)
        for key in sorted(bins,key=int):
            remaining-=bins[key]
            if remaining<=0:
                results[f"p{p}"]=int(key)
                break
    return results


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("paths",type=Path,nargs="+")
    result={}
    for file in cli.parse_args().paths:
        name=file.parent.parent.name if file.parent.name.isdigit() else file.parent.name
        result[name]=layer_stats(file.read_text(encoding="utf-8"))
    print(json.dumps(result,indent=2))
