#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""TB132FU fixed-address BLOCK download construction and replay.

The retained full packages are authoritative. There are no moves, patches or
scratch blocks. Every omitted block must belong to both full data streams
at the same logical address. The signed package checks those bytes in
Recovery before writing and verifies the resulting images before boot.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import mmap
import os
import re
import shutil
import struct
import subprocess as sp
from typing import Iterable, Iterator
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

BLOCK = 4096
BOOT_BYTES = 64 << 20
PARTS = ("system", "product", "system_ext")
META = "META-INF/com/android/metadata"
PROTO = META + ".pb"
CERT = "META-INF/com/android/otacert"
BINARY = "META-INF/com/google/android/update-binary"
SCRIPT = "META-INF/com/google/android/updater-script"
BINARY_DIGEST = "714527d82459533c8fed4a2b1308b3006bc052ce5c208e9ebb1fece1dfbb31b0"
PRODUCT_GUARD = "104ae5c12e869155faddf671a996f72eac3fad308b73c1786513d0084a263941"
ALLOWED = {META, PROTO, CERT, BINARY, SCRIPT, "boot.img"} | {
    part + suffix for part in PARTS for suffix in (".transfer.list", ".new.dat.br", ".patch.dat")
}
Ranges = list[tuple[int, int]]


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def pinned(path: Path, expected: str) -> Path:
    require(path.is_absolute() and path.resolve(strict=True) == path and path.is_file() and
            digest(path) == expected, "input does not match receipt: " + path.name)
    return path


def save(path: Path, value: object) -> None:
    with path.open("x") as fh:
        json.dump(value, fh, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())


def parse_ranges(value: str, count: int) -> Ranges:
    require(bool(re.fullmatch(r"[0-9]+(?:,[0-9]+)+", value)), "bad range syntax")
    cols = [int(x) for x in value.split(",")]
    require(cols[0] == len(cols)-1 and cols[0] % 2 == 0, "wrong range size")
    previous = -1
    result = []
    for a,b in zip(cols[1::2], cols[2::2]):
        require(previous <= a < b <= count, "unordered or out-of-bounds block range")
        result.append((a,b))
        previous = b
    return result


def wire(ranges: Ranges) -> str:
    require(bool(ranges), "empty range")
    return str(len(ranges)*2) + "".join(f",{lo},{hi}" for lo,hi in ranges)


def spans(mask: bytes | bytearray, group: bytes, cap: int = 0) -> Iterator[tuple[int,int]]:
    for match in re.finditer(group,mask):
        a,b=match.span()
        while cap and b-a>cap:
            yield a,a+cap
            a+=cap
        yield a,b


def transfer(raw: bytes, count: int, full: bool) -> tuple[bytearray, Ranges]:
    # Map 0=retained, 1=new, 2=zero, 3=erase. Preserve transfer order for Brotli.
    lines=raw.decode("ascii").splitlines()
    require(len(lines)>4 and lines[0]=="4" and lines[2:4]==["0","0"],"requires version 4 with zero stash")
    used=bytearray(count)
    new=[]
    for line in lines[4:]:
        action,fields=line.split()
        require(action in ("new","zero","erase"),"unexpected transfer operation")
        tag={"new":1,"zero":2,"erase":3}[action]
        size=0
        for a,b in parse_ranges(fields,count):
            require(not any(used[a:b]),"overlapping transfer")
            used[a:b]=bytes([tag])*(b-a)
            if tag==1:
                new.append((a,b))
            size+=b-a
        require(tag!=1 or size<=1024,"oversized new operation")
    require(bool(new) and int(lines[1])==used.count(1)+used.count(2),"incorrect transfer count")
    require(not full or 0 not in used,"gap in full transfer")
    return used,new


def range_digest(img: mmap.mmap | bytes, spans: Ranges, algo: str="sha1") -> str:
    # range_sha1 is the range reader provided by the fitted classic installer.
    # Package trust comes from the OTA certificate. Host image proofs use SHA-256.
    h=hashlib.new(algo)
    for a,b in spans:
        for pos in range(a,b,512):
            h.update(img[pos*BLOCK:min(b,pos+512)*BLOCK])
    return h.hexdigest()


