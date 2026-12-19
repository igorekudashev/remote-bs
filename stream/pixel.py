"""Explicit USB setup for the signed project client on a user-authorized Pixel only."""
import hashlib
import hmac
import ipaddress
import json
import re
import shlex
import socket
import struct
from contextlib import contextmanager
from pixel_sample import read, usb
from sdk import ROOT
from stream.pair import credentials, private

PACKAGE="dev.local.pixelstream"
APK=ROOT/"dist/PixelStream.apk"


def verify():
    if read("getprop ro.product.model")!="Pixel 8 Pro":
        raise RuntimeError("Unexpected USB device")
    path=read("pm path "+PACKAGE,check=False).removeprefix("package:")
    if not re.fullmatch(r"/data/app/(?:~~[A-Za-z0-9_=-]+/)?"+re.escape(PACKAGE)+r"-[A-Za-z0-9_=-]+/base\.apk",path):
        raise RuntimeError("Install the project's PixelStream.apk first")
    digest=hashlib.sha256(APK.read_bytes()).hexdigest()
    if read("sha256sum "+shlex.quote(path)).split()[0]!=digest:
        raise RuntimeError("USB client and local signed APK differ")
    return digest


def unlocked():
    awake=read("dumpsys power | grep -m1 mWakefulness=",check=False)
    lock=read("dumpsys window policy | grep -m1 showing=",check=False)
    return "Awake" in awake and "showing=false" in lock


def wifi_pair():
    raw=read("ip -4 addr show wlan0 | grep 'inet '",check=False)
    ip=re.search(r"inet ([0-9.]+/\d+)",raw)
    if not ip or not private(ip[1].split("/")[0]):
        raise RuntimeError("Private Wi-Fi interface unavailable")
    phone=ipaddress.ip_interface(ip[1])
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
        probe.connect((str(phone.ip),48136))
        local=probe.getsockname()[0]
    if not private(local) or ipaddress.ip_address(local) not in phone.network:
        raise RuntimeError("Phone and PC are not on the same local subnet")
    return local,str(phone.ip)


@contextmanager
def reverse(port):
    name="tcp:"+str(port)
    if any(name in line.split() for line in usb("reverse","--list").splitlines()):
        raise RuntimeError("USB reverse port busy")
    usb("reverse","--no-rebind",name,name)
    try:
        yield
    finally:
        usb("reverse","--remove",name,check=False)


def provision(address,code,*,save=False,metrics=True):
    verify()
    if not unlocked():
        raise RuntimeError("Unlock the Pixel to launch the project client")
    if not private(address) or address!="127.0.0.1" and address!=wifi_pair()[0]:
        raise RuntimeError("Destination must be this PC")
    ctx,token,ticket=credentials(lab=True)
    data=json.dumps(dict(address=address,code=code,metrics=metrics,save=save)).encode()
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        sock.listen(1)
        sock.settimeout(12)
        with reverse(port):
            reply=read(f"am start --activity-clear-top -n {PACKAGE}/.UsbSetup --ei port {port} --es ticket {ticket}",check=False)
            if "Error" in reply or "Exception" in reply:
                raise RuntimeError("USB launch denied")
            peer,_=sock.accept()
            with peer:
                peer.settimeout(5)
                with ctx.wrap_socket(peer,server_side=True) as tls,tls.makefile("rb") as stream:
                    if not hmac.compare_digest(stream.read(20),b"PS02"+token):
                        raise RuntimeError("Invalid USB ticket")
                    tls.sendall(struct.pack("!cI",b"U",len(data))+data)
                    if stream.read(1)!=b"\x01":
                        raise RuntimeError("No confirmation from phone")


def parse_metrics(text):
    rows,marker=[],{}
    for line in text.splitlines():
        if line.startswith("PSTIME "):
            data={k:float(v) for k,v in re.findall(r"(\w+)=(-?\d+(?:\.\d+)?)",line)}
            name=re.search(r"decoder=([\w.-]+)",line)
            if name and {"dt","decoded","rendered","sample","epoch"}<=data.keys():
                rows.append(dict(data,decoder=name[1]))
        elif line.startswith("PSMARK "):
            match=re.search(r"· (\d+) +P50 (\d+) +P95 (\d+) мс +Пропуск (\d+)",line)
            if match:
                marker=dict(zip(("completed","p50_ms","p95_ms","missed"),map(int,match.groups())))
    return rows,marker


def metrics():
    text=read("dumpsys activity "+PACKAGE+"/.UsbSetup | grep -E 'PSTIME |PSMARK '",check=False)
    return parse_metrics("\n".join(line.strip() for line in text.splitlines()))
