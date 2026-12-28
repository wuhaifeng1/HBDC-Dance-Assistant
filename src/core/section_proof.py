"""Check unfilled lines against alternate lyrics on the *same* audio window.

Only the selected, frozen layout supplies text. A neighbouring lyric, another
chorus, or a matching instrumental riff is not a licence to copy its words.
"""
from bisect import bisect_left
from collections import Counter
from statistics import median
import re

import numpy as np

from ctc_clock import cues
from full_evidence import align, infer, language
from full_gaps import _key, _parse, _supported, _valid, _words
from reprise import _audible
from sparse_sections import _agreed


def _witness(p,t,delta):
    """Confirm the selected text at the same occurrence, never import an
    alternate clock. Retain strict matches and check additional editions in
    short stretches: a two-second lead can vary after an instrumental break.
    """
    from edition_pass import _structured
    title = t.get('title','')
    raw = _parse(p.get('fullReference'),title)
    other = p.get('offsetReferences') or []
    if not 8 <= len(raw) <= 180:
        return set()
    agree = _agreed(raw,other,title)
    good = {i for i,n in agree.items() if not n} if len(agree)>=.60*len(raw) else set()
    keys = [tuple(_words(r)) for r in raw]
    starts = [r['start'] for r in raw]

    def sources():
        # The resolver has checked artist, title, length and overall text
        # of extraWitness. Identical sources cannot add multiple votes.
        seen=set()
        for body in list(other[:2])+list((p.get('extraWitness') or [])[:12]):
            if isinstance(body,str) and body not in seen:
                seen.add(body)
                yield _parse(body,title)
        for z in (p.get('editionSources') or [])[:6]:
            if not z.get('sameRelease') or z.get('selected'):
                continue
            body=z.get('lrc')
            if body and body in seen:
                continue
            if body:
                seen.add(body)
            try:
                yield _structured(z,title)
            except (KeyError,IndexError,TypeError,ValueError):
                continue

    for lines in sources():
        if not 5<=len(lines)<=350:
            continue
        # Flatten only consecutive main lyrics. A merged provider line can
        # contain the whole phrase or split it at an entirely different word.
        words=[];clock=[]
        for r in lines:
            if r.get('background') or r.get('_unmapped'):
                continue
            words.extend(_words(r))
            clock.extend(w['start'] for w in r['words'])
        if len(words)>4000 or any(x>y for x,y in zip(clock,clock[1:])):
            continue
        hits={}
        stop=0
        for i,key in enumerate(keys):
            n=len(key)
            if n<2 or not all(key):
                continue
            lo=max(stop,bisect_left(clock,starts[i]-2.12))
            hi=bisect_left(clock,starts[i]+2.121)
            loc=[k for k in range(lo,hi) if tuple(words[k:k+n])==key
                 and clock[k+n-1]<=raw[i]['end']+2.12]
            if len(loc)==1:
                hits[i]=clock[loc[0]]-starts[i]
                stop=loc[0]+n
        if (len(hits)<max(5,.53*len(raw)) or len({keys[i] for i in hits})<4
                or starts[max(hits)]-starts[min(hits)]<.52*(starts[-1]-starts[0])):
            continue
        for i,d in hits.items():
            # Require two neighbouring lines with a compatible shift. Do
            # not bridge distant refrains or let an isolated match vote.
            nearby=[j for j,v in hits.items() if 0<abs(i-j)<=4 and abs(d-v)<=.78
                    and abs(starts[i]-starts[j])<=28]
            if len(nearby)>=2 and any(abs(i-j)<=2 for j in nearby):
                good.add(i)
    return {(round(starts[i]+delta,3),keys[i]) for i in good}


def _fit(near,s):
    diffs = [(y-x,x<s) for _,x,y in near if .6<abs(x-s)<25 and abs(y-x)<.72]
    if len(diffs)<2:
        return False
    left = [d for d,prior in diffs if prior][-2:]
    right = [d for d,prior in diffs if not prior][:2]
    return bool(left and right and abs(median(left)-median(right))<=.55)


