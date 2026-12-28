"""Find short answers and refrain endings within this recording only.

Identical neighbours predict a place to listen.  A cue is eligible only if
its wording is already displayed elsewhere AND supported by this edition.
All comparisons are against the unmodified input.  A recovered phrase can
never serve as a clock or a template for another recovery.
"""
from bisect import bisect_left
from collections import defaultdict
from statistics import median
from math import isfinite
import re

import numpy as np

from backing_parts import _CONTRAST, _FORBIDDEN, _duplicate, _norm, _printed
from full_gaps import _supported
from repeat_clock import _spectrum
from reprise import _audible
from timeline_repair import _CREDITS


def _chant_clock(x,row,step):
    """Require a distinct local peak for each repetition, not just a regular beat."""
    at=row['start']
    n=round(100*min(row['end']-at,row['words'][-1]['start']-at+.28))
    radius=24
    src=_spectrum(x,at-.03,n)
    dst=_spectrum(x,at+step-.03-radius*.01,n+2*radius)
    if src is None or dst is None:return
    scores=np.einsum('tf,kft->kt',src,np.lib.stride_tricks.sliding_window_view(dst,n,axis=0))
    avg=scores.mean(1);pos=int(avg.argmax())
    if (not 3<=pos<=2*radius-3 or avg[pos]<.46 or avg[pos]-np.median(avg)<.105 or
            min(part.mean() for part in np.array_split(scores[pos],3))<.32):return
    return step+(pos-radius)*.01


def _chant_read(r,step,local,tx):
    from full_gaps import _valid
    trial=dict(r,start=round(r['start']+step,3),end=round(r['end']+step,3))
    a,b=[local(trial,s,pad) for s,pad in [(1.,1.31),(.95,1.55)]]
    n=len(r['words'])
    if not _valid(a,n) or not _valid(b,n):return
    measured=[]
    for w,u,v in zip(r['words'],a,b):
        if abs(u[0]-v[0])>.09 or max(u[2],v[2])>9 or min(u[1],v[1])< -6:return
        at=round((u[0]+v[0])/2,3)
        # This is only the search window. The actual repeat must match the
        # independently measured spectral delay for every word below.
        if abs(at-w['start']-step)>.20:return
        measured.append(dict(text=w['text'],start=at))
    if any(v['start']-u['start']<.095 for u,v in zip(measured,measured[1:])):return
    if any(measured[0]['start']-.04<=u<=measured[-1]['start']+.12 and q>=.68
           and not z.startswith('<') and _norm(z) and not any(
               _norm(z)==_norm(w['text']) and abs(u-w['start'])<.16 for w in measured)
           for u,z,q in tx):return
    return dict(start=measured[0]['start'],words=measured)


