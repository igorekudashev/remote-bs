"""Summarize a Windows session locally without reading keys, input positions or guest files."""
import argparse
import json
from pathlib import Path
from statistics import median


def split(rows):
    groups = []
    for row in rows:
        if not groups or row.get("epoch")!=groups[-1][-1].get("epoch") or row["seq"]-row["encoded"] != groups[-1][-1]["seq"]:
            groups.append([])
        groups[-1].append(row)
    return groups


def motion_summary(samples):
    # Menu transitions may have a mix of direct and resampled frames. Only
    # calculate rates when counters cover the whole reporting interval.
    covered = [s for s in samples if s.get("motion_slots", 0) > 0
               and s["motion_slots"] == s["encoded"] and s["seconds"] > 0]
    if not covered:
        return None
    seconds = sum(s["seconds"] for s in covered)
    counters = {k: sum(s[k] for s in covered) for k in (
        "motion_slots", "source_changes", "source_repeats", "interpolated",
        "output_repeats", "motion_hold_us")}
    slots = counters["motion_slots"]
    # Source changes include captures between submissions. changed_in_per_s
    # counts submission slots that saw a change, at most one per slot.
    retry = {}
    if all("native_retries" in s for s in covered):
        retry["native_retries"] = sum(s["native_retries"] for s in covered)
    return dict(intervals=len(covered), seconds=round(seconds, 3), **counters,
                **retry, capture_changes_per_s=round(counters["source_changes"]/seconds, 3),
                hold_ms=round(counters["motion_hold_us"] / (1000 * slots), 3),
                changed_in_per_s=round((slots - counters["source_repeats"]) / seconds, 3),
                changed_out_per_s=round((slots - counters["output_repeats"]) / seconds, 3))


def summarize(rows, warm=2):
    if warm < 0:
        raise ValueError("Negative warmup")
    samples = rows[warm:]
    dt = sum(s["seconds"] for s in samples)
    result = dict(intervals=len(rows), warmup_intervals=min(warm,len(rows)), seconds=round(dt,3),
                  touches_total=sum(row["touches"] for row in rows))
    if dt <= 0:
        return result

    def med(values):
        numbers = [x for x in values if x is not None]
        return round(median(numbers),3) if numbers else None
    def total(k):
        return sum(s[k] for s in samples)
    def phases(k):
        values = [s[k] for s in samples if s[k]]
        n = max(1,len(values)//4)
        return dict(first_quarter_p50=med(x["p50_ms"] for x in values[:n]),
                    last_quarter_p50=med(x["p50_ms"] for x in values[-n:]),
                    median_p50=med(x["p50_ms"] for x in values),
                    median_p95=med(x["p95_ms"] for x in values),
                    worst_p99=max((x["p99_ms"] for x in values),default=None))
    result.update(encoded=total("encoded"), capture_fps=round(total("captured")/dt,2),
                  encode_fps=round(total("encoded")/dt,2), skipped=total("skipped"),
                  paced=total("paced") if all("paced" in x for x in samples) else None,
                  video_mbps=round(sum(x["video_mbps"]*x["seconds"] for x in samples)/dt,3),
                  pcm_bytes=total("audio_bytes"), nonzero_pcm_blocks=total("nonzero_pcm"),
                  encode_ms=phases("encode_ms"), send_to_ack_ms=phases("ack_ms"),
                  peak_in_flight_samples=max(s["outstanding"] for s in samples),
                  tcp_retransmit_bytes_total=rows[-1].get("tcp_retransmit_bytes"),
                  median_cpu=med(s.get("cpu") for s in samples),
                  median_gpu=med(s.get("gpu") for s in samples))
    if all("unchanged" in x and "unchanged_ms" in x for x in samples):
        result.update(unchanged=total("unchanged"),unchanged_ms=phases("unchanged_ms"))
    if all("capture_restarts" in x for x in samples):
        result["capture_restarts"]=total("capture_restarts")
    if all("delivery_extra" in x for x in samples):
        result["delivery_extra"]=total("delivery_extra")
    motion=motion_summary(samples)
    if motion:
        result["gpu_motion"]=motion
    rates = [x["game_fps"] for x in samples if x.get("game_fps") is not None]
    if rates:
        result.update(game_windows=len(rates),median_game_window_fps=med(rates),
                      slowest_game_window_fps=min(rates))
    # Keep low-rate menus and the encoder's output rate out of the 240 Hz
    # game-layer distribution. Windows are reports, not a count of seconds.
    game=sorted(s["game_fps"] for s in samples if s.get("game_fps") is not None
                and (s.get("sf_period_hz") or 0)>210)
    if game:
        result["game_240hz"]=dict(windows=len(game),below_120_fps=sum(v<120 for v in game),
                                  p05_fps=game[int(.05*len(game))],median_fps=med(game))
    for field in ("input_restarts","input_discarded"):
        if field in rows[-1]:
            result[field]=rows[-1][field]
    return result


def receiver(rows,warm=2):
    if warm<0:
        raise ValueError("Negative warmup")
    samples=rows[warm:]
    dt=sum(x["dt"] for x in samples)
    stats=dict(intervals=len(rows),seconds=round(dt,3),warmup_intervals=min(warm,len(rows)))
    if not samples or dt<=0:
        return stats
    def med(k):
        return round(median(s[k] for s in samples),3)
    stats.update(decode_fps=round(sum(x["decoded"] for x in samples)/dt,2),
                 rendered_callbacks_fps=round(sum(x["rendered"] for x in samples)/dt,2),
                 drops=sum(x["drop"] for x in samples),audio_underruns=rows[-1]["under"],
                 median_decode_p50_ms=med("decode50"),median_rtt_ms=med("rtt"),
                 worst_interval_p99_ms=max(x["p99"] for x in samples),
                 median_period_ms={k:med(k) for k in ("p50","p90","p95","p99")},
                 max_thermal_status=max(x["heat"] for x in samples),
                 display_hz=sorted(set(x["hz"] for x in samples)),
                 hardware=all(x["hw"] for x in samples), low_latency=all(x["ll"] for x in samples))
    return stats


def read(path):
    if path.suffix==".json":
        return json.loads(path.read_text(encoding="utf-8-sig"))["host"]
    with path.open(encoding="utf-8-sig") as file:
        return [json.loads(row) for row in file if row.endswith("\n") and row.strip()]


def report(path,warm=2):
    result=[]
    sibling=path.with_name("client.jsonl")
    client=read(sibling) if path.name=="stream.jsonl" and sibling.exists() else []
    for group in split(read(path)):
        stats=summarize(group,warm)
        if client:
            ids={r.get("interval") for r in group}
            found=[r for r in client if r["epoch"]==group[0].get("epoch") and r["sample"] in ids]
            if found:
                stats["receiver"]=receiver(found,warm)
        result.append(stats)
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("session",type=Path,nargs="?")
    cli.add_argument("--warm",type=int,default=2)
    args=cli.parse_args()
    file=args.session
    if file is None:
        logs=Path(__file__).resolve().parents[1]/".local/logs"
        sessions=[p for p in logs.glob("stream-*/stream.jsonl") if p.stat().st_size]
        if not sessions:
            cli.error("No recorded stream yet")
        file=max(sessions,key=lambda path:path.stat().st_mtime_ns)
    print(json.dumps(dict(source=file.parent.name+"/"+file.name,sessions=report(file,args.warm)),indent=2))
