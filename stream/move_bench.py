"""Queue timing only. Synthetic MOVE samples go to memory, never to an Android device."""
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tools'),str(ROOT)]
from stream.relay import MotionWriter
import time,threading,struct,queue,json
def bench(rate,hz):
    counts=rate*3
    writes=[]; starts={}
    class Sink:
        def write(self,packet):
            writes.append((packet,time.perf_counter()))
            return len(packet)
        def flush(self):pass
    target=MotionWriter(Sink(),hz);source=queue.Queue(64)
    worker=threading.Thread(target=target.run,args=(source,))
    worker.start()
    start=time.perf_counter()
    for i in range(counts+2):
        data=struct.pack('!BBBBHH',0 if i==0 else 1 if i>counts else 2,0,1,7,i,i)
        delay=start+i/rate-time.perf_counter()
        if delay>0:time.sleep(delay)
        starts[data]=time.perf_counter()
        source.put(data)
    dt=time.perf_counter()-start
    source.put(None);worker.join()
    assert writes[-2][0][0]==2 and writes[-2][0][-2:]==struct.pack('!H',counts)
    assert target.edges==2 and target.moves+target.merged==counts
    lag=sorted(1000*(t-starts[p]) for p,t in writes if p[0]==2)
    return dict(input_rate=rate,limit_hz=hz,duration=round(dt,3),outgoing_hz=round(len(lag)/dt,2),moves_sent=len(lag),moves_merged=target.merged,edge_count=target.edges,age_ms={f'p{q}':round(lag[(len(lag)*q+99)//100-1],3) for q in (50,90,95,99)},max_ms=round(max(lag),3))

if __name__=='__main__':
    rows=[bench(rate,hz) for rate in [232,120,60] for hz in [0,90]]
    for r in rows:print(r)
    (ROOT/'.local/logs/move-writer.json').write_text(json.dumps(dict(scene="local queues only, no guest, no ADB, one pointer, synthetic",results=rows),indent=2)+"\n")