def keep(src: mmap.mmap | bytes, dst: mmap.mmap | bytes, before: bytearray, after: bytearray) -> bytearray:
    require(len(src)==len(dst)==len(before)*BLOCK==len(after)*BLOCK, "partition size changed")
    result=after.copy()
    for a,b in spans(after,b'\x01+',256):
        if before[a:b]==after[a:b] and src[a*BLOCK:b*BLOCK]==dst[a*BLOCK:b*BLOCK]:
            result[a:b]=bytes(b-a)
            continue
        for i in range(a,b):
            if before[i]==1 and src[i*BLOCK:(i+1)*BLOCK]==dst[i*BLOCK:(i+1)*BLOCK]:
                result[i]=0
    # The updater starts its data writer for each partition, even for a
    # zero/erase-only change. Always provide an actual new-data command.
    if 1 not in result:
        result[after.index(1)]=1
    return result


def encode(mask: bytearray) -> bytes:
    lines=["4",str(mask.count(1)+mask.count(2)),"0","0"]
    for command,kind in (("erase",3),("new",1),("zero",2)):
        chunk:Ranges=[]
        n=0
        for a,b in spans(mask,bytes([kind])+b'+',1024):
            if n+b-a>1024 or len(chunk)>=100:
                lines.append(command+" "+wire(chunk))
                chunk=[];n=0
            chunk.append((a,b))
            n+=b-a
        if chunk:
            lines.append(command+" "+wire(chunk))
    return ("\n".join(lines)+"\n").encode("ascii")


def checks(img: mmap.mmap | bytes, mask: bytearray, group: bytes) -> list[dict]:
    ranges=list(spans(mask,group))
    return [dict(ranges=wire(ranges[i:i+256]),hash=range_digest(img,ranges[i:i+256]))
            for i in range(0,len(ranges),256)]


def read_pairs(data: bytes) -> dict[str,str]:
    out={}
    for line in data.decode("utf-8").splitlines():
        k,sep,v=line.partition("=")
        require(sep=="=" and k and k not in out,"malformed metadata")
        out[k]=v.strip()
    return out


def audit_entries(z: ZipFile) -> None:
    require(len(z.namelist())==len(ALLOWED) and set(z.namelist())==ALLOWED,"unexpected OTA members")
    for info in z.infolist():
        require(not info.flag_bits&1 and info.compress_type in (ZIP_DEFLATED, ZIP_STORED),"invalid archive member")
        if info.filename.endswith(".patch.dat"):
            require(info.file_size==0,"patch payload forbidden")
        if info.filename.endswith(".new.dat.br") or info.filename in (META,PROTO):
            require(info.compress_type==ZIP_STORED and info.file_size>0,"not directly readable")
    require(z.getinfo("boot.img").file_size==BOOT_BYTES,"boot must be the entire signed partition")
    require(sha(z.read(BINARY))==BINARY_DIGEST,"review changed recovery installer")


