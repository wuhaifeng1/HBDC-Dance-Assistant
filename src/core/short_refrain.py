"""Validate two omitted short English refrains against both actual occurrences.

A shared melody is just a search cue. Require the same selected phrase with
matching neighbours at both positions and independent evidence in each gap.
"""
from collections import defaultdict
from difflib import SequenceMatcher
import re
import numpy as np
from backing_parts import _CONTRAST
from ctc_clock import cues,samples
from full_evidence import align,infer,Local
from full_gaps import _key,_parse,_words,_valid
from gap_recovery import _target_language
from repeat_clock import _align
from reprise import _audible
from section_proof import _controls


def _sensitive(token):
    return _CONTRAST.fullmatch(token) or token in {
        'nor','none','without','neither','nothing','nobody','cannot','isnt',
        'never','you','your','her','me','my','him','his','we','us','our',
        'ours','he','she','they','them','their','mine','yours','hers'
    }


def candidates(src,rows,group=False):
    """Only consider complete missing lines. Both flanks must still be
    present in order on the projected timeline, including across wraps."""
    if not (8<=len(src)<=300 and 6<=len(rows)<=350):return []
    if sum(len(r['words'])==2 for r in src)<2:return []
    ref=[w for r in src for w in _words(r)]
    actual=[w for r in rows for w in _words(r)]
    if max(len(ref),len(actual))>3200:return []
    edits=SequenceMatcher(None,ref,actual,autojunk=False)
    if edits.ratio()<.85:return []
    missing={(i,j):k for op,i,j,k,_ in edits.get_opcodes() if op=='delete'}
    projected={};k=0
    for i,r in enumerate(rows):
        projected[k]=i
        k+=len(r['words'])
    groups=defaultdict(list)
    j=0
    for i,r in enumerate(src):
        key=tuple(_words(r))
        j+=len(key)
        if (len(key)!=2 or not 0<i<len(src)-1 or not 1.6<=r['end']-r['start']<=5
                or len(set(key))!=2 or len(key[0])<2 or not 6<=len(key[1])<=16 or len(key[0])>7
                or any(_sensitive(x) for x in key)
                or not re.fullmatch(r"[a-zA-Z ]+[,.!?]?",r.get('text','').strip())
                or any(r.get(f) for f in ('background','echo','_unmapped'))):
            continue
        pos=missing.get((j-2,j))
        slot=projected.get(pos)
        if not slot or slot>=len(rows):continue
        prev,nxt=src[i-1],src[i+1]
        left,right=_words(prev),_words(nxt)
        if (min(len(left),len(right))<3 or pos<len(left) or actual[pos-len(left):pos]!=left
                or actual[pos:pos+len(right)]!=right):continue
        if group and not _target_language(ref,max(0,j-12),min(len(ref),j+10)):continue
        a,b=rows[slot-1]['end'],rows[slot]['start']
        if (r['start']-a<.2 or r['start']-a>6.5 or abs(b-r['end'])>.48
                or abs(nxt['start']-b)>.48 or nxt['start']-r['start']>5.):continue
        groups[key,tuple(right)].append(dict(r=r,slot=slot,lo=a,hi=b))
    return [pair for pair in groups.values() if len(pair)==2][:2]


def _read(local,r,src,speed=1.,lead=1.30,control=True):
    """A single small inference supplies free labels, target and controls."""
    local.cancel()
    lo=max(0,round((r['start']-lead)*16000))
    y=local.x[lo:round((r['end']+1.06)*16000)]
    if speed!=1.:
        y=np.interp(np.arange(0,len(y),speed),np.arange(len(y)),y).astype('f')
    raw=infer(local.clock,y,'en')
    free=[]
    for j,c in enumerate(raw.argmax(1)):
        label=local.clock.vocab.get(int(c),'')
        u=lo/16000+j*local.clock.stride*.01*speed
        if c and r['start']-.35<=u<r['end']-.18 and re.fullmatch('[▁a-zA-Z]+',label):
            free.append((round(u,3),_key(label)))
    if not control:return free
    def read(q):return align(local.clock,raw,lo/16000,q,speed)
    def score(v):return sum(z[1] for z in v)/len(v)
    hits=read(r)
    controls=[score(v) for q in _controls(r,src) if _valid(v:=read(q),len(q['words']))]
    if not _valid(hits,2) or len(controls)<3:return
    return hits,score(hits)-max(controls),free


def _distinct(word,time,hints):
    # Require an exact independent word, or a single missing interior letter.
    # The latter cannot supply text or decide a variant by itself.
    forms={word}|{word[:i]+word[i+1:] for i in range(2,len(word)-2)}
    for i,(at,w) in enumerate(hints):
        if abs(at-time)>.3:continue
        if w in forms:return True
        if i+1<len(hints):
            u,nextword=hints[i+1]
            if 0<u-at<=1.6 and w+nextword in forms:return True
    return False


