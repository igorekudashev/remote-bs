"""Summarize interval logs. Percentile columns are medians of interval percentiles."""
import argparse
import json
from pathlib import Path
from statistics import median
import math


def summarize(run, warm=2):
    receiver = run["client"][warm:]
    host = run["host"][warm:]
    if not receiver or not host:
        raise ValueError("Too few samples for warmup")
    span = sum(x["dt"] for x in receiver)
    duration = sum(x["seconds"] for x in host)
    def mid(values):
        data = list(values)
        return round(median(data), 3) if data else None
    def rate(k):
        return round(sum(x[k] for x in receiver)/span,2)
    return dict(seconds=round(span,3), encoded_fps=round(sum(x["encoded"] for x in host)/duration,2),
                decoded_fps=rate("decoded"), rendered_fps=rate("rendered"),
                median_p50_encode=mid(x["encode_ms"]["p50_ms"] for x in host if x["encode_ms"]),
                median_p50_ack=mid(x["ack_ms"]["p50_ms"] for x in host if x["ack_ms"]),
                median_rtt=mid(x["rtt"] for x in receiver),
                median_p50_decode=mid(x["decode50"] for x in receiver if x["decode50"]>0),
                median_p95_render_delta=mid(x["p95"] for x in receiver if x["p95"]>0),
                worst_p99_render_delta=max(x["p99"] for x in receiver),
                pcm_bytes=sum(x["audio"] for x in receiver),
                queue_max=max(x["outstanding"] for x in host),
                host_seq_gaps=sum(x["seq_gaps"] for x in host),
                decoder_drops=sum(x["drop"] for x in receiver), underruns=max(x["under"] for x in receiver))


def report(paths, warm=2):
    summary = {}
    for p in paths:
        data=json.loads(p.read_text(encoding="utf-8"))
        summary[p.stem] = summarize(data,warm)
    return summary


def latency(paths):
    def percentiles(values):
        samples=sorted(values)
        if not samples:
            return {}
        return {f"p{p}_ms":round(samples[math.ceil(p*len(samples)/100)-1],4) for p in (50,90,95,99)}
    out={}
    for path in paths:
        run=json.loads(path.read_text(encoding="utf-8"))
        raw=run.get("input_to_pixelcopy",[])
        if not raw:
            continue
        if [x["sample"] for x in raw]!=list(range(len(raw))) or len(raw)>60:
            raise ValueError(f"{path}: interrupted or repeated marker sequence")
        proof=[x for x in raw if x["ok"] and not x["code"]
               and (x["green"]<25 if x["sample"]%2 else x["green"]>192)]
        row=dict(expected=60, completed=len(raw), verified=len(proof), missed=60-len(proof),
                 dispatch_to_pixelcopy=percentiles(x["ms"] for x in proof))
        if "host_marker" in run:
            # The initial multi-touch validation contains DOWN, UP, DOWN before the timed trials.
            host=run["host_marker"][3:]
            if len(host)!=len(raw) or any(x["down"]!=(i%2==0) for i,x in enumerate(host)):
                raise ValueError(f"{path}: mismatched marker sequence")
            done=[x for x in host if "ack_ms" in x and x["ack_ms"]>=x["capture_ms"]>0]
            row.update(acknowledged=len(done),receive_to_capture=percentiles(x["capture_ms"] for x in done),
                       capture_to_ack=percentiles(x["ack_ms"]-x["capture_ms"] for x in done),
                       receive_to_ack=percentiles(x["ack_ms"] for x in done))
        out[path.stem]=row
    return out


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("directory",type=Path)
    parser.add_argument("--warm",type=int,default=2)
    parser.add_argument("--latency",action="store_true")
    args=parser.parse_args()
    paths=sorted(args.directory.glob("*.json"))
    print(json.dumps(latency(paths) if args.latency else report(paths,args.warm), indent=2))