def chants(p,a,t,rows,local,tx,confirmed=()):
    """Verify an isolated rapid call followed by at least two complete repeats."""
    from ctc_clock import cues,samples
    if (p.get('mode')!='online' or p.get('noteOverlap') or p.get('backing') or
            (p.get('record') or {}).get('artistConflict') or not (p.get('stats') or {}).get('pass')):
        return rows,[],[]
    def tokens(r):return tuple(_norm(w['text']) for w in r['words'])
    initial=[(r['start'],tokens(r)) for r in cues(p.get('lrc',''))]
    # A recovered call is eligible only if it was directly confirmed
    # against the source recording. Never chain inferred repetitions.
    initial.extend((r['start'],tokens(r)) for r in confirmed)
    stereo=None;out=rows[:];events=[];budget=3
    for j in range(len(rows)-2,-1,-1):
        r,following=rows[j:j+2]
        if not 3<=len(r['words'])<=6:continue
        key=tokens(r);beat=r['end']-r['start']
        if not (.8<=beat<=1.65 and len(set(key))>=3 and max(map(len,key))>=4
                and all(re.fullmatch('[a-z]+',v) for v in key)
                and not any(_CONTRAST.fullmatch(v) for v in key)
                and any(k==key and abs(at-r['start'])<.16 for at,k in initial)):continue
        gap=following['start']-r['start']
        count=round(gap/beat)
        if not (3<=count<=5 and abs(gap/beat-count)<.42 and
                .54<=r['words'][-1]['start']-r['start']<=beat-.13):continue
        if not budget:break
        budget-=1
        if stereo is None:stereo=samples(t['path'],stereo=True)
        shifts=[_chant_clock(stereo,r,i*beat) for i in range(1,count)]
        if not all(shifts) or any(abs(u-v-shifts[0])>.08 for v,u in zip(shifts,shifts[1:])):continue
        original=_chant_read(r,0,local,tx)
        if not original:continue
        replies=[_chant_read(r,round(i*beat,3),local,tx) for i in range(1,count)]
        if not all(replies):continue
        if any(abs(w['start']-u['start']-d)>.105 for z,d in zip(replies,shifts)
                for w,u in zip(z['words'],original['words'])):continue
        block=[dict(r)]+replies
        for z,q in zip(block,block[1:]+[following]):z['end']=q['start']
        if any(not .15<=z['end']-z['words'][-1]['start']<=.8 for z in block):continue
        out[j:j+1]=block
        events.append(dict(kind='连续口号',start=r['start'],end=following['start'],
                           addedRows=count-1,words=len(key)*(count-1),
                           detail='原句与后续每一遍分别通过局部核词和声谱比对，请回听重复次数。'))
    return out,events[::-1],[]


def _eligible(row,key,source):
    words=row['words']
    if (not 2<=len(key)<=8 or not all(key) or len(''.join(key))<3
            or row.get('echo') or ''.join(key) not in source):
        return False
    text=_printed(row).strip()
    if (_FORBIDDEN.search(text) or _CREDITS.search(text)
            or re.search(r'[()（）:：]',text) or not re.search('[a-zA-Z一-龥가-힣]',text)
            or sum(1 if ord(c)>255 else .46 for c in text)>16):
        return False
    return (.35<=words[-1]['start']-row['start']<=2.8
            and all(.065<=v['start']-u['start']<=1.1 for u,v in zip(words,words[1:]))
            and row['end']>words[-1]['start'] and not any(_CONTRAST.fullmatch(k) for k in key[:-1]))