@dataclass(frozen=True)
class Full:
    ready: Path
    ready_sha: str
    archive: Path
    ota_sha: str
    signed: Path
    target_sha: str
    props: dict[str,str]
    boot: str
    filesystems: dict[str,dict]
    cert: str
    lock: str

    @classmethod
    def audited(cls,path: Path,want: str,build_manifest: Path) -> Full:
        doc=json.loads(pinned(path,want).read_bytes())
        job=path.parent
        pinned(build_manifest, doc['source_lock_sha256'])
        archive=pinned(Path(doc['artifact']),doc['ota_sha256'])
        signed=pinned(Path(doc['signed_target_files']),doc['signed_target_files_sha256'])
        require(archive.parent==job/'recovery-ota' and signed.parent==job/'signed-android',"mismatched jobs")
        signed_proof=json.loads((job/'signed-android/signed-readback.json').read_bytes())
        proof=json.loads((job/'recovery-ota/logical-readback.json').read_bytes())
        require(proof['ota_sha256']==doc['ota_sha256'] and proof['boot_sha256']==signed_proof['boot_sha256']==doc['signed_boot_sha256'],"unverified pair")
        require(archive.stat().st_size==doc['ota_bytes'],"full download size changed")
        with ZipFile(archive) as z,ZipFile(signed) as tf:
            audit_entries(z)
            cert=sha(z.read(CERT))
            meta=read_pairs(z.read(META))
            require(meta['ota-type']=='BLOCK' and meta['ota-required-cache']=='0' and
                    set(meta)=={'ota-type','ota-required-cache','post-build','post-build-incremental','post-sdk-level','post-security-patch-level','post-timestamp','pre-device','ota-property-files'},
                    'not the expected full BLOCK package')
            version=meta['post-build-incremental']
            require(meta['pre-device']=='TB132FU' and version==signed_proof['identity'] and
                    meta['post-build']==f'Lenovo/aosp_tb132fu/TB132FU:17/CP4A.261205.010/{version}:user/release-keys' and
                    re.fullmatch(r'PurePixel17\.2\.TB132FU\.R[0-9][A-Za-z0-9._-]{0,48}',version) is not None and
                    int(meta['post-timestamp'])==doc['timestamp'] and meta['post-sdk-level']=='37' and
                    re.fullmatch(r'\d{4}-\d\d-\d\d',meta['post-security-patch-level']) is not None,'wrong signed release identity')
            require(sha(tf.read('IMAGES/boot.img'))==sha(z.read('boot.img'))==doc['signed_boot_sha256'] and
                    sha(tf.read('OTA/bin/updater'))==BINARY_DIGEST,'wrong signed boot or updater')
            require(set(proof['partitions'])==set(signed_proof['partitions'])==set(PARTS),'wrong write set')
            for part in PARTS:
                p=proof['partitions'][part]; target=signed_proof['partitions'][part]
                require(p['matches_expanded_signed_image'] and p['zero_filled_transfer_sha256']==target['logical_sha256'] and
                        p['blocks']*BLOCK==target['logical_bytes'] and p['unreferenced_blocks']==0,
                        'incomplete target readback')
        return cls(path,want,archive,doc['ota_sha256'],signed,doc['signed_target_files_sha256'],meta,
                   doc['signed_boot_sha256'],signed_proof['partitions'],cert,doc['source_lock_sha256'])

    def state(self) -> dict:
        p=self.props
        return dict(device=p['pre-device'],build=p['post-build'],build_incremental=p['post-build-incremental'],
                    timestamp=int(p['post-timestamp']),sdk_level=p['post-sdk-level'],security_patch_level=p['post-security-patch-level'])

    def expand(self,part:str,folder:Path,tool:Path)->Path:
        require(part in PARTS,'unknown partition')
        small=folder/(part+'.sparse')
        raw=folder/(part+'.raw')
        require(not raw.exists(),'refusing to overwrite image')
        with ZipFile(self.signed)as z, z.open('IMAGES/'+part+'.img') as inp,small.open('xb') as f:
            shutil.copyfileobj(inp,f,2<<20)
        sp.run([tool,small,raw],check=True)
        require(raw.stat().st_size==self.filesystems[part]['logical_bytes'] and
                digest(raw)==self.filesystems[part]['logical_sha256'],part+' sparse readback disagrees')
        small.unlink()
        return raw


def pair(source:Full, target:Full)->None:
    pre,post=source.state(), target.state()
    require(pre['timestamp']<post['timestamp'] and pre['build']!=post['build'] and pre['build_incremental']!=post['build_incremental'] and
            pre['security_patch_level']<=post['security_patch_level'] and source.cert==target.cert and source.boot!=target.boot,
            'wrong source, target order, or OTA certificate')
    for part in PARTS:
        require(source.filesystems[part]['logical_bytes']==target.filesystems[part]['logical_bytes'],'full OTA required for a layout change')


