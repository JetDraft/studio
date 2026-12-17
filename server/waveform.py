"""Generate a compact, source-time peak envelope without loading a movie into the browser."""
import array
import json
import math
import os
import subprocess
import sys
import threading
from pathlib import Path

from .media import inspect
from .store import uid

locks=[threading.Lock() for _ in range(16)]


def waveform(media, owner, media_id):
    row=media.record(owner,media_id)
    digest=row['sha256']
    directory=media.config.data/'tasks'/'waveforms'
    directory.mkdir(exist_ok=True)
    cache=directory/(digest+'.json')
    with locks[int(digest[:3],16)%len(locks)]:
        if cache.exists():
            return json.loads(cache.read_text(encoding='utf-8'))
        source=media.path(owner,{'assetId':media_id})
        meta=row['metadata']
        if 'hasAudio' not in meta:
            meta=inspect(source)
        seconds=meta.get('durationMs',0)/1000
        if not meta.get('hasAudio') or seconds<=0: return None
        rate=4000
        per_bin=max(1,math.ceil(seconds*rate/3000))
        args=['ffmpeg','-nostdin','-v','error','-i',str(source),'-map','0:a:0','-vn','-ac','1','-ar',str(rate),'-f','s16le','pipe:1']
        with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0) as child:
            peaks=[]
            while chunk:=child.stdout.read(per_bin*2):
                values=array.array('h',chunk)
                if sys.byteorder!='little': values.byteswap()
                peaks.append(round(max(abs(min(values)),abs(max(values)))/32768,4))
            if child.wait()!=0: return None
        result=dict(values=peaks,peak=max(.015,max(peaks,default=0)),seconds=len(peaks)*per_bin/rate)
        temp=directory/(uid()+'.tmp')
        temp.write_text(json.dumps(result,separators=(',',':')),encoding='utf-8')
        temp.replace(cache)
        return result