def _tail(r,prior,lo,hi,guide):
    # A provider may combine two phrases on one line. Only split behind
    # an exact visible prefix and inside a gap with a separate vocal onset.
    keys = _words(r)
    seen = _words(prior)
    if (len(seen)<3 or keys[:len(seen)]!=seen or len(keys)-len(seen)<4
            or abs(prior['start']-r['start'])>.56):
        return
    begin = r['start']+(r['end']-r['start'])*len(seen)/len(keys)
    if not lo+.45<begin<hi-1.2:
        return
    events = [(u,w) for u,w in guide if lo+.2<=u<=hi-.32]
    if (len(events)<3 or abs(events[0][0]-begin)>.8
            or not events[0][1].startswith(keys[len(seen)][:2])):
        return
    return dict(r,start=events[0][0],end=min(r['end'],hi),words=r['words'][len(seen):])


def _jobs(p,a,t,rows):
    layout = next((z for z in p['_layouts'] if z[0]=='selected'),None)
    if not layout:
        return [],[]
    _,src,near,direct = layout
    delta = (p.get('recovery') or {}).get('partialOffset')
    sparse = delta is not None
    if (len(near)<(5 if sparse else 8) or len({tuple(_words(src[i])) for i,_,_ in near})<4
            or not sparse and len(direct)<4 or sparse and not p['record'].get('artistMatch')):
        return [],[]
    guide = [(w['start'],_key(w['text'])) for r in cues(a.get('lrc','')) for w in r['words']]
    witness = _witness(p,t,delta) if sparse else set()
    if sparse and not witness:
        return [],[]
    clocks = [r['start'] for r in rows]
    frequency = Counter(tuple(_words(r)) for r in src)
    jobs = []
    for i,r in enumerate(src):
        s,e = r['start'],r['end']
        keys = tuple(_words(r))
        minimum = 3 if sparse and frequency[keys]>=2 else 4
        if (not minimum<=len(keys)<=18 or not all(keys) or len(set(keys))<3
                or not 0<s<e<=a['duration']+.05 or not 1.2<=e-s<=10
                or r.get('background') or r.get('_unmapped') or r.get('echo')
                or re.search(r'[()（）<>:：@/]|copyright|publish|recorded|studio|producer|lyrics|字幕|作曲|翻译|编曲|出品|制作|发行|词曲',r.get('text',''),re.I)
                or not re.fullmatch(r'[a-z]+|[一-龥]+|[가-힣]+',''.join(keys))
                or sparse and (round(s,3),keys) not in witness):
            continue
        if any(abs(z['start']-s)<.42 and len(_words(z))==len(keys) and tuple(_words(z))!=keys
               for kind,other,*_ in p['_layouts'] if kind=='parallel' for z in other):
            continue
        j = bisect_left(clocks,s-.60)
        tail = j<len(rows) and clocks[j]<s+.65
        if tail:
            j += 1
        lo,hi = (rows[j-1]['end'] if j else 0.),(clocks[j] if j<len(rows) else a['duration'])
        if hi-lo<1.55 or e>hi+.64:
            continue
        bounded = _fit(near,s)
        if tail:
            if (sparse or not any(0<=k-i-1<=1 and abs(y-hi)<.42 for k,_,y in near)):
                continue
            r = _tail(r,rows[j-1],lo,hi,guide)
            if not r:
                continue
        elif s<lo-.25 or (not bounded and not sparse):
            continue
        elif not bounded and frequency[keys]<2 and min(abs(y-s) for _,_,y in near)>10:
            continue
        if not minimum<=len(_words(r))<=16 or hi-r['start']<1.20:
            continue
        hints = [(u,w) for u,w in guide if r['start']-.25<=u<min(e,hi)-.24]
        if not sparse and len(hints)<2:
            continue
        priority = (not tail,frequency[keys]<2,not bounded,not hints,s)
        jobs.append((priority,dict(row=r,lo=lo,hi=hi,hints=hints,tail=tail,dual=sparse,
                                   bounded=bounded,repeated=frequency[keys]>1,
                                   previous=src[i-1]['start'] if i else None,
                                   distance=min(abs(y-s) for _,_,y in near))))
    jobs.sort(key=lambda z:z[0])
    return [q for _,q in jobs[:12 if sparse else 3]],src


