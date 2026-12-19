"""Numerical SurfaceFlinger latency ring data, shared by live and standalone probes."""


def timestamps(raw):
    result={}
    for line in raw.splitlines():
        parts=line.split()
        if len(parts)!=3 or not all(n.isdecimal() for n in parts):
            continue
        desired,present,ready=map(int,parts)
        if 0<present<2**63-1:
            result[present]=(desired,ready)
    return result


def slow_frames(frames, *, include_end=False):
    ticks=sorted(frames)
    gaps=[]
    for x,y in zip(ticks,ticks[1:]):
        if y-x<=1_000_000_000//30:
            continue
        a,b=frames[x]
        c,d=frames[y]
        entry=dict(present_delta_ns=y-x)
        if include_end:
            entry["end_ns"]=y
        if 0<a<=c<2**63-1:
            entry["desired_delta_ns"]=c-a
        if 0<b<=x and b<=d<=y:
            entry.update(ready_delta_ns=d-b,ready_to_present_ns=y-d)
        gaps.append(entry)
    return gaps
