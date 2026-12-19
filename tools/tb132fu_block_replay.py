#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify signed or pre-sign TB132FU classic incremental payloads on the host."""
from __future__ import annotations
import hashlib
import mmap
import re
import shutil
import subprocess as sp
import tempfile
from pathlib import Path
from zipfile import ZipFile

from tb132fu_block_delta import (Full, BLOCK, PARTS, BINARY, BOOT_BYTES, SCRIPT, META, PROTO, CERT,
                                 pair, transfer, digest, pinned, sha, range_digest, parse_ranges,
                                 require, actual_ranges, audit_entries, script, spans)


def groups(rows: list[dict], count:int, mask:bytearray, types:set[int]) -> list[tuple[list,str]]:
    seen=bytearray(count)
    out=[]
    for group in rows:
        ranges=parse_ranges(group['ranges'],count)
        for a,b in ranges:
            require(not any(seen[a:b]) and set(mask[a:b])<=types,"invalid range proof")
            seen[a:b]=b'\1'*(b-a)
        out.append((ranges,group['hash']))
    require(sum(seen)==sum(mask.count(x) for x in types),"incomplete range coverage")
    return out


def validate_ranges(image, proofs:list[tuple[list,str]])->bool:
    return all(range_digest(image,r)==expected for r,expected in proofs)