def _jobs(rows,source,duration):
    """Three independent ways of finding windows. No audio decisions here."""
    starts=[r['start'] for r in rows]
    keys=[tuple(_norm(w['text']) for w in r['words']) for r in rows]
    valid=[_eligible(r,k,source) for r,k in zip(rows,keys)]
    where=defaultdict(list)
    for i,k in enumerate(keys):
        if len(k)>=2 and len(''.join(k))>=3 and all(k):
            where[k].append(i)
    # A very frequent one-syllable chant is not a useful location anchor.
    where={k:v for k,v in where.items() if 2<=len(v)<=16}
    jobs=[]

    def add(kind,indices,at,group):
        if not all(valid[j] for j in indices):return
        j=indices[0]
        span=rows[j]['words'][-1]['start']-starts[j]
        if not .4<=at<duration-span-.15:return
        pos=bisect_left(starts,at)
        nearby=rows[max(0,pos-2):pos+3]
        if any(abs(r['start']-at)<.54 for r in nearby):return
        if _duplicate(_printed(rows[j]),at,at+span+.09,nearby):return
        if kind!='answer' and any(r['words'][-1]['start']>at+.08
                and r['start']<at+span-.12 for r in nearby):return
        jobs.append((kind,indices,at,group))

    # A short answer can exist only once in the current text. Demand the
    # same two *different* surrounding lines in a separate passage.
    for j in range(1,len(rows)-1):
        if not valid[j] or keys[j-1]==keys[j+1] or starts[j+1]-starts[j-1]>8:continue
        for h in where.get(keys[j-1],()):
            if h+1>=len(rows) or keys[h+1]!=keys[j+1]:continue
            a,b=starts[h]-starts[j-1],starts[h+1]-starts[j+1]
            if abs(a)>8 and abs(a-b)<.24:
                add('answer',(j,),starts[j]+(a+b)*.5,(j,h))

    # Recurrent clipped samples. Require two observed copies of the short
    # phrase and two matching calls at the same cadence. The half-period
    # is merely a second window, never evidence of a sung answer by itself.
    for key,ids in where.items():
        if len(set(key))<2 or len(key)>7:continue
        for i,j in zip(ids,ids[1:]):
            period=starts[j]-starts[i]
            if (not 2.2<=period<=8.5 or not i or not valid[i] or not valid[j]
                    or max(rows[h]['words'][-1]['start']-starts[h] for h in (i,j))>1.38
                    or any(_CONTRAST.fullmatch(k) for k in key)):continue
            call=keys[i-1]
            if call==key or call!=keys[j-1] or call not in where:continue
            delta=starts[j-1]-starts[i-1]
            offset=starts[i]-starts[i-1]
            if abs(delta-period)>.29 or not .5<offset<period*.78:continue
            for m,n in zip(where[call],where[call][1:]):
                span=starts[n]-starts[m]
                if abs(span-period)>.29:continue
                step=(period+span)/2
                for k in range(7):
                    add('sample',(i,j),starts[m]+offset+k*step/2,(i,j))
                # A missing final call needs two independent templates too.
                if len(where[call])>=4 and m!=i-1 and abs(starts[m]-starts[i-1])>3*step:
                    add('call',(i-1,j-1),starts[n]+step,(i-1,j-1))

    # A repeated run cut off at the end. The lag between two complete
    # renditions only suggests search windows for a third. Each line needs
    # both acoustic matches, and adjacent lines must confirm the same lag.
    for i,k in enumerate(keys):
        for j in where.get(k,()):
            if j<=i or starts[j]-starts[i]<8:continue
            lag=starts[j]-starts[i]
            if i and keys[i-1]==keys[j-1] and abs(starts[j-1]-starts[i-1]-lag)<.36:continue
            pairs=[]
            for h in range(min(j-i,len(rows)-j,16)):
                if keys[i+h]!=keys[j+h] or abs(starts[j+h]-starts[i+h]-lag)>.43:break
                pairs.append((i+h,j+h))
            if len(pairs)<3 or len({keys[q] for q,_ in pairs})<2:continue
            shift=2*median(starts[b]-starts[a] for a,b in pairs)
            if starts[pairs[-1][0]]+shift<rows[-1]['end']-4:continue
            for a,b in pairs:
                at=starts[a]+shift
                add('run',(a,b),at,(i,j))

    # A syllabic pickup can also repeat on the near side of an outro.
    for i in range(len(rows)-2):
        if len(set(keys[i]))!=1 or len(keys[i])<3 or keys[i]==keys[i+1]:continue
        for j in where.get(keys[i],()):
            if j<=i+2 or j+1>=len(rows) or keys[i+1]!=keys[j+1]:continue
            lag=starts[j]-starts[i]
            if not 3<=lag<=12 or abs(starts[j+1]-starts[i+1]-lag)>.13:continue
            for h in range(i+2,min(i+5,j)):
                if set(keys[h])!=set(keys[i]) or len(keys[h])<3:break
                add('pickup',(h,),starts[h]+lag,(i,j))

    seen=defaultdict(list)
    priority={'answer':0,'run':1,'pickup':2,'call':3,'sample':4}
    count=defaultdict(int)
    for kind,idx,at,group in jobs:count[kind,group]+=1
    for job in sorted(jobs,key=lambda z:(priority[z[0]],-count[z[0],z[3]],z[2])):
        kind,idx,at,group=job
        marks=seen[kind,keys[idx[0]]]
        if not any(abs(at-u)<.43 for u in marks):
            marks.append(at)
            yield job


