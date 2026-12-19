"""Assemble a private, AVB-signed AOSP 17 AVD with Digitalis or Teto.

Run in Linux with python3 -B tools/build_digitalis.py [--bridge teto].
No privileged mounts, changes to the SDK, identity overrides, game files or downloads.
"""
import argparse
import hashlib
import importlib.util
import io
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess as sp
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / ".local/sdk/system-images/android-37.0/default/x86_64"
cli = argparse.ArgumentParser(description=__doc__)
cli.add_argument("--bridge", choices=("digitalis", "teto", "teto-first"), default="digitalis")
ENGINE = cli.parse_args().bridge if __name__ == "__main__" else "digitalis"
OUT = ROOT / ".local" / ENGINE
TETO_REV = ("917021cf3ecd077eb1581146a79d2265011755b8" if ENGINE == "teto-first"
            else "18e25b04619a207eff0af7c99300688fb845b7e8")
TETO = f"teto-{TETO_REV[:12]}-android17-15885347-x86_64"
BRIDGE = (OUT / "bridge17.tar.gz" if ENGINE == "digitalis" else ROOT / ".local/teto" / (TETO + ".tar.zst"))
AVB = ROOT / ".local/digitalis/avbtool.py"
DISK = BASE / "system.img"
PARTS = OUT / "parts"
WORK = OUT / "work"
STAGE = OUT / "stage"
IMAGE = OUT / "image"
MIB = 1024**2
SUPER = 2*MIB
SLOT = 65536
METADATA = SUPER+12288
DISK_SHA = "f834becbe555ae58af80a506a08f925a45c69ba9813ab8b9d64a3423b2a4e7ff"
BRIDGE_SHA = {
    "digitalis": "682125b347789f65559669d3cfccb6ce84b59900c9923b89d3c092a19b8e7725",
    "teto": "9892265c0b8df1f2f7f2fc572f46584907c1240816286dd6e9709a5ef4fcef77",
    "teto-first": "eb2610acc8cab63ca20d00f11d2a88d20c57507453af12a273fdaecba6a34428",
}[ENGINE]
AVB_SHA = "e5a664a38db623da00f080219bc0ee60a640a9dc4a872803616fae4938ac749b"
PROPS_SHA = "a93661125a6ce1582f9d622067dd9b38b9fb47b6504e79317c68e1c364c724aa"


def sha(data):
    return hashlib.sha256(data).digest()


