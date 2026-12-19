"""Export counters only. No account data, touch coordinates, screen content or network addresses."""
import argparse
from bisect import bisect_left
from collections import Counter
import json
from pathlib import Path
import sys
import re
from statistics import median

BASE=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(BASE/"tools"),str(BASE)]
from compat import summary
from stream.frame_trace import COLUMNS
from stream.session_report import read, report, receiver, summarize


def frame_timings(path, selected):
    """Trace reports lag the stream by at least 12 frames. Select by sent sequence."""
    from math import ceil
    epoch=selected[0]["epoch"]
    start=selected[0]["seq"]-selected[0]["encoded"]
    end=selected[-1]["seq"]
    if end-start!=sum(r["encoded"] for r in selected) or any(r["epoch"]!=epoch for r in selected):
        raise ValueError("Frame timings require one continuous segment")
    values={k:[] for k in COLUMNS}
    peaks={}
    previous=start
    count=0
    stalls=Counter()
    last_output=None
    submit=1+COLUMNS.index("submit_gap")
    track={k:1+COLUMNS.index(k) for k in ("send_gap","receive_gap","input_wait","decode")}
    boundaries=[r["seq"] for r in selected]
    receive_pauses=[]
    elapsed=None
    long_stages=set()
    with path.open(encoding="ascii") as file:
        for line in file:
            if not line.endswith("\n"):
                break
            batch=json.loads(line)
            if batch["epoch"]!=epoch:
                continue
            for row in batch["rows"]:
                seq=row[0]
                if not start<seq<=end:
                    continue
                if seq<=previous or len(row)!=len(COLUMNS)+1:
                    raise ValueError("Invalid trace row")
                if seq!=previous+1:
                    last_output=None
                    long_stages.clear()
                    elapsed=None
                previous=seq
                count+=1
                # Arrival gaps share the phone's clock. Never bridge a missing
                # frame or use the delayed trace-report time as a frame time.
                gap=row[track["receive_gap"]]
                if gap<0:
                    elapsed=None
                elif elapsed is not None:
                    elapsed+=gap
                if gap>100_000:
                    sent=selected[bisect_left(boundaries,seq)]
                    receive_pauses.append(dict(seq=seq,send_interval=sent.get("interval"),
                        since_previous_us=elapsed,stages_us=dict(zip(COLUMNS,row[1:]))))
                    elapsed=0
                for i,key in enumerate(COLUMNS,1):
                    if row[i]<0:
                        continue
                    values[key].append(row[i])
                    if key not in peaks or row[i]>peaks[key][i]:
                        peaks[key]=row
                # One submit gap can span multiple discarded output buffers.
                # Count overlapping symptoms, without inferring a single cause.
                for key,i in track.items():
                    if row[i]>21000:
                        long_stages.add(key)
                if row[submit]>=0:
                    if row[submit]>21000:
                        stalls["total"]+=1
                        if last_output is not None:
                            stalls["continuous"]+=1
                            for key in track:
                                if key in long_stages:
                                    stalls[key+"_over_21ms"]+=1
                            if seq>last_output+1:
                                stalls["multiple_inputs"]+=1
                    last_output=seq
                    long_stages.clear()
    stages={}
    for key,v in values.items():
        if v:
            v.sort()
            stages[key]=dict(n=len(v),p50_ms=median(v)/1000,p99_ms=v[ceil(.99*len(v))-1]/1000,
                             max_ms=v[-1]/1000,over_21ms=sum(x>21000 for x in v),peak_seq=peaks[key][0])
    examples={r[0]:dict(zip(COLUMNS,r[1:])) for r in peaks.values()}
    return dict(epoch=epoch,expected=end-start,matched=count,stages=stages,
                receive_gaps_over_100ms=receive_pauses,
                submit_gaps_over_21ms=dict(stalls),peak_frames_us=examples)