def _measure(x,r,at,templates):
    """Compare changing spectral detail in three parts of the *answer*.

    Ignore steady tones. Require a distinct lag, independent support in the
    lower and upper bands and a matching centre, onset and ending. A loud
    drum transient or agreement only on the neighbouring lyric is unsafe.
    """
    s=r['start']
    n=round(100*min(r['end']-s,r['words'][-1]['start']-s+.14))
    if n<42:return
    radius=36
    if (s,n) not in templates:templates[s,n]=_spectrum(x,s-.035,n)
    src=templates[s,n]
    dst=_spectrum(x,at-.035-radius*.01,n+2*radius)
    if src is None or dst is None:return
    windows=np.lib.stride_tricks.sliding_window_view(dst,n,axis=0)
    scores=np.einsum('tf,kft->kt',src,windows,optimize=False)
    means=scores.mean(1)
    k=int(means.argmax())
    level=float(means[k])
    if (not 2<=k<=2*radius-2 or level<.45 or level-np.median(means)<.20
            or level-means[np.abs(np.arange(len(means))-k)>9].max()<.14):return
    thirds=np.array([part.mean(1) for part in np.array_split(scores,3,axis=1)])
    low=float(thirds[:,k].min())
    detail=float(min(thirds[:,k]-np.median(thirds,axis=1)))
    if (low<.335 or detail<.095 or
            sum(abs(int(z.argmax())-k)<=2 for z in thirds)<2):return
    for band,limit in ((slice(None,78),.36),(slice(78,None),.49)):
        a,b=src[:,band],dst[k:k+n,band]
        energy=np.sqrt((a*a).sum()*(b*b).sum())
        if energy<n*.07 or (a*b).sum()<energy*limit:return
    start=at+(k-radius)*.01
    return start,level,low,detail,float(thirds[2,k])


def _hear(kind,idx,at,rows,x,tx,templates):
    matches=[]
    for h in idx:
        z=_measure(x,rows[h],at,templates)
        if not z:return
        matches.append(z)
    r=rows[idx[0]]
    start,level,low,detail,tail=matches[0]
    keys=[_norm(w['text']) for w in r['words']]
    if kind in ('answer','pickup'):
        if level<.635 or low<.53 or detail<.21:return
        if _CONTRAST.fullmatch(keys[-1]) and (level<.69 or tail<.77):return
    else:
        other=matches[1]
        if abs(start-other[0])>(.31 if kind=='run' else .235):return
        if kind=='run':
            if level<.635 or low<.55 or detail<.245 or other[1]<.60 or other[2]<.49:return
        elif kind=='call':
            if (min(level,other[1])<.64 or min(low,other[2])<.56 or min(detail,other[3])<.27
                    or any(_CONTRAST.fullmatch(k) for k in keys)):return
        elif (max(level,other[1])<.46 or max(detail,other[3])<.16 or
              len(set(keys))<2 or any(_CONTRAST.fullmatch(k) for k in keys)):return
    times=[round(start+w['start']-r['start'],3) for w in r['words']]
    if not _audible(x[:,0],times) or not _supported(r,times,tx)[0]:return
    if any(q>=.67 and times[0]-.08<=t<=times[-1]+.16 and _norm(w) not in keys
           and (_CONTRAST.fullmatch(_norm(w)) or _norm(w) in ('he','she','him','her','他','她','你','我'))
           for t,w,q in tx):return
    return times


def _variant(donor,start,hints):
    """Don't turn 'almost the same words' into a verbatim response.

    A changed pronoun or an extra final word can be an intentional variant
    in this rendition. Keep the ordinary local text check in charge of it.
    """
    words=tuple(_norm(w['text']) for w in donor['words'])
    for at,key in hints:
        if abs(at-start)>.42 or key==words or min(len(key),len(words))<2:continue
        if len(key)==len(words):
            if sum(a!=b for a,b in zip(key,words))==1:return True
        elif abs(len(key)-len(words))==1:
            short,long=sorted((key,words),key=len)
            if any(long[:i]+long[i+1:]==short for i in range(len(long))):return True
    return False