def _controls(r,src):
    """Different words, similar length. Reuse the same logits for each choice."""
    target = tuple(_words(r))
    options = {}
    for z in src:
        key = tuple(_words(z))
        if (key in options or not all(key) or abs(len(key)-len(target))>max(2,.35*len(target))
                or key==target or set(target)<=set(key) or set(key)<=set(target)
                or language([r])!=language([z])):
            continue
        options[key]=z['words']
    keys = sorted(options,key=lambda k:(abs(len(k)-len(target)),abs(len(''.join(k))-len(''.join(target)))))
    return [dict(r,words=options[k]) for k in keys[:5]]


def _contrast(local,r,others):
    # All controls use one additional acoustic pass regardless of their count.
    local.cancel()
    speed=.944
    start=max(0,round((r['start']-1.57)*16000))
    x=local.x[start:round((r['end']+1.06)*16000)]
    y=np.interp(np.arange(0,len(x),speed),np.arange(len(x)),x).astype('f')
    raw=infer(local.clock,y,language([r]))
    def trial(row):
        return align(local.clock,raw,start/16000,row,speed)
    view=trial(r)
    if not _valid(view,len(r['words'])):
        return [],None
    def score(v):
        return sum(q for _,q,_ in v)/len(v)
    trials=[trial(other) for other in others]
    scores=[score(v) for v,z in zip(trials,others) if _valid(v,len(z['words']))]
    return view,score(view)-max(scores) if len(scores)>=2 else None


def _heard(hints,times,keys):
    # Rough English onsets are useful for locating an unstressed pickup,
    # but partial phonetic matches alone cannot establish the whole line.
    matched=[]
    for k,(w,u) in enumerate(zip(keys,times)):
        choices=[(v,z) for v,z in hints if abs(v-u)<(.74 if not k else .29)
                 and (z==w or len(w)>=4 and len(z)>=3 and w[:2]==z[:2])
                 and (not matched or v>matched[-1][1])]
        if choices:
            v,z=min(choices,key=lambda item:abs(item[0]-u))
            matched.append((k,v,z==w or len(z)>=4 and w.startswith(z)))
    return matched


def _measure(job,src,local,tx):
    r=job['row']
    keys=tuple(_words(r))
    n=len(keys)
    first=local(r,1.,1.3)
    if (not _valid(first,n) or abs(first[0][0]-r['start'])>.85
            or sum(rank<=25 and q>=-9 for _,q,rank in first)<max(2,.28*n)):
        return
    second,margin=_contrast(local,r,_controls(r,src))
    if not _valid(second,n) or margin is None:
        return
    split=[j for j,(u,v) in enumerate(zip(first,second)) if abs(u[0]-v[0])>.205]
    if split:
        if not job['dual'] or not job['repeated'] or len(split)>n//6:
            return
        third=local(r,1.04,1.07)
        if not _valid(third,n):
            return
        for j in split:
            h=third[j]
            if abs(first[j][0]-h[0])<.125:
                second[j]=h
            elif abs(second[j][0]-h[0])<.125:
                first=list(first)
                first[j]=h
            else:
                return
    times=[];good=fair=both=0
    for u,v in zip(first,second):
        if abs(u[0]-v[0])>.205:
            return
        times.append(round((u[0]+v[0])*.5,3))
        good+=any(z[1]>=-6.8 and z[2]<=6 for z in (u,v))
        fair+=any(z[1]>=-9 and z[2]<=25 for z in (u,v))
        both+=all(z[1]>=-9 and z[2]<=25 for z in (u,v))
    hints=_heard(job['hints'],times,keys)
    if job['tail']:
        if (len(hints)<3 or not any(strong for _,_,strong in hints)
                or hints[0][0]!=0 or abs(hints[0][1]-r['start'])>.16):
            return
        times[0]=round(hints[0][1],3)
    if (times[0]<job['lo'] or times[-1]+.15>job['hi'] or times[-1]>r['end']+.22
            or abs(times[0]-r['start'])>.80 or times[-1]-times[0]<max(1.,.14*(n-1))
            or any(not .055<=v-u<=2.2 for u,v in zip(times,times[1:]))
            or not _audible(local.x,times)):
        return
    compatible,direct=_supported(r,times,tx)
    if not compatible:
        return
    avg=sum(q for v in (first,second) for _,q,_ in v)/(2*n)
    if avg<-8.2 or both<(1 if n==3 else 2) or good<1 or fair<max(2,.32*n):
        return
    if job['dual']:
        strong=((job['bounded'] or job['distance']<4. or job['repeated'] and margin>1.2 and avg>=-5.8)
                and fair>=.5*n and good>=2 and margin>=.27 and avg>=-6.6)
        if not strong and not job['repeated'] and len(hints)>=2:
            strong=job['bounded'] and fair>=.50*n and avg>=-6.65 and margin>=.18
        if (not strong and not job['repeated'] and job['distance']<=10 and job['hi']-times[-1]<1.7
                and margin>=2.5 and avg>=-5.9 and fair>=.5*n and good>=1):
            strong=True
    elif job['tail']:
        strong=margin>=.45 and avg>=-7.5 and fair>=.40*n and both>=2
    else:
        strong=(job['bounded'] and (direct or len(hints)>=max(3,.5*n)) and good>=.45*n
                and both>=.55*n and margin>=.7 and avg>=-6.2)
    return dict(job,keys=keys,times=times,strong=strong and n>=4,margin=margin,avg=avg,
                good=good,both=both,fair=fair)