def long_intervals(delta_ns):
    """Include the full duration of each long frame, not just its excess over a threshold."""
    if not delta_ns or min(delta_ns)<=0:
        raise ValueError("Expected strictly increasing timestamps")
    total=sum(delta_ns)
    stats={}
    for label,limit in (("over_1_30_s",1_000_000_000//30),("over_50_ms",50_000_000),("over_100_ms",100_000_000)):
        slow=[x for x in delta_ns if x>limit]
        stats[label]=dict(count=len(slow),span_percent=round(100*sum(slow)/total,2))
    return stats


def stall_windows(groups,host,client,threshold_ns=100_000_000):
    """Approximate window around each long guest gap, by batch receipt, not synchronized clocks."""
    if not groups or any(g["gap"] for g in groups) or len({g["epoch"] for g in groups})!=1:
        return []
    epoch=groups[0]["epoch"]
    sent={r["interval"]:r for r in host if r.get("epoch")==epoch and "interval" in r}
    received={r["sample"]:r for r in client if r["epoch"]==epoch}
    frames=[(t,g["sample"]) for g in groups for t in g["ns"]]
    ready={entry["end_ns"]:entry for g in groups for entry in g.get("slow",[])}
    windows=[]
    for (prev,_),(now,k) in zip(frames,frames[1:]):
        if now-prev<=threshold_ns:
            continue
        indices=list(range(k-1,k+2))
        window=dict(interval_ns=now-prev,interval_ms=round((now-prev)/1e6,4),batch_sample=k)
        event=ready.get(now)
        if event and event["present_delta_ns"]==now-prev:
            for key in ("desired_delta_ns","ready_delta_ns","ready_to_present_ns"):
                if key in event:
                    window[key]=event[key]
        if all(i in sent and i in received for i in indices):
            window.update(samples=indices,encoded=[sent[i]["encoded"] for i in indices],
                          skipped=[sent[i]["skipped"] for i in indices],
                          decoded=[received[i]["decoded"] for i in indices],
                          receiver_p99_ms=[received[i]["p99"] for i in indices],
                          rtt_ms=[received[i]["rtt"] for i in indices])
        windows.append(window)
    return sorted(windows,key=lambda w:-w["interval_ms"])


def clocks(points):
    """Arrival times include scheduling delay and ADB transport jitter."""
    if len(points)<2:
        return None
    first,last=points[0],points[-1]
    elapsed=last[0]-first[0]
    advanced=last[1]-first[1]
    if elapsed<=0 or advanced<0:
        return None
    offsets=[x[0]-x[1] for x in points]
    center=median(offsets)
    return dict(n=len(points),first_sample=first[-1],last_sample=last[-1],pc_s=round(elapsed,4),
                android_s=round(advanced,4),ratio=round(advanced/elapsed,5),
                min_offset_ms=round((min(offsets)-center)*1000,1),
                max_offset_ms=round((max(offsets)-center)*1000,1),
                max_host_read_gap_ms=round(max(b[0]-a[0] for a,b in zip(points,points[1:]))*1000,1))


def describe(folder, *, phone=None, epoch=None, start=None, end=None, layer=None):
    if not re.fullmatch(r"stream-[a-z0-9]+-\d{8}-\d{6}",folder.name):
        raise ValueError("Expected a Pixel Stream session directory")
    server=folder/"stream.jsonl"
    data=dict(session=folder.name,mode=json.loads((folder/"mode.json").read_text()),sessions=report(server))
    if (folder/"machine.json").exists():
        data["machine"]=json.loads((folder/"machine.json").read_text())
    if (folder/"display.json").exists():
        data["display"]=json.loads((folder/"display.json").read_text())
    cpu=sorted(folder.glob("cpu-*.json"))
    if cpu:
        from stream.cpuprobe import summarize as cpu_summary
        data["guest_cpu"]=[cpu_summary(json.loads(log.read_text())) for log in cpu]
    probes=sorted(folder.glob("clock-*.jsonl"))
    if probes:
        data["clocks"]=[clocks(read(log)) for log in probes]
    if phone:
        raw=json.loads((folder/phone).read_text())
        data["app_sha256"]=raw["app_sha256"]
        if "receive" in raw:
            data["pixel_receive"]=raw["receive"]
        if "settings" in raw:
            data["pixel_settings"]={k:raw["settings"][k] for k in ("hud","visible","smooth")
                                    if isinstance(raw["settings"].get(k),bool)}
        if not (folder/"client.jsonl").exists():
            rows=raw["client"]
            if rows:
                chosen=epoch if epoch is not None else rows[-1]["epoch"]
                data["receiver_sample"]=receiver([r for r in rows if r["epoch"]==chosen])
                data["decoder"]=rows[-1]["decoder"]
        stamps=raw.get("actual_present_ns",[])
        if len(stamps)>1:
            data["surface"]=summary(stamps)
            data["surface_gaps"]=raw["gaps"]
            data["present_delta_ns"]=[b-a for a,b in zip(stamps,stamps[1:])]
            if not raw["gaps"]:
                data["surface_over_21ms"]=sum(t>21_000_000 for t in data["present_delta_ns"])
    touch=folder/"physical-events.json"
    if touch.exists():
        events=json.loads(touch.read_text())
        data["scene_actions"]=dict(Counter(events["actions"]))
        data["simultaneous"]=max(events["counts"])
    bridge=folder/"relay.log"
    if bridge.exists():
        data["bridge_restarts"]=bridge.read_bytes().count(b"restart=")
    if start is not None:
        rows=read(server)
        selected=rows[start-1:end]
        if start<1 or not selected or len({r.get("epoch") for r in selected})!=1:
            raise ValueError("Expected a continuous interval in one session")
        stats=summarize(selected,0)
        data["segment"]=dict(first=start,last=start+len(selected)-1,**stats)
        if (folder/"frames.jsonl").exists():
            data["segment"]["trace"]=frame_timings(folder/"frames.jsonl",selected)
        if start>1 and rows[start-2].get("epoch")==selected[0].get("epoch"):
            base=rows[start-2].get("tcp_retransmit_bytes")
            latest=selected[-1].get("tcp_retransmit_bytes")
            if base is not None and latest is not None and latest>=base:
                data["segment"]["tcp_retransmit_bytes_delta"]=latest-base
        periods=Counter(r["sf_period_hz"] for r in selected if "sf_period_hz" in r)
        if periods:
            data["segment"]["sf_period_hz_counts"]=dict(periods)
        if all("move_hz" in x for x in selected):
            previous=rows[start-2] if start>1 else {}
            data["segment"]["motion"]={k:selected[-1][k]-previous.get(k,0)
                                        for k in ("input_edges","moves_sent","moves_merged")}
        if all("vm_sent" in x for x in selected):
            begin=rows[start-2].get("vm_sent",{}) if start>1 else {}
            data["segment"]["vm_sent"]={k:v-begin.get(k,0) for k,v in selected[-1]["vm_sent"].items()}
        if probes:
            data["segment"]["clocks"]=[clocks([x for x in read(log) if start<=x[-1]<=data["segment"]["last"]])
                                       for log in probes]
        stamps={(r.get("epoch"),r.get("interval")) for r in selected}
        local=folder/"client.jsonl"
        matches=[]
        if local.exists():
            all_samples=read(local)
            matches=[r for r in all_samples if (r["epoch"],r["sample"]) in stamps]
            data["segment"]["receiver"]=receiver(matches,0)
            if matches:
                before=next((x for x in reversed(all_samples) if x["epoch"]==matches[0]["epoch"] and
                             x["sample"]==matches[0]["sample"]-1),None)
                if before and 0<=before["under"]<=matches[-1]["under"]:
                    data["segment"]["receiver"]["new_audio_underruns"]=matches[-1]["under"]-before["under"]
        data["segment"]["game_fps"]=[r.get("game_fps") for r in selected]
        if layer and not layer.endswith(".jsonl"):
            batch=json.loads((folder/layer).read_text())
            times=[t for i,k in batch["samples"] if start<=i<=data["segment"]["last"] for t in k]
            if len(times)>1:
                data["segment"]["layer"]=summary(times)
                data["segment"]["present_delta_ns"]=[b-a for a,b in zip(times,times[1:])]
                data["segment"]["gaps_in_full_probe"]=batch["gaps"]
                if "discontinuities" in batch:
                    data["segment"]["gaps_in_segment"]=sum(start<=i<=data["segment"]["last"] for i in batch["discontinuities"])
        elif layer or (folder/"layer.jsonl").exists():
            groups=[x for x in read(folder/(layer or "layer.jsonl")) if (x["epoch"],x["sample"]) in stamps]
            if layer:
                data["segment"]["probe_file"]=layer
            if groups and groups[0]["sample"]==1:
                # The first SurfaceFlinger ring may include frames from before streaming.
                groups=groups[1:]
            times=[t for g in groups for t in g["ns"]]
            if len(times)>1:
                data["segment"]["layer"]=summary(times)
                data["segment"]["present_delta_ns"]=[b-a for a,b in zip(times,times[1:])]
                data["segment"]["gaps_in_segment"]=sum(g["gap"] for g in groups)
                windows=stall_windows(groups,selected,matches,threshold_ns=1_000_000_000//30)
                data["segment"]["over_1_30_s_windows"]=windows
                data["segment"]["over_100ms_windows"]=[w for w in windows if w["interval_ns"]>100_000_000]
        segment=data["segment"]
        if segment.get("gaps_in_segment",segment.get("gaps_in_full_probe"))==0 and segment.get("present_delta_ns"):
            segment["long_intervals"]=long_intervals(segment["present_delta_ns"])
    return data


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("folder",type=Path)
    cli.add_argument("--phone",help="Optional pixel-HHMMSS.json with SurfaceFlinger samples")
    cli.add_argument("--epoch",type=int)
    cli.add_argument("--layer",help="Optional timestamp batches in JSON or JSONL from the same session")
    cli.add_argument("--start",type=int,help="Start of a measured portion, row number starting from 1")
    cli.add_argument("--end",type=int,help="Inclusive row number")
    args=cli.parse_args()
    print(json.dumps(describe(**vars(args)),indent=2))