def build_part(src:mmap.mmap,dst:mmap.mmap,old:bytes,new:bytes,out:Path,part:str)->dict:
    require(part in PARTS and len(src)==len(dst) and len(src)%BLOCK==0,"invalid input partition")
    count=len(src)//BLOCK
    before,_=transfer(old,count,True)
    after,_=transfer(new,count,True)
    mask=keep(src,dst,before,after)
    # Classic Recovery may skip zero commands based on its last-command journal.
    # Supply explicit zero data as new blocks instead, which are always replayed.
    for a,b in spans(after,b'\x02+'):
        require(not any(dst[a*BLOCK:b*BLOCK]),"nonzero signed target in zero command")
        mask[a:b]=b'\x01'*(b-a)
    encoded=encode(mask)
    parsed,ranges=transfer(encoded,count,False)
    require(parsed==mask,"transfer encoding disagreement")
    require(0 in mask,"no reusable blocks, prefer the full download")
    for a,b in spans(mask,b'\x00+',512):
        require(before[a:b]==after[a:b]==b'\x01'*(b-a) and
                src[a*BLOCK:b*BLOCK]==dst[a*BLOCK:b*BLOCK],"unverified retained data")
    for a,b in spans(mask,b'\x03+',512):
        require(not any(dst[a*BLOCK:b*BLOCK]),"discarded nonzero signed bytes")
    with (out/(part+'.transfer.list')).open('xb')as f:f.write(encoded)
    with (out/(part+'.patch.dat')).open('xb'):pass
    raw=out/(part+'.new.dat')
    with raw.open('xb')as f:
        for a,b in ranges:f.write(dst[a*BLOCK:b*BLOCK])
    require(raw.stat().st_size==mask.count(1)*BLOCK,"wrong new stream size")
    packed=out/(part+'.new.dat.br')
    sp.run(['/usr/bin/brotli','-q','6','-o',packed,raw],check=True)
    return dict(blocks=count,new=mask.count(1),retained=mask.count(0),discarded=mask.count(3),
                zero_as_new=after.count(2),transfer_sha256=sha(encoded),stream_sha256=digest(raw),
                packed_sha256=digest(packed),compressed_bytes=packed.stat().st_size,
                from_sha256=sha(src),to_sha256=sha(dst),
                before=checks(src,mask,b'\x00+'),after=checks(dst,mask,b'[\x00\x01]+'))


def _metadata(compiler:Path, schema:Path, pre:dict, post:dict, positions:str)->tuple[bytes,bytes]:
    def state(v:dict)->str:
        return '\n'.join(k+': '+json.dumps(v[k]) for k in
                         ('device','build','build_incremental','timestamp','sdk_level','security_patch_level'))
    pb='type: BLOCK\nproperty_files { key: "ota-property-files" value: '+json.dumps(positions)+' }\n'
    pb+='precondition {\n'+state(pre)+'\n}\npostcondition {\n'+state(post)+'\n}\n'
    proto=sp.check_output([compiler,'-I',schema.parent,'--encode=build.tools.releasetools.OtaMetadata',schema],input=pb.encode())
    legacy={'ota-property-files':positions,'ota-required-cache':'0','ota-type':'BLOCK',
            'post-build':post['build'],'post-build-incremental':post['build_incremental'],
            'post-sdk-level':post['sdk_level'],'post-security-patch-level':post['security_patch_level'],
            'post-timestamp':post['timestamp'],'pre-build':pre['build'],'pre-build-incremental':pre['build_incremental'],
            'pre-device':pre['device']}
    text="".join(f'{k}={v}\n'for k,v in sorted(legacy.items())).encode('ascii')
    return text,proto


def metadata(compiler:Path,schema:Path,source:Full,target:Full)->tuple[bytes,bytes,str]:
    # WholeFileSigner sorts stored entries. Its JAR marker adds four bytes
    # to the first local header and its alignment records add six to each.
    pre=source.state()
    post=target.state()
    first,second=_metadata(compiler,schema,pre,post,' '*72)
    pos=30+len(META)+4+6
    next_pos=pos+len(first)+30+len(PROTO)+6
    ranges=f'metadata:{pos}:{len(first)},metadata.pb:{next_pos}:{len(second)}'
    require(len(ranges)<=72,"metadata offsets exceed reservation")
    text,pb=_metadata(compiler,schema,pre,post,ranges.ljust(72))
    require(len(first)==len(text)and len(second)==len(pb),"metadata sizes changed")
    return text,pb,ranges


def actual_ranges(path:Path)->str:
    entries=[]
    with ZipFile(path)as z,path.open('rb')as reader:
        for name in (META,PROTO):
            entry=z.getinfo(name)
            reader.seek(entry.header_offset)
            header=reader.read(30)
            require(header[:4]==b'PK\x03\x04'and entry.compress_type==ZIP_STORED,'bad local metadata header')
            pos=entry.header_offset+30+sum(struct.unpack_from('<HH',header,26))
            reader.seek(pos)
            require(reader.read(entry.file_size)==z.read(name),'local metadata read differs')
            entries.append(f'{name.split("/")[-1]}:{pos}:{entry.file_size}')
    return ','.join(entries)