def replay_part(src:Path,dst:Path,plan:dict,z:ZipFile,part:str,tmp:Path)->dict:
    require(part in PARTS,"unrecognized partition")
    n=plan["blocks"]
    require(src.stat().st_size==dst.stat().st_size==n*BLOCK,"wrong geometry")
    raw=z.read(part+'.transfer.list')
    require(sha(raw)==plan['transfer_sha256'],"wrong transfer list")
    mask,writes=transfer(raw,n,False)
    require(2 not in mask and z.read(part+'.patch.dat')==b'', "no zero or patch operations allowed")
    before=groups(plan['before'],n,mask,{0})
    after=groups(plan['after'],n,mask,{0,1})
    with tempfile.TemporaryDirectory(dir=tmp,prefix=part+'-verification-')as temp:
        folder=Path(temp)
        br=folder/'stream.br'
        with z.open(part+'.new.dat.br')as fi,br.open('xb')as fo:
            shutil.copyfileobj(fi,fo,2<<20)
        pinned(br,plan['packed_sha256'])
        # Copy the actual predecessor, then replay only commands from the candidate.
        old=folder/'replay.img'
        shutil.copyfile(src,old)
        pinned(old,plan['from_sha256'])
        with old.open('r+b')as f,mmap.mmap(f.fileno(),0)as img:
            require(validate_ranges(img,before),'source check failed before writes')
            # Perturb a byte on every separately verified group and restore it.
            for ranges,h in before:
                j=ranges[0][0]*BLOCK
                img[j]^=1
                require(range_digest(img,ranges)!=h,'bad shared data was accepted')
                img[j]^=1
            # Model a power interruption inside a new-data write. Source
            # guards depend only on retained blocks. All new commands replay.
            for i in {0,len(writes)//2,len(writes)-1}:
                start=writes[i][0]*BLOCK
                img[start:start+727]=b'\xa5'*727
            require(validate_ranges(img,before),'partial-write restart needs stashed input')
            # Discard has unspecified readback. It must not participate in
            # either range guard or provide any data to a command.
            erased=list(spans(mask,b'\x03+',256))
            for a,b in erased:
                img[a*BLOCK:b*BLOCK]=b'\xef'*((b-a)*BLOCK)
            compressed=hashlib.sha256()
            with sp.Popen(['/usr/bin/brotli','-dc',br],stdout=sp.PIPE)as child:
                try:
                    for a,b in writes:
                        size=(b-a)*BLOCK
                        data=child.stdout.read(size)
                        require(len(data)==size,'incomplete new-data stream')
                        compressed.update(data)
                        img[a*BLOCK:b*BLOCK]=data
                    require(not child.stdout.read(1) and child.wait(timeout=12)==0,"invalid Brotli extent")
                finally:
                    if child.poll() is None: child.terminate()
            require(compressed.hexdigest()==plan["stream_sha256"],'decoded stream differs')
            require(validate_ranges(img,before) and validate_ranges(img,after),'readback failure')
            j=writes[-1][1]*BLOCK-1
            img[j]^=1
            require(not validate_ranges(img,after),'damaged result accepted')
            img[j]^=1
            for a,b in erased:
                img[a*BLOCK:b*BLOCK]=bytes((b-a)*BLOCK)
            require(sha(img)==plan['to_sha256']==digest(dst),'target differs from full signed image')
            return dict(logical_sha256=sha(img),retained=mask.count(0),written=mask.count(1),erase=mask.count(3),
                        negative_source_groups=len(before),interrupted_new_replay=True,post_damage_rejected=True)


def validate_program(text:bytes)->None:
    s=text.decode('ascii')
    calls=re.findall(r'\b([A-Za-z_][A-Za-z0-9_]*)\s*\(',s)
    require(set(calls)<={'abort','getprop','ui_print','assert','unmap_partition','range_sha1','add_slot_suffix',
            'map_partition','block_image_update','package_extract_file','show_progress','set_progress'},'unsupported installer command')
    for item in ('ro.boot.flash.locked") == "0"', 'ro.boot.slot_suffix") == "_a"',
                 'ro.boot.verifiedbootstate") == "orange"', 'ro.boot.vbmeta.device_state") == "unlocked"'):
        require(s.count(item)==1 and s.index(item)<s.index('range_sha1('),'missing slot A or unlock check')
    require(s.count("block_image_update(")==3 and s.count("unmap_partition(")==3 and
            s.count('package_extract_file("boot.img", add_slot_suffix("/dev/block/by-name/boot"))')==1,
            'invalid write set')
    first=s.index('block_image_update(')
    final=s.index('package_extract_file("boot.img"')
    require(s.index('Source boot mismatch')<first and s.index('Checking updated partitions')>s.rindex('block_image_update(') and
            s.rindex('range_sha1(add_slot_suffix(')>final,'bad boot order')
    for part in PARTS:
        require(s.rindex(part+' source differs')<first and
                s.index(part+' readback failed')<final and
                s.count(f'block_image_update(map_partition("{part}")')==1,'wrong partition ordering')


def replay(ota:Path,source:Full,target:Full,parts:dict,images:Path,expected_meta:tuple[bytes,bytes,str],tmp:Path,signed:bool=True)->dict:
    pair(source,target)
    known=script(source,target,parts)
    validate_program(known)
    out={}
    with ZipFile(ota)as z,ZipFile(source.archive)as old,ZipFile(target.archive)as full:
        if signed:
            audit_entries(z)
            require(z.read(CERT)==old.read(CERT)==full.read(CERT),'OTA certificate mismatch')
            require(actual_ranges(ota)==expected_meta[2],'metadata offsets mismatch')
        require(z.read(SCRIPT)==known and z.read(BINARY)==full.read(BINARY),'unapproved installer')
        require(z.read(META)==expected_meta[0] and z.read(PROTO)==expected_meta[1],'metadata differs')
        require(sha(z.read('boot.img'))==target.boot and z.read('boot.img')==full.read('boot.img'),'wrong boot payload')
        boot=bytearray(old.read('boot.img'))
        before=range_digest(boot,[(0,BOOT_BYTES//BLOCK)])
        require(before.encode()in known,'source boot requirement missing')
        boot[-8]^=1
        require(range_digest(boot,[(0,BOOT_BYTES//BLOCK)])!=before,'modified source boot accepted')
        for name in PARTS:
            src=images/'from'/(name+'.raw')
            dest=images/'to'/(name+'.raw')
            r=parts[name]
            # Retained data must have been explicit in BOTH signed full streams.
            om,_=transfer(old.read(name+'.transfer.list'),r['blocks'],True)
            nm,_=transfer(full.read(name+'.transfer.list'),r['blocks'],True)
            pm,_=transfer(z.read(name+'.transfer.list'),r['blocks'],False)
            require(all(om[i]==nm[i]==1 if v==0 else nm[i]==3 if v==3 else nm[i] in (1,2)
                        for i,v in enumerate(pm)),'changed partition allocation')
            out[name]=replay_part(src,dest,r,z,name,tmp)
            print('Replayed',name,'including interrupted-work and negative cases',flush=True)
    return dict(partitions=out,slot='a',boot=target.boot,modified_boot_rejected=True,source=source.state(),
                target=target.state(),size=ota.stat().st_size,sha256=digest(ota),stash=0,physical=False)