def _tone(x, start, n, fft=2048):
    """Locally centred pitch features, 36 bins/octave at 20ms hop."""
    i = round(start*16000)
    if i < 0 or i+(n-1)*320+fft > len(x):
        raise ValueError("outside audio")
    b = x[i:i+(n-1)*320+fft]
    def spectrum(sig):
        frames = np.lib.stride_tricks.sliding_window_view(sig, fft)[::320]
        return np.abs(np.fft.rfft(frames*np.hanning(fft)))[:,1:]
    mid = spectrum(b.mean(1))
    side = spectrum((b[:,0]-b[:,1])*.5)
    weighted = np.log1p(12*mid*mid/(mid+2*side+.2))
    freqs = np.arange(1,fft//2+1)*(16000/fft)
    axis = 110*2**(np.arange(192)/36)
    feat = np.array([np.interp(axis, freqs, f) for f in weighted])
    feat -= feat.mean(0, keepdims=True)
    feat -= feat.mean(1, keepdims=True)
    return feat/np.maximum(.01, np.linalg.norm(feat,axis=1,keepdims=True))


def _pitch(x, start, guess, seconds):
    """A pitch shift can support a location. It cannot identify the words."""
    if start<0 or start+guess-.6<0 or max(start,start+guess+.6)+seconds+.16>len(x)/16000:
        return
    n, radius = round(seconds*50), 30
    a = _tone(x, start, n)
    b = _tone(x, start+guess-radius/50, n+2*radius)
    sliding = np.lib.stride_tricks.sliding_window_view(b,n,axis=0)
    # Drop the outermost bins to avoid cyclic frequency wrap.
    scores = np.array([np.einsum('tf,kft->kt', a[:,18:-18],
                                sliding[:,18+3*d:174+3*d], optimize=False)
                       for d in range(-6,7)])
    means = scores.mean(axis=2)
    d,k = np.unravel_index(means.argmax(),means.shape)
    lag = round(guess+(int(k)-radius)/50,3)
    parts = np.array_split(scores[d],3,axis=1)
    if (k<2 or k>2*radius-2 or means[d,k]<.155
            or means[d,k]-np.median(means[d])<.068
            or any(abs(int(v.mean(1).argmax())-k)>3 or v[k].mean()<.115 for v in parts)):
        return
    return int(d)-6,lag


def _corroborate(u,v,x):
    """A riff alone may accompany *different* words. Require measured word
    times and a clear lyric winner before comparing the audio of two gaps."""
    from repeat_clock import _align
    short=len(u['keys'])==3
    if (u['keys']!=v['keys'] or not u['dual'] or not v['dual']
            or min(u['margin'],v['margin'])<(.22 if not short else 1.8)
            or max(u['margin'],v['margin'])<1. or max(u['good'],v['good'])<(2 if short else 3)):
        return
    u,v=sorted((u,v),key=lambda z:z['times'][0])
    offsets=[y-x for x,y in zip(u['times'],v['times'])]
    lag=median(offsets)
    if (lag<8 or not short and len(offsets)<5 or max(abs(d-lag) for d in offsets)>.38
            or sum(abs(d-lag)<.205 for d in offsets)<.78*len(offsets)):
        return
    match=_align(x,np.asarray(u['times']),lag)
    if match and abs(match[0]-lag)<.12 and match[1]>.51:
        return '同曲两次人声的时序与三段频谱吻合。'
    if (not (u['strong'] or v['strong']) or min(u['margin'],v['margin'])<.7
            or len(offsets)<6 or min(u['fair'],v['fair'])<3):
        return
    s=u['row']['start']
    # Check the change of key in two consecutive phrases. An accidental
    # pitch peak on just one instrumental motif does not count.
    current=_pitch(x,s,lag,5.2)
    if not current or abs(current[1]-lag)>.12:
        return
    if u.get('previous') is None or not 3.8<=s-u['previous']<=10:
        return
    before=_pitch(x,u['previous'],lag,5.2)
    if before and current[0]==before[0] and abs(current[1]-before[1])<.09:
        return '同曲复唱的逐词间距吻合，相邻两段的调高变化一致。'


def restore(p,a,t,rows,local,transcript):
    """Add complete missing phrases only. Never move an existing timestamp."""
    rec=p.get('record') or {}
    if (not rows or not local or not p.get('_layouts') or p.get('mode')!='online'
            or t.get('sidecar') or t.get('borrowed') or a.get('embedded') or a.get('source')!='asr'
            or not rec.get('titleMatch') or rec.get('artistConflict')
            or p.get('noteOverlap') or p.get('backing') or (p.get('fullLyrics') or {}).get('locked')
            or any(r.get('echo') for r in rows)
            or any(r['end']>z['start']+.0001 for r,z in zip(rows,rows[1:]))):
        return rows,[],[]
    jobs,src=_jobs(p,a,t,rows)
    valid=[]
    for job in jobs:
        q=_measure(job,src,local,transcript)
        if q:
            valid.append(q)
    stereo=None
    for i,q in enumerate(valid):
        if q['strong']:
            q['why']='同版原词、两次人声定位和本曲其他候选句的对照均支持。'
        elif q['repeated'] and q['dual']:
            for other in valid:
                if q is other or q['keys']!=other['keys']:
                    continue
                if stereo is None:
                    from ctc_clock import samples
                    stereo=samples(t['path'],stereo=True)
                why=_corroborate(q,other,stereo)
                if why:
                    q['why']=why
                    break
    from full_lyrics import _wrap
    out=list(rows)
    changes=[]
    for q in sorted(valid,key=lambda z:z['times'][0]):
        if not q.get('why'):
            continue
        times=q['times']
        i=bisect_left([r['start'] for r in out],times[0])
        hi=out[i]['start'] if i<len(out) else a['duration']
        if (i and out[i-1]['end']>times[0]) or times[-1]+.15>hi:
            continue
        end=round(min(hi,q['row']['end']+.32,times[-1]+.70),3)
        if end-times[-1]<.08:
            continue
        words=[dict(text=w['text'],start=u) for w,u in zip(q['row']['words'],times)]
        parts=_wrap([dict(start=times[0],end=end,words=words)])
        out[i:i]=parts
        changes.append(dict(kind='整段补词',start=times[0],end=end,words=len(words),
                            addedRows=len(parts),detail=q['why']))
    return out if changes else rows,changes,[]