def script(source:Full,target:Full,parts:dict[str,dict])->bytes:
    pair(source,target)
    require(set(parts)==set(PARTS),'incomplete partition selection')
    with ZipFile(source.archive)as old,ZipFile(target.archive)as new:
        reference=new.read(SCRIPT)
        gate=reference[reference.index(b'(getprop("ro.product.device")'):reference.index(b'ui_print("Target:')]
        require(sha(gate)==PRODUCT_GUARD,'changed product or slot policy')
        old_boot=old.read('boot.img');new_boot=new.read('boot.img')
        require(sha(old_boot)==source.boot and sha(new_boot)==target.boot and
                len(old_boot)==len(new_boot)==BOOT_BYTES,'unverified boot')
    full=[(0,BOOT_BYTES//BLOCK)]
    device='add_slot_suffix("/dev/block/by-name/boot")'
    def verify(path:str, record:dict, message:str)->str:
        require(re.fullmatch('[0-9a-f]{40}',record['hash']) is not None,'invalid range digest')
        require(re.fullmatch('[0-9,]+',record['ranges']) is not None,'invalid range encoding')
        return f'range_sha1({path}, "{record["ranges"]}") == "{record["hash"]}" || abort("{message}");'
    def boot_check(data:bytes,msg:str)->str:
        return verify(device,dict(hash=range_digest(data,full),ranges=wire(full)),msg)
    # Do not rely on a boot ramdisk's build properties for source identity.
    # The check covers the exact 64 MiB installed boot including its release footer.
    checks_before=[
       gate.decode('ascii').strip().replace('This K1 full OTA','This incremental OTA'),
       f'ui_print("Source: {source.state()["build"]}");',
       f'ui_print("Target: {target.state()["build"]}");',
       'ui_print("Verifying source boot and retained blocks...");',
       boot_check(old_boot,'E3118: Source boot mismatch. Use the full update.'),
       *[f'assert(unmap_partition("{part}"));' for part in PARTS],
    ]
    writes=[]
    after=['ui_print("Checking updated partitions...");']
    for p in PARTS:
        record=parts[p]
        require(record['from_sha256']==source.filesystems[p]['logical_sha256'] and
                record['to_sha256']==target.filesystems[p]['logical_sha256'] and
                record['before'] and record['after'],'incomplete range checks')
        path=f'map_partition("{p}")'
        for r in record['before']:
            checks_before.append(verify(path,r,f'E3119: {p} source differs. Use the full update.'))
        writes.extend([f'ui_print("Updating {p}...");','show_progress(0.30, 0);',
                       f'block_image_update({path}, package_extract_file("{p}.transfer.list"), "{p}.new.dat.br", "{p}.patch.dat") || abort("E3120: Failed to update {p}.");'])
        for r in record['after']:
            after.append(verify(path,r,f'E3121: {p} readback failed. Reinstall the full update.'))
    # All source checks precede all writes. No partition reads depend on
    # an address this package can change. The boot partition is always last.
    final=['ui_print("Installing boot...");',
           f'package_extract_file("boot.img", {device}) || abort("E3122: Boot write failed.");',
           boot_check(new_boot,'E3123: Boot readback failed. Reinstall the full update.'),
           'show_progress(0.10, 10);','set_progress(1.000000);']
    return ('\n'.join(checks_before+writes+after+final)+'\n').encode('ascii')


def write_unsigned(out:Path,source:Full,target:Full,folder:Path,parts:dict,
                   metadata_pair:tuple[bytes,bytes])->None:
    with ZipFile(out,'x',allowZip64=False)as z,ZipFile(target.archive)as ref:
        for name,data in zip((META,PROTO),metadata_pair,strict=True):
            z.writestr(name,data,compress_type=ZIP_STORED)
        z.writestr(SCRIPT,script(source,target,parts),compress_type=ZIP_DEFLATED)
        for name in (BINARY,'boot.img'):
            z.writestr(name,ref.read(name),compress_type=ZIP_DEFLATED)
        for p in PARTS:
            r=parts[p]
            packed=pinned(folder/(p+'.new.dat.br'),r['packed_sha256'])
            listing=pinned(folder/(p+'.transfer.list'),r['transfer_sha256'])
            z.write(packed,packed.name,compress_type=ZIP_STORED)
            z.write(listing,listing.name,compress_type=ZIP_DEFLATED)
            z.writestr(p+'.patch.dat',b'',compress_type=ZIP_DEFLATED)
    require(out.stat().st_size<target.archive.stat().st_size,'no download saving')