def _probe(job,src,local,guide,channels):
    r=job['r'];first,last=_words(r)
    views=[_read(local,r,src),_read(local,r,src,.944,1.57)]
    if not all(views) or min(v[1] for v in views)<1.2:return
    a,b=(v[0] for v in views)
    if any(abs(u[0]-v[0])>.16 for u,v in zip(a,b)):return
    # A multi-piece word reports the worst individual sub-token rank, which
    # can fluctuate with numerical precision. Require the explicit independent
    # spelling below for that word instead of thresholding the weakest rank.
    if any(z[1]<-9.5 for view in (a,b) for z in view):return
    if any(view[0][2]>45 for view in (a,b)):return
    times=[round((u[0]+v[0])*.5,3) for u,v in zip(a,b)]
    if (not job['lo']<=times[0]<times[1]<job['hi']-.65
            or abs(times[0]-r['start'])>.32 or not .15<=times[1]-times[0]<=1.1
            or not _audible(local.x,times)):return
    if not any(w==first and abs(u-times[0])<=.2 for _,_,free in views for u,w in free):return
    evidence='guide' if _distinct(last,times[1],guide) else ''
    if not evidence and any(_distinct(last,times[1],z[2]) for z in views):evidence='mix'
    if not evidence:
        for side,ch in enumerate(channels):
            free=_read(ch,r,src,control=False)
            if _distinct(last,times[1],free):
                evidence='channel '+str(side+1)
                break
    if not evidence:return
    return dict(times=times,evidence=evidence,margin=round(min(v[1] for v in views),2))


def _consistent(pair,p,witnesses,delta):
    target=_words(pair[0]['r'])
    for job in pair:
        at=job['r']['start']
        for kind,layout,*_ in p.get('_layouts',[]):
            if kind!='parallel':continue
            for z in layout:
                if (not z.get('background') and not z.get('_unmapped') and
                        abs(z['start']-at)<.46 and len(z.get('words',[]))>=2 and
                        _words(z)[:2]!=target):
                    return False
        # Another provider may merge a two-word cue with the following line.
        # Do not use its timings for display.
        if witnesses:
            alternatives=[_words(r)[:2] for layout in witnesses for r in layout
                          if abs(r['start']+delta-at)<.85 and not r.get('background')]
            if not alternatives or any(z!=target for z in alternatives):return False
    return True


def restore(p,a,t,rows,local,transcript):
    """Commit both occurrences together without moving existing words."""
    rec=p.get('record') or {}
    if (not rows or not local or not getattr(local,'clock',None) or not t.get('path')
            or not 20<=a['duration']<=900 or p.get('mode')!='online' or not rec.get('titleMatch') or not rec.get('artistMatch')
            or rec.get('artistConflict') or t.get('sidecar') or t.get('borrowed')
            or a.get('embedded') or a.get('source')!='asr'
            or p.get('backing') or p.get('noteOverlap') or (p.get('fullLyrics') or {}).get('locked')):
        return rows,[],[]
    layout=next((z for z in p.get('_layouts',[]) if z[0]=='selected'),None)
    if not layout or len(layout[2])<5 or len(layout[3])<3:return rows,[],[]
    src=layout[1]
    pairs=candidates(src,rows,t.get('groupDance'))
    if not pairs:return rows,[],[]
    # Cross-check exact text against alternate time layouts of this recording.
    # A clipped edit must also have an independently selected published version.
    delta=(p.get('recovery') or {}).get('partialOffset')
    witnesses=[_parse(body,t.get('title','')) for body in (p.get('offsetReferences') or [])[:2]]
    if delta is not None and not witnesses:return rows,[],[]
    if (p.get('stats') or {}).get('partial') and delta is None:return rows,[],[]
    pairs=[pair for pair in pairs if _consistent(pair,p,witnesses,delta or 0.)]
    if hasattr(local,'includes'):
        pairs=[pair for pair in pairs if any(local.includes(j['r']['start'],j['hi']) for j in pair)]
    # A strong local negation or pronoun points to another rendition. Even
    # when the melody matches, do not supply the selected text in its place.
    pairs=[pair for pair in pairs if not any(
        job['r']['start']-.15<=u<job['hi']-.2 and q>=.72 and _sensitive(_key(w))
        for job in pair for u,w,q in transcript if not w.startswith('<'))]
    if not pairs:return rows,[],[]
    guide=[(w['start'],_key(w['text'])) for r in cues(a.get('lrc') or '') for w in r['words']]
    local.cancel()
    try:stereo=samples(t['path'],stereo=True)
    except (ValueError,OSError,RuntimeError):return rows,[],[]
    if abs(len(local.x)-len(stereo))>800 or abs(len(local.x)/16000-a['duration'])>.075:return rows,[],[]
    channels=[Local(local.clock,stereo[:,k],local.cancel) for k in range(2)]
    inserts={};events=[]
    for pair in pairs:
        local.cancel()
        left,right=pair
        lag=right['r']['start']-left['r']['start']
        if lag<9 or abs(right['hi']-left['hi']-lag)>.42:continue
        span=min(z['r']['end']-z['r']['start'] for z in pair)-.54
        start=left['r']['start']
        match=_align(stereo,np.array([start,start+span]),lag)
        if not match or abs(match[0]-lag)>.2 or match[1]<.53:continue
        probes=[_probe(job,src,local,guide,channels) for job in pair]
        if not all(probes) or any(abs(y-x-match[0])>.13
                for x,y in zip(probes[0]['times'],probes[1]['times'])):continue
        for job,probe in zip(pair,probes):
            words=[dict(text=w['text'],start=u)for w,u in zip(job['r']['words'],probe['times'])]
            end=round(min(job['r']['end'],job['hi']-.08),3)
            inserts[job['slot']]=dict(start=words[0]['start'],end=end,words=words)
            events.append(dict(kind='短句复唱',start=words[0]['start'],end=end,addedRows=1,words=2,
                               detail='两处复唱的前后句和频谱吻合，各自有短窗听写与双重定位依据。请核对拖音收尾。',
                               similarity=round(match[1],3),**probe))
    out=rows[:]
    for i in sorted(inserts,reverse=True):out.insert(i,inserts[i])
    return out,events,[]
