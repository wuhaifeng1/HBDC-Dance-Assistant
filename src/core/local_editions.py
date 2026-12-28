"""Index explicit adjacent word timings locally, never network suggestions.

Keep only a pointer and hashes. Removal or editing of either source file
invalidates the pointer. No sibling directory search or fuzzy fingerprint.
"""
from pathlib import Path
import hashlib
import re

from ctc_clock import cues
from ingest import readtext, linked
from second_pass import validate
from single import digest


def _read(path, duration):
    if (not path.is_absolute() or path.drive.startswith('\\\\') or
            path.suffix.casefold() not in ('.mp3','.ogg','.wav','.flac') or
            any(linked(f) for f in (path,*path.parents))):
        return
    lrc=path.with_suffix('.lrc')
    if not lrc.is_file() or linked(lrc) or not 0<lrc.stat().st_size<=500000:return
    body=readtext(lrc.read_bytes())
    if not body or len(body)>130000:return
    rows=cues(body)
    if not 1<=len(rows)<=1200 or len(rows)!=len(body.splitlines()):return
    if sum(len(r['words']) for r in rows)>5000:return
    validate(body,duration)
    return body,hashlib.sha256(body.encode()).hexdigest()


def _file(cache,key):
    if not re.fullmatch('[a-f0-9]{64}',key):raise ValueError('音频摘要无效')
    return Path(cache)/'本地逐字词索引'/(key+'.json')


def remember(cache,folder,results):
    """Run only after publication. Conflicting locations cannot vote by order."""
    from full_review import _save, _read as cached
    for task,a,p in results:
        if (not task.get('relative') or not task.get('sidecar') or task.get('borrowed') or task.get('chartName')
                or p.get('mode')!='local' or not p.get('fullLyrics',{}).get('locked')
                or not p.get('fullLyrics',{}).get('complete')):continue
        try:
            path=Path(folder)/task['relative']
            if not path.resolve().is_relative_to(Path(folder).resolve()):continue
            value=_read(path,a['duration'])
            if not value or value[0]!=task['sidecar'].strip():continue
            key=task['digest']
            if digest(path)!=key:continue
            f=_file(cache,key)
            records=cached(f,key) or {}
            if not isinstance(records,dict):records={}
            records[str(path)]=value[1]
            _save(f,key,dict(list(records.items())[-8:]))
        except (OSError,TypeError,ValueError,KeyError,RuntimeError,OverflowError):continue


def fallback(cache,t,a,p,matcher):
    if (p.get('mode')!='beats' or t.get('sidecar') or a.get('embedded') or
            t.get('digest')!=a.get('digest')):return p
    from full_review import _read as cached
    try:
        key=t['digest']
        records=cached(_file(cache,key),key)
        if not isinstance(records,dict) or not 1<=len(records)<=8:return p
        texts=set()
        for filename,checksum in records.items():
            path=Path(filename)
            if not path.is_absolute() or path.drive.startswith('\\\\'):return p
            if not path.is_file() or not path.with_suffix('.lrc').is_file():continue
            value=_read(path,a['duration'])
            if not value or value[1]!=checksum:return p
            if digest(path)==key:texts.add(value[0])
        if len(texts)!=1:return p
        body=texts.pop()
        candidate=matcher.pick(dict(t,sidecar=body),a,[])
        if candidate.get('mode')!='local':return p
        # Only reuse a file the normal parser can display losslessly.
        if cues(candidate['lrc'])!=cues(body):return p
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,OverflowError):return p
    t.update(sidecar=body,borrowed=True)
    label='同一录音的本地逐字歌词（原曲和歌词均已核验）'
    candidate.update(local_name=label,recovery=dict(exactLocal=True))
    return candidate