def restore(p,a,t,rows,local,transcript):
    """Return main rows, changes, flags and only newly verified side cues."""
    duration=a.get('duration',0)
    if (not local or not 4<=len(rows)<=350 or not p.get('_layouts')
            or t.get('sidecar') or t.get('borrowed') or p.get('mode')=='beats'
            or (p.get('fullLyrics') or {}).get('locked')
            or not isfinite(duration) or not 8<=duration<=900
            or any(not r.get('words') for r in rows)):
        return rows,[],[],[]
    editions=[lines[:350] for kind,lines,*_ in p['_layouts'][:5] if kind!='parallel']
    source='|'.join(''.join('|' if r.get('_unmapped') or r.get('background') else
                    _norm(_printed(r)) for r in lines) for lines in editions)
    if not source:return rows,[],[],[]
    hints=[(r['start'],tuple(_norm(w['text']) for w in r['words']))
           for lines in editions for r in lines if r.get('words')
           and not r.get('_unmapped') and not r.get('background')]
    mono=np.asarray(local.x)
    if mono.ndim!=1 or len(mono)<16000:return rows,[],[],[]
    x=np.broadcast_to(mono[:,None],(len(mono),2))
    candidates=[];templates={}
    budget=62
    for kind,idx,at,group in _jobs(rows,source,duration):
        if budget<len(idx):break
        budget-=len(idx)
        local.cancel()
        times=_hear(kind,idx,at,rows,x,transcript,templates)
        if (times and times[-1]+.12<=duration
                and not _variant(rows[idx[0]],times[0],hints)):
            candidates.append((times[0],kind,idx[0],group,times))

    protected=[(b['start'],b['end']) for b in (p.get('backing') or [])]
    for cue in p.get('noteOverlap') or []:
        j=cue.get('line',0)
        if 0<j<len(rows):protected.append((rows[j-1]['start'],rows[j]['end']))
        if cue.get('tail') and cue.get('until') is not None:
            protected.append((cue['tail'][0]['start']-.1,cue['until']+.22))
    result=list(rows)
    changes=[];backing=[]
    for start,kind,j,group,times in sorted(candidates):
        if kind=='call':
            if not any(k=='sample' and .45<start-u<1.9 for u,k,*_ in candidates):continue
        elif kind!='answer':
            # Never extrapolate an isolated hit in a section of music.
            others=[(u,h) for u,k,h,g,_ in candidates if k==kind and g==group and abs(u-start)>.45]
            if kind=='run':
                others=[(u,h) for u,h in others if abs(h-j)<=2 and
                        abs((u-start)-(rows[h]['start']-rows[j]['start']))<.055]
            if len(others)<(2 if kind=='run' else 1):continue
        donor=rows[j];text=_printed(donor).strip()
        at=bisect_left([r['start'] for r in result],start)
        left=result[at-1] if at else None
        right=result[at]['start'] if at<len(result) else duration
        end=round(min(duration,times[-1]+min(.46,donor['end']-donor['words'][-1]['start'])),3)
        # Short samples can run straight into the next response. Bound the
        # new cue, never the previous displayed lyric or its last held note.
        end=min([end]+[u for u,*_ in candidates if times[-1]+.09<=u<end])
        if end<times[-1]+.09:continue
        overlap=left and left['end']>start or right<times[-1]+.09
        if overlap and kind!='answer':continue
        if not overlap:end=min(end,right)
        if (any(lo<end and hi>start for lo,hi in protected)
                or _duplicate(text,start,end,result) or _duplicate(text,start,end,backing)):continue
        if overlap:
            backing.append(dict(start=start,end=end,text=text))
            protected.append((start,end))
        else:
            words=[dict(text=w['text'],start=u) for u,w in zip(times,donor['words'])]
            result.insert(at,dict(start=start,end=end,words=words))
        changes.append(dict(kind='轮次应答',start=start,end=end,words=0 if overlap else len(times),
                       addedRows=0 if overlap else 1,displayWords=len(times),
                       detail='本版已有短句在另一轮出现，逐段核对发声频谱，保留已有时间。'))
    return result if changes else rows,changes,[],backing
