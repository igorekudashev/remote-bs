"""IPv4 egress policy for an explicitly selected online VM. No payload logging."""
from collections import Counter, deque
from contextlib import ExitStack, suppress
from ipaddress import IPv4Address, IPv4Network
import json
import re
import socket
import struct
import threading
import time

GATEWAY = IPv4Address("10.0.2.2")
DNS = IPv4Address("10.0.2.3")
ANDROID = IPv4Address("10.0.2.15")
DISCOVERY = {GATEWAY, IPv4Address("255.255.255.255")}
ZONES = {"brawlstarsgame.com", "brawlstars.com", "supercell.com", "supercell.net"}
SYNTHETIC = IPv4Network("198.18.0.0/15")
VALIDATION = {"www.google.com", "connectivitycheck.gstatic.com"}


def hostname(dns):
    if len(dns)<17 or dns[2]&0xf8 or dns[4:6]!=b"\0\1":
        return ""
    pos=12
    labels=[]
    while pos<len(dns) and dns[pos]:
        length=dns[pos]
        label=dns[pos+1:pos+length+1]
        if length>63 or not re.fullmatch(rb"[A-Za-z0-9_-]+",label):
            return ""
        labels.append(label.lower())
        pos+=length+1
    if pos>266 or pos+5>len(dns) or len(labels)<2 or dns[pos+3:pos+5]!=b"\0\1":
        return ""
    return b".".join(labels).decode("ascii")


def zone(dns):
    return ".".join(hostname(dns).split(".")[-2:])


def classify(frame, online, synthetic=False, udp=True, *, full_internet=False):
    if frame[12:14]==b"\x08\x06":
        return "arp"
    if frame[12:14]!=b"\x08\x00" or len(frame)<42 or frame[14]!=0x45:
        return "deny-other"
    dst=IPv4Address(frame[30:34])
    proto=frame[23]
    fragment=bool(frame[20]&0x3f or frame[21])
    if fragment and not (online and full_internet):
        return "deny-other"
    srcport,port=struct.unpack_from("!HH",frame,34)
    if not fragment and proto==17 and (srcport,port)==(68,67) and dst in DISCOVERY:
        return "dhcp"
    if IPv4Address(frame[26:30])!=ANDROID:
        return "deny-src"
    # Return path for QEMU's local hostfwd. No new connections to the host.
    if not fragment and dst==GATEWAY and proto==6 and srcport==5555 and len(frame)>=54 and frame[47]&0x14:
        return "adb"
    if not online:
        return "deny-offline"
    if not fragment and dst==DNS and port==53 and proto==6 and full_internet:
        return "dns-tcp"
    if not fragment and dst==DNS and proto==17 and port==53:
        if hostname(frame[42:]) in VALIDATION:
            return "dns-android-check"
        name=zone(frame[42:])
        if name in ZONES:
            return "dns-"+name
        return "dns-extra" if full_internet else "deny-dns"
    if not (synthetic and dst in SYNTHETIC) and (not dst.is_global or dst.is_multicast or dst.is_reserved):
        return "deny-private"
    if fragment:
        return "ip-fragment"
    if proto in (6,17) and (port in (443,9339) or proto==6 and port==80):
        return ("tcp-" if proto==6 else "udp-")+str(port)
    if proto==17 and port>=1024:
        return "udp-high" if udp or full_internet else "deny-udp-high"
    if full_internet:
        return {6:"tcp-extra",17:"udp-extra",1:"icmp"}.get(proto,"ip-other")
    return "deny-port"


class Gate(ExitStack):
    def __init__(self, directory, udp=True, *, full_internet=False, defer_validation=False):
        super().__init__()
        self.output=directory/"network.json"
        self.counts=Counter()
        self.failed=threading.Event()
        self.switch=threading.Event()
        self.args=[]
        self.listeners=[]
        self.synthetic=False
        self.udp=udp
        self.full_internet=full_internet
        self.pending=deque(maxlen=4 if defer_validation else 0)

    def __enter__(self):
        try:
            for tag in ("fromguest","tonat"):
                listener=self.enter_context(socket.socket())
                listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
                listener.bind(("127.0.0.1",0))
                listener.listen(1)
                listener.settimeout(30)
                self.listeners.append(listener)
                self.args+=["-chardev",f"socket,id={tag},host=127.0.0.1,port={listener.getsockname()[1]},nodelay=on"]
            self.args+=["-object","filter-redirector,id=policy,netdev=lan,queue=rx,outdev=fromguest,indev=tonat"]
            return self
        except BaseException:
            self.close()
            raise

    def attach(self):
        channels=[]
        for listener in self.listeners:
            sock=self.enter_context(listener.accept()[0])
            listener.close()
            sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
            channels.append(sock)
        self.thread=threading.Thread(target=self.worker,args=tuple(channels),daemon=True,name="guest-net")
        self.thread.start()

    def enable(self):
        if self.failed.is_set() or not self.counts["adb"] or not self.counts["dhcp"]:
            raise RuntimeError("The virtual network filter is not active")
        with suppress(OSError):
            answer=socket.getaddrinfo("game.brawlstarsgame.com",None,socket.AF_INET,socket.SOCK_STREAM)
            self.synthetic=bool(answer) and all(IPv4Address(r[4][0]) in SYNTHETIC for r in answer)
        self.switch.set()

    def save(self):
        self.output.write_text(json.dumps(dict(enabled=self.switch.is_set(),full_internet=self.full_internet,
                                               system_synthetic=self.synthetic,frames=dict(self.counts)),indent=2))

    def forward(self, outside, size, frame, now):
        online=self.switch.is_set()
        # Android can ask for its connectivity probes before the clock and display
        # have been checked. Hold only these DNS queries until the normal gate opens.
        if online and self.pending:
            while self.pending:
                queued,request=self.pending.popleft()
                if now-queued<=3 and self.switch.is_set():
                    outside.sendall(request)
                    self.counts["dns-android-check"]+=1
                else:
                    self.counts["deny-expired"]+=1
        kind=classify(frame,online,self.synthetic,self.udp,full_internet=self.full_internet)
        if (kind=="deny-offline" and len(self.pending)<self.pending.maxlen and len(frame)<=554
                and classify(frame,True)=="dns-android-check"):
            self.pending.append((now,size+frame))
            kind="queued-android-check"
        elif not kind.startswith("deny-"):
            outside.sendall(size+frame)
        self.counts[kind]+=1

    def worker(self,inside,outside):
        try:
            with inside.makefile("rb") as reader:
                last=0
                while True:
                    size=reader.read(4)
                    if len(size)!=4: break
                    length,=struct.unpack("!I",size)
                    if not 14<=length<=65536: break
                    frame=reader.read(length)
                    if len(frame)!=length: break
                    now=time.monotonic()
                    self.forward(outside,size,frame,now)
                    if now-last>3:
                        self.save()
                        last=now
        except OSError:
            pass
        finally:
            self.pending.clear()
            self.failed.set()
            with suppress(OSError):
                self.save()

    def __exit__(self,*args):
        self.switch.clear()
        if hasattr(self,"thread"):
            self.thread.join(1)
        return super().__exit__(*args)