def verify(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected input {path.name}")


def run(*cmd, accept=(0,), log=None):
    p = sp.run(cmd, stdout=sp.PIPE, stderr=sp.STDOUT)
    output = p.stdout
    if log is not None:
        log.write_bytes(output)
    if p.returncode not in accept:
        raise RuntimeError(f"{cmd[0]} returned {p.returncode}\n{output[-1300:]!r}")
    return output


def avb(*args):
    return run(sys.executable, "-B", AVB, *args)


def table(slot, index):
    start, count, size = struct.unpack_from("<III", slot, 80+12*index)
    return [128+start+i*size for i in range(count)]


def layout(slot):
    # android-37.0/default/x86_64 r06 has a single linear extent per partition.
    hs = struct.unpack_from("<I",slot,8)[0]
    ts = struct.unpack_from("<I",slot,44)[0]
    if (slot[:4]!=b"0PLA" or hs!=128 or slot[12:44]!=sha(slot[:12]+bytes(32)+slot[44:hs])
            or slot[48:80]!=sha(slot[hs:hs+ts])):
        raise ValueError("Invalid logical partition metadata")
    parts = []
    for pos in table(slot,0):
        name, flags, idx, count, group = struct.unpack_from("<36sIIII",slot,pos)
        name = name.rstrip(b"\0").decode()
        ext = table(slot,1)[idx]
        sectors, kind, offset, src = struct.unpack_from("<QIQI",slot,ext)
        if (flags,count,group,kind,src)!=(1,1,1,0,0):
            raise ValueError("Unexpected super layout")
        parts.append((name,ext,SUPER+offset*512,sectors*512))
    if [x[0] for x in parts]!=["system","system_dlkm","system_ext","product","vendor"]:
        raise ValueError("Unexpected partitions")
    return parts


def prepare():
    PARTS.mkdir(exist_ok=True)
    WORK.mkdir(exist_ok=True)
    with DISK.open("rb") as disk, mmap.mmap(disk.fileno(),0,access=mmap.ACCESS_READ) as m:
        slot = m[METADATA:METADATA+SLOT]
        if m[METADATA:METADATA+4*SLOT]!=slot*4:
            raise ValueError("Metadata slots differ")
        (PARTS/"vbmeta.img").write_bytes(m[MIB:SUPER])
        for name,_,offset,size in layout(slot):
            with (PARTS/(name+".img")).open("wb") as out:
                out.write(memoryview(m)[offset:offset+size])
    system = WORK/"system.img"
    shutil.copyfile(PARTS/"system.img",system)
    avb("erase_footer","--image",system)
    run("e2fsck","-pf","-E","unshare_blocks",system,accept=(0,1),log=WORK/"unshare.log")
    run("resize2fs",system,"1216M")
    run("e2fsck","-pf",system,accept=(0,1))


def digitalis_files():
    files = {}
    prefix = "digitalis-prebuilts/"
    with tarfile.open(BRIDGE,"r:gz") as z:
        checksums = z.extractfile(prefix+"SHA256SUMS").read().decode().splitlines()
        for row in checksums:
            digest, name = row.split()
            if not name.startswith("system/"):
                continue
            if ".." in name or not re.fullmatch(r"system/(bin|lib64|etc)/[a-zA-Z0-9._+/-]+",name):
                raise ValueError("Unexpected bridge file")
            data = z.extractfile(prefix+name).read()
            if sha(data).hex()!=digest:
                raise ValueError("Bad Digitalis checksum")
            files[name] = data
    return files


def teto_files(archive=BRIDGE):
    # The published release contains the bridge, guest linker, libraries and
    # loader config only. No changes to the host linker or guest kernel.
    files = {}
    with tarfile.open(fileobj=io.BytesIO(run("zstd", "-dc", archive)), mode="r:") as z:
        meta = json.load(z.extractfile(TETO + "/teto.json"))
        if (meta["commit"], meta["android_release"], meta["aosp_ci_build_number"],
                meta["target"], meta["native_bridge"]) != (
                TETO_REV, "17", "15885347",
                "x86_64", "libberberis_arm64.so"):
            raise ValueError("Unexpected Teto metadata")
        for item in z:
            if item.isdir() or not item.name.startswith(TETO + "/system/"):
                continue
            name = item.name[len(TETO)+1:]
            if (not item.isfile() or name in files or ".." in name or not re.fullmatch(
                    r"system/(bin/arm64/[a-zA-Z0-9_]+|lib64/(?:arm64/|libberberis_)[a-zA-Z0-9_+.\-]+\.so|"
                    r"etc/ld\.config\.arm64\.txt)", name)):
                raise ValueError(f"Unexpected Teto entry {name}")
            files[name] = z.extractfile(item).read()
    return files


def populate():
    files = digitalis_files() if ENGINE == "digitalis" else teto_files()
    add_bridge(files, (BASE / "build.prop").read_text(), WORK, STAGE)


def add_bridge(files, props, work, stage):
    if work.resolve() != Path("work").resolve() or stage.resolve() != Path("stage").resolve():
        raise ValueError("Unexpected debugfs staging directory")
    stage.mkdir(exist_ok=True)
    if len(files)<50 or not {"system/lib64/libberberis_arm64.so", "system/bin/arm64/linker64",
                             "system/lib64/arm64/libc.so", "system/etc/ld.config.arm64.txt"} <= files.keys():
        raise ValueError("Incomplete bridge")
    for k in ("ro.system.product.cpu.abilist","ro.system.product.cpu.abilist64"):
        if props.count(k+"=x86_64\n") != 1:
            raise ValueError("Unexpected guest ABI")
        props = props.replace(k+"=x86_64\n",k+"=x86_64,arm64-v8a\n")
    # The unmodified vendor image only lists the host ISA. Declare the additional
    # ABI exposed by NativeBridge while keeping x86_64 first and as the CPU ABI.
    if props.count("ro.dalvik.vm.native.bridge=0\n") != 1 or "\nro.product.cpu.abilist=" in props:
        raise ValueError("Unexpected guest bridge")
    props += ("\nro.product.cpu.abilist=x86_64,arm64-v8a\n"
              "ro.product.cpu.abilist64=x86_64,arm64-v8a\nro.product.cpu.abilist32=\n")
    bridge_props = "ro.dalvik.vm.native.bridge=libberberis_arm64.so\nro.dalvik.vm.isa.arm64=x86_64\n"
    if "system/etc/init/berberis.rc" in files:
        bridge_props += "ro.enable.native.bridge.exec=1\n"
    props = props.replace("ro.dalvik.vm.native.bridge=0\n", bridge_props)
    files["system/build.prop"] = props.encode()
    for context in ("system_file","system_lib_file"):
        (stage/context).write_bytes(f"u:object_r:{context}:s0\0".encode())
    commands = []
    def label(path, mode):
        kind = "system_lib_file" if path.startswith("system/lib64/") else "system_file"
        commands.extend([f"set_inode_field /{path} mode 0{mode:o}",
                         f"ea_set -f stage/{kind} /{path} security.selinux"])
    dirs = sorted({str(Path(p).parent) for p in files} -
                  {"system/bin","system/lib64","system/etc","system/etc/init","system"})
    for d in dirs:
        commands.append(f"mkdir /{d}")
        label(d,0o40755)
    for name,data in sorted(files.items()):
        src = stage/name
        src.parent.mkdir(exist_ok=True,parents=True)
        src.write_bytes(data)
        if name=="system/build.prop":
            commands.append("rm /system/build.prop")
        commands.append(f"write stage/{name} /{name}")
        label(name,0o100755 if name.startswith("system/bin/") else 0o100600 if name=="system/build.prop" else 0o100644)
    (work/"add.txt").write_text("\n".join(commands)+"\n")
    system = work/"system.img"
    result = run("debugfs","-w","-f",work/"add.txt",system)
    (work/"populate.log").write_bytes(result)
    errors = [l for l in result.splitlines() if l.strip() and not l.startswith((b"debugfs",b"Allocated inode:"))]
    if errors:
        raise RuntimeError(errors[:4])
    run("e2fsck","-fn",system,log=work/"check.log")
    for name in files:
        commands.append(f"dump /{name} work/verify-{Path(name).name}")
    # Re-read every inserted file from the unmounted ext4 image and check its contents.
    (work/"verify.txt").write_text("\n".join(commands[-len(files):])+"\n")
    run("debugfs","-f",work/"verify.txt",system)
    for name,data in files.items():
        verify(work/("verify-"+Path(name).name),sha(data).hex())
    print("Verified",len(files),"files inside the new system partition",flush=True)


def sign():
    spec = importlib.util.spec_from_file_location("avbtool",AVB)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tool = mod.Avb()
    for name,size in [("system",2048),("vbmeta",4096)]:
        key = WORK/(name+".pem")
        if not key.exists():
            run("openssl","genrsa","-out",key,str(size))
        avb("extract_public_key","--key",key,"--output",WORK/(name+".avbpubkey"))
    def parse(path):
        image = mod.ImageHandler(str(path),read_only=True)
        _,header,descriptors,_ = tool._parse_image(image)
        blob = tool._load_vbmeta_blob(image)
        if header.flags or not mod.verify_vbmeta_signature(header,blob):
            raise ValueError("Bad input signature or flags")
        return header,descriptors,blob
    h,descs,_ = parse(PARTS/"system.img")
    props = []
    for desc in descs:
        if isinstance(desc,mod.AvbPropertyDescriptor):
            props += ["--prop",desc.key+":"+desc.value.decode()]
    system = WORK/"system.img"
    avb("add_hashtree_footer","--image",system,"--partition_name","system",
        "--partition_size",str(1248*MIB),"--hash_algorithm","sha256",
        "--algorithm","SHA256_RSA2048","--key",WORK/"system.pem",
        "--rollback_index",str(h.rollback_index),"--do_not_generate_fec",*props)
    print(avb("verify_image","--image",system,"--key",WORK/"system.pem").decode().strip())
    _,_,system_vb = parse(system)
    h,descs,_ = parse(PARTS/"vbmeta.img")
    chain, = [d for d in descs if isinstance(d,mod.AvbChainPartitionDescriptor)]
    if chain.partition_name!="system" or chain.flags or chain.rollback_index_location!=1:
        raise ValueError("Unexpected chain")
    chain.public_key = (WORK/"system.avbpubkey").read_bytes()
    blob = tool._generate_vbmeta_blob("SHA256_RSA4096",str(WORK/"vbmeta.pem"),None,descs,
            [],[],h.rollback_index,0,h.rollback_index_location,[],[],[],None,None,[],None,None,
            None,None,h.required_libavb_version_minor)
    (WORK/"vbmeta.img").write_bytes(blob)
    _,new_descs,root_vb = parse(WORK/"vbmeta.img")
    if [d.encode() for d in descs]!=[d.encode() for d in new_descs]:
        raise ValueError("AVB descriptors changed")
    digest = avb("calculate_vbmeta_digest","--image",WORK/"vbmeta.img","--hash_algorithm","sha256").decode().strip()
    if digest!=sha(root_vb+system_vb).hex():
        raise ValueError("AVB digest mismatch")
    params = (BASE/"VerifiedBootParams.textproto").read_text()
    params = re.sub(r"vbmeta.size=\d+",f"vbmeta.size={len(root_vb)+len(system_vb)}",params)
    params = re.sub(r"vbmeta.digest=\w+",f"vbmeta.digest={digest}",params)
    (WORK/"VerifiedBootParams.textproto").write_text(params)
    print("AVB signed and verified",digest,flush=True)


def pack():
    IMAGE.mkdir(exist_ok=True)
    with DISK.open("rb") as disk, mmap.mmap(disk.fileno(),0,access=mmap.ACCESS_READ) as m:
        slot = bytearray(m[METADATA:METADATA+SLOT])
        parts = layout(slot)
        offset = 3*MIB
        temp = IMAGE/"system.img.new"
        with temp.open("wb") as stream:
            stream.write(m[:MIB])
            stream.write((WORK/"vbmeta.img").read_bytes())
            stream.seek(SUPER)
            stream.write(m[SUPER:METADATA])
            for name,ext,_,_ in parts:
                src = (WORK if name=="system" else PARTS)/(name+".img")
                size = src.stat().st_size
                if size%4096 or offset+size>SUPER+2400*MIB:
                    raise ValueError("Partition does not fit super")
                struct.pack_into("<QIQI",slot,ext,size//512,0,(offset-SUPER)//512,0)
                stream.seek(offset)
                with src.open("rb") as f:
                    shutil.copyfileobj(f,stream,4*MIB)
                offset = (offset+size+MIB-1)//MIB*MIB
            ts = struct.unpack_from("<I",slot,44)[0]
            slot[48:80] = sha(slot[128:128+ts])
            slot[12:44] = sha(slot[:12]+bytes(32)+slot[44:128])
            layout(slot)
            stream.seek(METADATA)
            stream.write(slot*4)
            end = (struct.unpack_from("<Q",m,1024+128+40)[0]+1)*512
            stream.seek(end)
            stream.write(m[end:])
        temp.replace(IMAGE/"system.img")
    for name in ("advancedFeatures.ini","encryptionkey.img","kernel_cmdline.txt","kernel-ranchu",
                 "NOTICE.txt","ramdisk.img","source.properties","vendor.img"):
        shutil.copyfile(BASE/name,IMAGE/name)
    shutil.copyfile(STAGE/"system/build.prop",IMAGE/"build.prop")
    shutil.copytree(BASE/"data",IMAGE/"data",dirs_exist_ok=True)
    shutil.copyfile(WORK/"VerifiedBootParams.textproto",IMAGE/"VerifiedBootParams.textproto")
    print("Ready:",IMAGE,flush=True)


if __name__=="__main__":
    if os.name!="posix":
        raise RuntimeError("Run via WSL in the project directory")
    OUT.mkdir(exist_ok=True)
    os.chdir(OUT)
    for p,d in [(AVB,AVB_SHA),(BRIDGE,BRIDGE_SHA),(DISK,DISK_SHA),(BASE/"build.prop",PROPS_SHA)]:
        verify(p,d)
    print("Pinned sources verified",flush=True)
    prepare()
    populate()
    sign()
    pack()
